"""One approved fresh run of frozen392446c; default CLI never sends requests."""
import argparse
import asyncio
from dataclasses import asdict
from datetime import datetime, timezone
from decimal import Decimal
import hashlib
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from time import perf_counter
from uuid import uuid4
import winreg

import httpx

from app.inference.manager import CompatibleProvider, InferenceManager, ModelConfig
from app.inference.local_investigation import dependency_records
from app.investigation.correcting_session import SharedBudget, run_investigation
from app.investigation.inputs import build_initial_alert
from app.persistence.database import initialize_database, get_connection
from app.rag.retrieval import RunbookRetriever
from app.tools.investigation import create_registry


ROOT = Path(__file__).resolve().parent
ENDPOINT = 'https://api.deepseek.com/chat/completions'


def save(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, default=str)+'\n', encoding='utf-8')


def money(input_tokens, output_tokens):
    return (Decimal(input_tokens)*2 + Decimal(output_tokens)*8)/1000000


def setting(name):
    value = os.getenv(name)
    if value is None:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, 'Environment') as key:
            value = winreg.QueryValueEx(key, name)[0]
    return value


class RecordingTransport(httpx.AsyncBaseTransport):
    def __init__(self, output, budget, *, inner=None):
        self.output, self.budget = output, budget
        self.inner = inner if inner is not None else httpx.AsyncHTTPTransport(retries=0, trust_env=False)
        self.calls, self.reserved, self.stopped = [], Decimal(0), False

    async def handle_async_request(self, request):
        body = json.loads(await request.aread())
        phase = self.budget.records[-1]['phase'] if self.budget.records else None
        upper = len(json.dumps(body.get('messages', []), ensure_ascii=False).encode())+16384
        reserve = money(upper, body.get('max_tokens', 0))
        if (self.stopped or len(self.calls) >= 5 or str(request.url) != ENDPOINT or request.method != 'POST'
                or body.get('model') != 'deepseek-flash' or body.get('thinking') != {'type':'disabled'}
                or body.get('response_format') != {'type':'json_object'} or body.get('stream') or body.get('tools')
                or phase not in ('planning', 'correction', 'report')
                or body.get('max_tokens') != (2048 if phase == 'report' else 512)
                or upper > 65536 or self.reserved+reserve > 1
                or len(self.budget.records) != len(self.calls)+1):
            raise httpx.TransportError('Frozen paid boundary rejected')
        row = {'index':len(self.calls)+1, 'phase':phase, 'request':body,
               'request_at_utc':datetime.now(timezone.utc).isoformat(), 'input_token_upper_bound':upper,
               'reserved_cny':str(reserve), 'response_status':None, 'raw_response':None, 'usage':None}
        self.calls.append(row)
        self.reserved += reserve
        save(self.output/'paid-calls.json', self.calls)  # Body only; never headers/key.
        save(self.output/'budget.json', asdict(self.budget))
        start = perf_counter()
        try:
            response = await self.inner.handle_async_request(request)
            await response.aread()
            response.request = request
            row.update(response_status=response.status_code, raw_response=response.text)
            save(self.output/'paid-calls.json', self.calls)  # Preserve raw BEFORE status checking.
            if response.status_code >= 400 or response.is_redirect:
                self.stopped = True
                row['error_type'] = 'HTTPStatus'
                return response  # Original CompatibleProvider classifies/rejects HTTP errors.
            payload = response.json()
            usage = payload['usage']
            row.update(actual_model=payload['model'], usage=usage)
            if (not row['actual_model'] or any(type(usage.get(k)) is not int or usage[k] < 0
                    for k in ('prompt_tokens', 'completion_tokens'))
                    or usage['prompt_tokens'] > upper or usage['completion_tokens'] > body['max_tokens']
                    or payload['choices'][0]['finish_reason'] != 'stop'):
                raise httpx.TransportError('Response identity/usage/completion boundary rejected')
            row['estimated_cny_peak_no_cache'] = str(money(usage['prompt_tokens'],usage['completion_tokens']))
            return response
        except BaseException as error:
            self.stopped = True
            row['error_type'] = type(error).__name__
            raise
        finally:
            row['latency_ms'] = (perf_counter()-start)*1000
            row['conservative_reserved_cny_total'] = str(self.reserved)
            save(self.output/'paid-calls.json', self.calls)

    async def aclose(self):
        await self.inner.aclose()


