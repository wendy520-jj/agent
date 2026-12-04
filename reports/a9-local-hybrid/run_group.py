"""Frozen local-only comparison: one probe or one unrepeated case per command.

Manual review gates the next case; no group is automatically restarted.
"""
import argparse
import asyncio
import ctypes
from ctypes import wintypes
import hashlib
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time

import httpx

from app.inference.local_probe import MODEL_ALIAS, QWEN15_ALIAS, LocalRuntime, LocalProbeProvider
from app.inference.local_investigation import LocalRecordingTransport, local_investigation_config
from app.inference.manager import InferenceManager

ROOT = Path(__file__).resolve().parent


def save(path, obj):
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


class SystemMemory(ctypes.Structure):
    _fields_ = [('length', wintypes.DWORD), ('load', wintypes.DWORD)] + [
        (name, ctypes.c_ulonglong) for name in ['total','available','page_total','page_available',
                                              'virtual_total','virtual_available','extended']]


class ProcessMemory(ctypes.Structure):
    _fields_ = [('cb', wintypes.DWORD), ('faults', wintypes.DWORD)] + [
        (name, ctypes.c_size_t) for name in ['peak_ws','ws','peak_pp','pp','peak_np','np','page','peak_page']]


def available_gib():
    m = SystemMemory(); m.length = ctypes.sizeof(m)
    assert ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
    return m.available / 1024**3


def frozen_valid():
    manifest = json.loads((ROOT/'freeze.json').read_text(encoding='utf-8'))
    return all(hashlib.sha256(Path(p).read_bytes()).hexdigest() == h for p,h in manifest['files'].items())


