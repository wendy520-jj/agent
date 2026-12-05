import asyncio
from dataclasses import asdict
from decimal import Decimal
import hashlib
import importlib
import json
from pathlib import Path
import shutil

import httpx
import pytest

from app.investigation.correcting_session import SharedBudget

m = importlib.import_module('reports.final-five-call-acceptance.run')


def test_gate_before_key_and_case_creation(monkeypatch,tmp_path):
    monkeypatch.setattr(m,'ROOT',tmp_path)
    monkeypatch.setattr(m,'setting',lambda name:pytest.fail('No key read before approval'))
    with pytest.raises(PermissionError):asyncio.run(m.execute())
    assert not (tmp_path/'case').exists()


def test_http_error_raw_saved_then_original_provider_rejects(tmp_path):
    from app.inference.manager import CompatibleProvider, InferenceManager, ModelConfig, InferenceError
    async def run():
        budget=SharedBudget(records=[{'phase':'planning'}])
        transport=m.RecordingTransport(tmp_path,budget,inner=httpx.MockTransport(
            lambda req:httpx.Response(401,json={'error':'MOCK_UNAUTHORIZED'})))
        async with httpx.AsyncClient(transport=transport) as client:
            manager=InferenceManager(CompatibleProvider(ModelConfig(endpoint=m.ENDPOINT,model='deepseek-flash',
                thinking_mode='disabled',json_output=True,retries=0),client))
            with pytest.raises(InferenceError) as err:await manager.generate('JSON only',max_tokens=512)
            assert err.value.code=='provider_http_401'
        saved=json.loads((tmp_path/'paid-calls.json').read_text(encoding='utf-8'))
        assert saved[0]['response_status']==401 and 'MOCK_UNAUTHORIZED' in saved[0]['raw_response']
        assert transport.stopped and len(saved)==1
    asyncio.run(run())


def test_transport_accepts_five_but_never_six(tmp_path):
    async def run():
        budget=SharedBudget();seen=[]
        def reply(req):
            seen.append(req)
            return httpx.Response(200,json={'model':'MOCK','usage':{'prompt_tokens':1,'completion_tokens':1},
                'choices':[{'finish_reason':'stop','message':{'content':'{}'}}]})
        transport=m.RecordingTransport(tmp_path,budget,inner=httpx.MockTransport(reply))
        async with httpx.AsyncClient(transport=transport) as client:
            for n in range(6):
                phase='report' if n==4 else 'planning'
                budget.records.append({'phase':phase})
                body={'model':'deepseek-flash','thinking':{'type':'disabled'},'response_format':{'type':'json_object'},
                      'messages':[{'role':'user','content':'MOCK JSON'}],'max_tokens':2048 if phase=='report' else 512}
                if n==5:
                    with pytest.raises(httpx.TransportError):await client.post(m.ENDPOINT,json=body)
                else:await client.post(m.ENDPOINT,json=body)
        assert len(seen)==len(transport.calls)==5 and transport.reserved<=Decimal(1)
    asyncio.run(run())


def test_full_frozen_session_recorder_five_mock_calls(monkeypatch,tmp_path,capsys):
    original=Path(m.ROOT)
    monkeypatch.setattr(m,'ROOT',tmp_path)
    shutil.copyfile('reports/cloud-contract-acceptance-preparation/available.json',tmp_path/'available.json')
    m.save(tmp_path/'run-freeze.json',{'files':{}})
    m.save(tmp_path/'execution-approval.json',{'explicit_user_approval':True,'max_paid_calls':5,'budget_cny':1,
        'network_retries':0,'max_explicit_format_corrections':1,
        'run_freeze_sha256':hashlib.sha256((tmp_path/'run-freeze.json').read_bytes()).hexdigest()})
    monkeypatch.setattr(m,'setting',lambda name:{'AIOPS_LLM_ENDPOINT':m.ENDPOINT,
        'AIOPS_LLM_MODEL':'deepseek-flash','AIOPS_LLM_API_KEY':'MOCK_NOT_A_REAL_KEY'}[name])
    raws=json.loads(Path('reports/cloud-contract-acceptance-preparation/case/paid-calls.json').read_text(encoding='utf-8'))
    requests=[]
    def reply(req):
        body=json.loads(req.content);requests.append(body);n=len(requests)
        if n<=3:return httpx.Response(200,json=json.loads(raws[n-1]['raw_response']))
        if n==4:
            answer=json.loads(json.loads(raws[2]['raw_response'])['choices'][0]['message']['content'])
            answer.pop('type')  # Explicit Mock answer, not program correction of live output.
        else:
            c=json.loads(body['messages'][0]['content'].split('\nDiagnosis evidence: ',1)[1])
            answer={'summary':'MOCK only; root unknown','facts':[{k:f[k] for k in ('evidence_id','value','unit')} for f in c['facts']],
                'conclusions':[{'conclusion_id':'l1','kind':'limitation','statement':'MOCK needs review',
                    'evidence_ids':[],'citations':[],'gaps':['Missing dependency history']} ]}
        return httpx.Response(200,json={'model':'MOCK','usage':{'prompt_tokens':10,'completion_tokens':10},
            'choices':[{'finish_reason':'stop','message':{'content':json.dumps(answer)}}]})
    original_transport=m.RecordingTransport
    monkeypatch.setattr(m,'RecordingTransport',lambda output,budget:original_transport(output,budget,inner=httpx.MockTransport(reply)))
    asyncio.run(m.execute())
    outcome=json.loads((tmp_path/'case/outcome.json').read_text(encoding='utf-8'))
    assert outcome['paid_requests']==5 and outcome['ledger_attempts']==5
    assert outcome['graph_completed'] and outcome['diagnosis_generated']
    assert not outcome['diagnosis_passed_before_independent_review']
    assert len(json.loads((tmp_path/'case/paid-calls.json').read_text(encoding='utf-8')))==5
    assert all('MOCK_NOT_A_REAL_KEY' not in p.read_text(encoding='utf-8') for p in (tmp_path/'case').iterdir())
    with pytest.raises(FileExistsError):asyncio.run(m.execute())
    assert len(requests)==5
