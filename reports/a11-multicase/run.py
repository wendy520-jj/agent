"""One frozen paired batch. Default command never sends a model request."""
import argparse
import asyncio
from dataclasses import asdict
from decimal import Decimal
import hashlib
import importlib
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from time import perf_counter

import httpx

from app.inference.manager import ModelConfig, CompatibleProvider, InferenceManager
from app.investigation.correcting_session import SharedBudget,run_investigation
from app.investigation.inputs import InitialAlert
from app.rag.retrieval import RunbookRetriever

base=importlib.import_module('reports.final-five-call-acceptance.run')
e=importlib.import_module('reports.a11-multicase.evaluation')
ROOT=Path(__file__).resolve().parent
MAX_CALLS=24  # Four dynamic runs*5 + four fixed reports*1.
MAX_CNY=Decimal(4)


def save(path,value):base.save(path,value)


def verify():
    a=json.loads((ROOT/'batch-authorization.json').read_text(encoding='utf-8'))
    fpath=ROOT/'freeze.json';f=json.loads(fpath.read_text(encoding='utf-8'))
    if not (a['max_calls']==MAX_CALLS and Decimal(a['max_cny'])==MAX_CNY and a['explicit_user_authorization']
            and a['freeze_sha256']==hashlib.sha256(fpath.read_bytes()).hexdigest()
            and all(hashlib.sha256(Path(p).read_bytes()).hexdigest()==h for p,h in f['files'].items())):
        raise PermissionError('Batch authorization/freeze mismatch')


class BatchTransport(base.RecordingTransport):
    def __init__(self,output,budget,global_ledger,*,inner=None):
        super().__init__(output,budget,inner=inner)
        self.global_ledger=global_ledger

    async def handle_async_request(self,request):
        body=json.loads(await request.aread())
        # Reference manifest is never loaded here or passed to a model.
        if 'EVALUATOR_ONLY_CANARY' in json.dumps(body):raise httpx.TransportError('Evaluator leakage blocked')
        upper=len(json.dumps(body.get('messages',[]),ensure_ascii=False).encode())+16384
        reserve=base.money(upper,body.get('max_tokens',0))
        g=self.global_ledger
        if g['calls']>=MAX_CALLS or Decimal(g['reserved_cny'])+reserve>MAX_CNY:
            raise httpx.TransportError('Global batch budget exhausted')
        g['calls']+=1;g['reserved_cny']=str(Decimal(g['reserved_cny'])+reserve)
        save(ROOT/'batch/budget.json',g)
        return await super().handle_async_request(request)


async def execute():
    verify()
    batch=ROOT/'batch';batch.mkdir(exist_ok=False)
    global_ledger={'calls':0,'reserved_cny':'0','cap_calls':MAX_CALLS,'cap_cny':str(MAX_CNY)}
    save(batch/'budget.json',global_ledger)
    assert base.setting('AIOPS_LLM_ENDPOINT')==base.ENDPOINT and base.setting('AIOPS_LLM_MODEL')=='deepseek-flash'
    config=ModelConfig(endpoint=base.ENDPOINT,model='deepseek-flash',api_key=base.setting('AIOPS_LLM_API_KEY'),
        thinking_mode='disabled',attempt_timeout=40,total_timeout=45,retries=0,concurrency=1,
        json_output=True,max_output_tokens_limit=2048)
    assert config.api_key.get_secret_value()
    save(batch/'config.json',config.model_dump(mode='json',exclude={'api_key'}))
    retriever=RunbookRetriever.from_directory()
    # Alternate order; no model or scoring changes between cases/arms.
    schedule=[(case,arm) for i,case in enumerate(['N01','N02','N03','N04'])
              for arm in (['dynamic','fixed'] if i%2==0 else ['fixed','dynamic'])]
    outcomes=[];global_stop=None
    for case_id,arm in schedule:
        verify()
        if global_ledger['calls']>=MAX_CALLS or Decimal(global_ledger['reserved_cny'])>=MAX_CNY:
            global_stop='global_budget_exhausted'
        if global_stop:
            output=batch/(case_id+'-'+arm);output.mkdir(exist_ok=False)
            outcome={'case':case_id,'arm':arm,'status':'skipped','failure':global_stop,'paid_calls':0,
                     'tool_calls':0,'report_generated':False,'scoring':'not_executed'}
            save(output/'outcome.json',outcome);outcomes.append(outcome);save(batch/'outcomes.json',outcomes)
            continue
        fixture=json.loads((ROOT/f'fixtures/{case_id}.json').read_text(encoding='utf-8'))
        output=batch/(case_id+'-'+arm);output.mkdir(exist_ok=False)
        budget=SharedBudget();latest=None;result=None;failure=None;start=perf_counter()
        alert=InitialAlert.model_validate(fixture['alert'])
        save(output/'initial-alert.json',alert.model_dump(mode='json'))
        async def checkpoint(state):
            nonlocal latest
            latest=state
            save(output/'state.json',state);save(output/'trace.json',state['trace']);save(output/'budget.json',asdict(budget))
            return True
        transport=BatchTransport(output,budget,global_ledger)
        try:
            with TemporaryDirectory(prefix='a11-'+case_id+'-') as temp:
                registry=e.make_registry(fixture,Path(temp)/'case.sqlite3',retriever)
                async with httpx.AsyncClient(transport=transport,trust_env=False) as client:
                    manager=InferenceManager(CompatibleProvider(config,client))
                    if arm=='dynamic':
                        result=await run_investigation(manager,registry,alert,retriever,enable_format_correction=True,
                            budget=budget,checkpoint=checkpoint,task_id='a11-'+case_id)
                    else:result=await e.run_fixed(manager,registry,alert,retriever,budget,checkpoint,'a11-'+case_id)
                report=result.get('report')
                if report:
                    save(output/'diagnosis.json',report)
                    if report.get('raw_output') is not None:(output/'diagnosis-raw.txt').write_text(report['raw_output'],encoding='utf-8')
                if result.get('state') is not None:await checkpoint(result['state'])
        except Exception as error:failure=type(error).__name__
        finally:
            save(output/'budget.json',asdict(budget))
            outcome={'case':case_id,'arm':arm,'failure':failure or (result or {}).get('error_code')
                or ((result or {}).get('report') or {}).get('error_code'),
                'status':latest.get('status') if latest else None,'stop_reason':latest.get('stop_reason') if latest else None,
                'paid_calls':len(transport.calls),'tool_calls':latest.get('tool_calls',0) if latest else 0,
                'corrections':sum(r['phase']=='correction' for r in budget.records),
                'report_generated':bool(result and result.get('report') and result['report'].get('raw_output')),
                'elapsed_seconds':perf_counter()-start,'reserved_cny':str(budget.reserved_cny),'scoring':'deferred_until_batch_end'}
            save(output/'outcome.json',outcome);outcomes.append(outcome)
            save(batch/'outcomes.json',outcomes)
            print(json.dumps(outcome),flush=True)
            if transport.calls and transport.calls[-1].get('response_status') in (401,403,429):
                global_stop='provider_auth_or_rate_limit_stop'
    verify()
    save(batch/'finished.json',{'completed_runs':len(outcomes),'expected_runs':8,'global_budget':global_ledger,
        'all_failures_preserved':True,'no_tuning_during_batch':True,'implementation':'a0bea04',
        'run_commit':subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip()})


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--execute-frozen-batch',action='store_true')
    if p.parse_args().execute_frozen_batch:asyncio.run(execute())
    else:print(json.dumps({'status':'prepared_no_model_call','max_calls':MAX_CALLS,'max_cny':str(MAX_CNY),'runs':8}))
