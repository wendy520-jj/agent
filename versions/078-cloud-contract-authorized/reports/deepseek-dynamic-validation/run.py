"""Explicitly authorized one-off cloud validation; no production configuration changes."""
import asyncio
from datetime import datetime, timezone, timedelta
from decimal import Decimal
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
from tempfile import TemporaryDirectory
from time import perf_counter
import winreg

import httpx

from app.inference.manager import ModelConfig, CompatibleProvider, InferenceManager
from app.inference.local_investigation import dependency_records
from app.investigation.graph import InvestigationGraph, GraphLimits
from app.investigation.inputs import build_initial_alert
from app.investigation.report import generate_report
from app.persistence.database import initialize_database, get_connection
from app.rag.retrieval import RunbookRetriever
from app.tools.investigation import create_registry

ROOT=Path(__file__).resolve().parent
ENDPOINT='https://api.deepseek.com/chat/completions'


def save(path,obj):
    path.write_text(json.dumps(obj,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')


def money(input_tokens,output_tokens):
    # CNY per million, highest current Flash rate, cache savings ignored.
    return (Decimal(input_tokens)*2+Decimal(output_tokens)*8)/Decimal(1000000)


def reservation(body):
    # Byte-level envelope + large framing allowance, not a tokenizer measurement.
    # Text only; a byte-level tokenization cannot split a UTF-8 byte further.
    size=len(json.dumps(body['messages'],ensure_ascii=False).encode('utf-8'))
    upper=size+16384
    return upper,money(upper,body['max_tokens'])


class PaidTransport(httpx.AsyncHTTPTransport):
    def __init__(self,path,inner=None):
        super().__init__(retries=0,trust_env=False)
        self.path=path;self.inner=inner;self.calls=[];self.spent=Decimal(0);self.stopped=False

    async def handle_async_request(self,request):
        body=json.loads(await request.aread())
        if (self.stopped or str(request.url)!=ENDPOINT or request.method!='POST' or len(self.calls)>=4
                or body.get('model')!='deepseek-flash' or body.get('thinking')!={'type':'disabled'}
                or body.get('stream') or body.get('tools') or body.get('response_format')!={'type':'json_object'}
                or not 1<=body.get('max_tokens',0)<=2048):
            raise httpx.TransportError('Paid request boundary rejected')
        upper,reserve=reservation(body)
        if self.spent+reserve>Decimal(1):
            raise httpx.TransportError('Insufficient reserved CNY budget')
        row={'index':len(self.calls)+1,'request':body,'input_token_upper_bound':upper,
             'upper_bound_basis':'UTF-8 byte length of messages + 16384 framing tokens; conservative byte-token bound, not exact tokenizer',
             'max_output_tokens':body['max_tokens'],'remaining_cny_before':str(Decimal(1)-self.spent),
             'reserved_cny':str(reserve),'request_at_utc':datetime.now(timezone.utc).isoformat(),
             'response_status':None,'raw_response':None,'actual_model':None,'usage':None,'error_type':None}
        self.calls.append(row);self.spent+=reserve;save(self.path,self.calls);start=perf_counter()
        try:
            response=await (self.inner.handle_async_request(request) if self.inner else super().handle_async_request(request))
            await response.aread();row['response_status']=response.status_code;row['raw_response']=response.text
            response.request=request  # Bind the transport response before status inspection.
            response.raise_for_status();payload=response.json();usage=payload['usage']
            row['actual_model']=payload['model'];row['usage']=usage
            if any(type(usage.get(k)) is not int or usage[k]<0 for k in ['prompt_tokens','completion_tokens']):
                raise ValueError('Invalid usage counters')
            cost=money(usage['prompt_tokens'],usage['completion_tokens'])
            row['estimated_cny_peak_no_cache']=str(cost)
            if (usage['prompt_tokens']>upper or usage['completion_tokens']>body['max_tokens']
                    or not row['actual_model']):raise ValueError('Reservation or identity contract mismatch')
            self.spent+=cost-reserve
            if payload['choices'][0]['finish_reason']!='stop':
                raise httpx.TransportError('Completion not confirmed')
            return response
        except BaseException as error:
            self.stopped=True;row['error_type']=type(error).__name__
            raise
        finally:
            row['latency_ms']=(perf_counter()-start)*1000
            row['conservative_spent_or_reserved_cny']=str(self.spent)
            row['remaining_cny_after']=str(Decimal(1)-self.spent)
            save(self.path,self.calls)

    async def aclose(self):
        if self.inner:await self.inner.aclose()
        await super().aclose()


def setting(name):
    value=os.getenv(name)
    if value is None:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,'Environment') as key:
            value=winreg.QueryValueEx(key,name)[0]
    return value


class ValidationGraph(InvestigationGraph):
    async def _execute_tool(self,state,runtime):
        update=await super()._execute_tool(state,runtime)
        if update.get('evidence',[]) and update['evidence'][-1]['status']=='error':
            update.update(status='failed',stop_reason='tool_failed_validation_stop')
        return update

    def _prepare_model(self,state):
        return {} if state['status']!='running' else super()._prepare_model(state)


async def main():
    output=ROOT/'case';output.mkdir(exist_ok=False)
    frozen=json.loads((ROOT/'freeze.json').read_text(encoding='utf-8'))
    assert all(hashlib.sha256(Path(p).read_bytes()).hexdigest()==h for p,h in frozen['files'].items())
    assert setting('AIOPS_LLM_ENDPOINT')==ENDPOINT and setting('AIOPS_LLM_MODEL')=='deepseek-flash'
    config=ModelConfig(endpoint=ENDPOINT,model='deepseek-flash',api_key=setting('AIOPS_LLM_API_KEY'),
        thinking_mode='disabled',attempt_timeout=40,total_timeout=45,retries=0,concurrency=1,
        json_output=True,max_output_tokens_limit=2048)
    assert config.api_key.get_secret_value()
    records=json.loads((ROOT/'available.json').read_text(encoding='utf-8'))
    alert=build_initial_alert(event_id='00000000-0000-4000-8000-000000000001',service=records['service'],
        alert_at=datetime.fromisoformat(records['alert_at']),samples=records['alert_samples'])
    save(output/'initial-alert.json',alert.model_dump(mode='json'))
    save(output/'config.json',config.model_dump(mode='json',exclude={'api_key'}))
    transport=PaidTransport(output/'paid-calls.json');latest={};report=None;error=None;start=perf_counter()
    async def checkpoint(state):
        nonlocal latest
        latest=state.copy();save(output/'graph-state.json',state);save(output/'trace.json',state.get('trace',[]));return True
    try:
        with TemporaryDirectory(prefix='aiops-cloud-validation-') as temp:
            path=Path(temp)/'case.sqlite3';initialize_database(path)
            with get_connection(path) as conn:
                conn.executemany('INSERT INTO metric_samples(service,metric,value,observed_at) VALUES (?,?,?,?)',
                    [(x['service'],x['metric'],x['value'],x['observed_at']) for x in records['alert_samples']+records['historical_samples']])
            async def dependency(query):return await dependency_records(records,query)
            retriever=RunbookRetriever.from_directory();registry=create_registry(path,dependency_query=dependency,retriever=retriever)
            async with httpx.AsyncClient(transport=transport,trust_env=False) as client:
                manager=InferenceManager(CompatibleProvider(config,client))
                graph=ValidationGraph(manager,registry,limits=GraphLimits(max_model_calls=3,max_tool_calls=2,timeout_seconds=60),history_lookback=True)
                graph.structured_planning=True  # Same compact input; CompatibleProvider ignores local grammar context.
                async with asyncio.timeout(110):
                    state=await graph.run(alert,checkpoint=checkpoint)
                    await checkpoint(state)
                    if state['status']=='needs_review' and not transport.stopped:
                        report=await generate_report(manager,state,retriever,'cloud-validation',require_health_support=True)
                        save(output/'diagnosis.json',report)
                        if report.get('raw_output') is not None:(output/'diagnosis-raw.txt').write_text(report['raw_output'],encoding='utf-8')
                    else:error=state.get('stop_reason') or 'response_contract_failed'
    except BaseException as exc:
        error=type(exc).__name__  # Never export exception text/headers/credentials.
    finally:
        save(output/'outcome.json',{'completed_graph':latest.get('status')=='needs_review',
            'failure':error or (report or {}).get('error_code'),'diagnosis_generated':bool(report and report.get('raw_output')),
            'elapsed_s':perf_counter()-start,'paid_requests':len(transport.calls),
            'conservative_known_or_reserved_cny':str(transport.spent),'budget_cny':1,'automatic_retries':0,
            'program_first_query':False,'worker_used':False,'lease_note':'Standalone temporary single-graph validation; no worker lease claimed.',
            'limits':{'planning':3,'tools':2,'report':1,'paid_calls':4,'attempt_s':40,'manager_s':45,'graph_s':60,'total_s':110},
            'source_commit':subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip(),
            'interface_difference':'json_object only; no local json_schema grammar or finite numeric/citation generation constraints; original client validation and scoring retained'})
        assert all(hashlib.sha256(Path(p).read_bytes()).hexdigest()==h for p,h in frozen['files'].items())
        print(json.dumps({'paid_requests':len(transport.calls),'failure':error or (report or {}).get('error_code'),
                          'diagnosis_generated':bool(report and report.get('raw_output')),'reserved_or_estimated_cny':str(transport.spent)}))


if __name__=='__main__':asyncio.run(main())