def verify_approval():
    approval = ROOT/'execution-approval.json'
    if not approval.exists():
        raise PermissionError('No explicit new five-call approval')
    a = json.loads(approval.read_text(encoding='utf-8'))
    freeze = ROOT/'run-freeze.json'
    if not (a.get('explicit_user_approval') is True and a.get('max_paid_calls') == 5
            and a.get('budget_cny') == 1 and a.get('network_retries') == 0
            and a.get('max_explicit_format_corrections') == 1
            and a.get('run_freeze_sha256') == hashlib.sha256(freeze.read_bytes()).hexdigest()):
        raise PermissionError('Approval does not match frozen allowance')
    f = json.loads(freeze.read_text(encoding='utf-8'))
    if not all(hashlib.sha256(Path(p).read_bytes()).hexdigest() == h for p,h in f['files'].items()):
        raise PermissionError('Frozen implementation changed')


async def execute():
    verify_approval()  # Before key access, transport construction or case directory.
    output = ROOT/'case'
    output.mkdir(exist_ok=False)  # Never overwrite or silently rerun a paid attempt.
    budget = SharedBudget()
    transport = None
    latest, result, error = None, None, None
    started = perf_counter()
    try:
        assert setting('AIOPS_LLM_ENDPOINT') == ENDPOINT and setting('AIOPS_LLM_MODEL') == 'deepseek-flash'
        config = ModelConfig(endpoint=ENDPOINT, model='deepseek-flash', api_key=setting('AIOPS_LLM_API_KEY'),
            thinking_mode='disabled', attempt_timeout=40, total_timeout=45, retries=0, concurrency=1,
            json_output=True, max_output_tokens_limit=2048)
        assert config.api_key.get_secret_value()
        save(output/'config.json', config.model_dump(mode='json',exclude={'api_key'}))
        records = json.loads((ROOT/'available.json').read_text(encoding='utf-8'))
        alert = build_initial_alert(event_id=str(uuid4()),service=records['service'],
            alert_at=datetime.fromisoformat(records['alert_at']),samples=records['alert_samples'])
        save(output/'initial-alert.json',alert.model_dump(mode='json'))
        async def checkpoint(state):
            nonlocal latest
            latest = state
            save(output/'graph-state.json',state)
            save(output/'trace.json',state['trace'])
            save(output/'budget.json',asdict(budget))
            return True
        with TemporaryDirectory(prefix='aiops-final-five-') as temp:
            database = Path(temp)/'case.sqlite3'
            initialize_database(database)
            with get_connection(database) as conn:
                conn.executemany('INSERT INTO metric_samples(service,metric,value,observed_at) VALUES (?,?,?,?)',
                    [(x['service'],x['metric'],x['value'],x['observed_at']) for x in records['alert_samples']+records['historical_samples']])
            async def dependency(query):return await dependency_records(records,query)
            retriever = RunbookRetriever.from_directory()
            registry = create_registry(database,dependency_query=dependency,retriever=retriever)
            transport = RecordingTransport(output,budget)
            async with httpx.AsyncClient(transport=transport,trust_env=False) as client:
                result = await run_investigation(InferenceManager(CompatibleProvider(config,client)),registry,
                    alert,retriever,enable_format_correction=True,budget=budget,checkpoint=checkpoint,
                    task_id='fresh-five-call-acceptance')
            if result.get('state') is not None:
                await checkpoint(result['state'])
            report = result.get('report')
            if report:
                save(output/'diagnosis.json',report)
                if report.get('raw_output') is not None:
                    (output/'diagnosis-raw.txt').write_text(report['raw_output'],encoding='utf-8')
    except BaseException as exc:
        error = type(exc).__name__  # Never export credential-bearing exception text.
    finally:
        save(output/'budget.json',asdict(budget))
        report = (result or {}).get('report')
        state = (result or {}).get('state') or latest
        save(output/'outcome.json',{'error':error or (result or {}).get('error_code') or (report or {}).get('error_code'),
            'graph_completed':bool(state and state['status']=='needs_review'),
            'stop_reason':state.get('stop_reason') if state else None,
            'diagnosis_generated':bool(report and report.get('raw_output')),
            'diagnosis_passed_before_independent_review':False,
            'paid_requests':len(transport.calls) if transport else 0,'ledger_attempts':len(budget.records),
            'conservative_reserved_cny':str(budget.reserved_cny),'elapsed_seconds':perf_counter()-started,
            'max_paid_calls':5,'budget_cny':1,'automatic_network_retries':0,'max_explicit_format_corrections':1,
            'implementation_commit':'392446c','run_commit':subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip(),
            'worker_used':False,'remote_json_constraint':'JSON object syntax only; original client schema and scoring retained.'})
    verify_approval()
    print((output/'outcome.json').read_text(encoding='utf-8'))


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--execute-approved',action='store_true')
    if parser.parse_args().execute_approved:asyncio.run(execute())
    else:print(json.dumps({'status':'prepared_no_request','max_paid_calls':5,'budget_cny':1}))