async def probe(output, alias):
    recorder = LocalRecordingTransport(output/'model-calls.json', model=alias)
    async with httpx.AsyncClient(transport=recorder, trust_env=False) as client:
        manager = InferenceManager(LocalProbeProvider(local_investigation_config(model=alias), client))
        try:
            result = await manager.generate('只返回JSON对象：{"ready":true}。', max_tokens=32)
            save(output/'probe.json', {'passed':json.loads(result.text)=={'ready':True},
                                     'result':result.model_dump(mode='json')})
        except Exception as error:
            save(output/'probe.json', {'passed':False,'error_type':type(error).__name__,
                                      'error_code':getattr(error,'code',None)})


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--model', required=True, choices=['qwen05','qwen15'])
    parser.add_argument('--case', required=True, choices=['probe','available','no_data','partial','tool_failure'])
    args = parser.parse_args()
    assert frozen_valid(), 'Frozen input changed; experiment refused'
    group = ROOT/args.model; group.mkdir(exist_ok=True)
    assert not (group/'STOP.json').exists(), 'Group already stopped'
    previous = {'available':'probe','no_data':'available','partial':'no_data','tool_failure':'partial'}
    if args.case not in ['probe','available']:
        required = group/previous[args.case]/('probe.json' if args.case=='available' else 'review.json')
        assert required.exists() and json.loads(required.read_text(encoding='utf-8'))['passed'], 'Prior gate not passed'
    output = group/args.case; output.mkdir(exist_ok=False)
    # A reservation is consumed even if the process fails: never retry this case.
    reservations = sum(1 if p.name=='probe' else 4 for g in ['qwen05','qwen15']
        for p in (ROOT/g).glob('*') if p.is_dir())
    assert reservations <= 17, 'Shared conservative generation reservation exhausted'
    alias = QWEN15_ALIAS if args.model=='qwen15' else MODEL_ALIAS
    model = Path('.runtime')/('qwen2.5-1.5b-instruct-q4_k_m.gguf' if args.model=='qwen15'
                             else 'qwen2.5-0.5b-instruct-q4_k_m.gguf')
    expected = ('6a1a2eb6d15622bf3c96857206351ba97e1af16c30d7a74ee38970e434e9407e' if args.model=='qwen15'
                else '74a4da8c9fdbcd15bd1f6d01d621410d31c6fc00986f5eb687824e7b93d7a9db')
    record = {'model':alias,'case':args.case,'remote_calls':0,'api_fee':0,'retries':0,
              'shared_reserved_generations':reservations,'samples':[],'owned_server_stopped':False,
              'source_commit':subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip()}
    server = child = None
    started = time.monotonic()
    try:
        record['available_gib_before_load'] = available_gib()
        assert record['available_gib_before_load'] >= 3.5, 'Insufficient pre-load headroom (3.5 GiB)'
        actual = hashlib.file_digest(model.open('rb'),'sha256').hexdigest()
        record.update(model_sha256=actual,model_bytes=model.stat().st_size)
        assert actual == expected, 'Model hash mismatch'
        with socket.socket() as sock: sock.bind(('127.0.0.1',18080))
        command = LocalRuntime(context=8192).command(Path('.runtime/llama-b12774/llama-server.exe'),model)
        command[command.index('--alias')+1]=alias
        record['command']=command
        env = {k:v for k,v in os.environ.items() if not k.startswith(('AIOPS_LLM_','LLAMA_','OPENAI_','DEEPSEEK_'))
               and k.upper() not in {'HTTP_PROXY','HTTPS_PROXY','ALL_PROXY'}}
        env.update(PYTHONUTF8='1',PYTHONDONTWRITEBYTECODE='1')
        with (output/'server-stdout.txt').open('w',encoding='utf-8') as out, (output/'server-stderr.txt').open('w',encoding='utf-8') as err:
            server = subprocess.Popen(command,env=env,stdout=out,stderr=err,creationflags=subprocess.CREATE_NO_WINDOW)
            deadline = time.monotonic()+90
            with httpx.Client(trust_env=False,timeout=3) as client:
                while True:
                    assert server.poll() is None, 'Service exited'
                    try:
                        if client.get('http://127.0.0.1:18080/health').status_code==200: break
                    except httpx.HTTPError: pass
                    assert time.monotonic()<deadline,'Startup deadline'
                    time.sleep(.25)
                record['models_response']=client.get('http://127.0.0.1:18080/v1/models').json()
            # Each operation runs in a child so a stuck generation can be terminated.
            if args.case=='probe':
                code = 'import asyncio; from pathlib import Path; from importlib import import_module; m=import_module("reports.a9-qwen15-comparison.run_group"); asyncio.run(m.probe(Path('+repr(str(output))+'), '+repr(alias)+'))'
                cli=[sys.executable,'-X','utf8','-B','-c',code]
                limit=50
            else:
                cli=[sys.executable,'-X','utf8','-B','-m','app.inference.local_investigation','--profile',
                    'qwen15' if args.model=='qwen15' else 'qwen','--records',str(ROOT/'cases'/(args.case+'.json')),
                    '--output',str(output/'case'),'--hybrid']
                limit=125
            with (output/'cli-output.txt').open('w',encoding='utf-8') as log:
                child=subprocess.Popen(cli,env=env,stdout=log,stderr=log,creationflags=subprocess.CREATE_NO_WINDOW)
                since=time.monotonic()
                while child.poll() is None:
                    mem=ProcessMemory();mem.cb=ctypes.sizeof(mem)
                    assert ctypes.windll.psapi.GetProcessMemoryInfo(wintypes.HANDLE(server._handle),ctypes.byref(mem),mem.cb)
                    free=available_gib()
                    record['samples'].append({'elapsed_s':time.monotonic()-since,'system_available_gib':free,
                        'working_set_mib':mem.ws/1048576,'peak_working_set_mib':mem.peak_ws/1048576})
                    assert free>=1,'Physical headroom below 1 GiB'
                    assert time.monotonic()-since<limit,'Wrapper deadline'
                    time.sleep(1)
                record['child_exit']=child.returncode
    except Exception as error:
        record['stop_reason']=str(error)
        save(group/'STOP.json',{'reason':str(error),'stage':args.case})
    finally:
        for proc in [child,server]:
            if proc is not None and proc.poll() is None:
                proc.terminate()
                try:proc.wait(timeout=10)
                except subprocess.TimeoutExpired:proc.kill();proc.wait(timeout=10)
        record['owned_server_stopped']=server is None or server.poll() is not None
        record['elapsed_s']=time.monotonic()-started
        calls=output/('model-calls.json' if args.case=='probe' else 'case/model-calls.json')
        record['generation_requests']=len(json.loads(calls.read_text(encoding='utf-8'))) if calls.exists() else 0
        save(output/'runtime.json',record)
        assert frozen_valid(), 'Frozen input changed during execution'
    print(json.dumps({k:record.get(k) for k in ['model','case','child_exit','stop_reason','generation_requests','elapsed_s']}))


if __name__=='__main__': main()
