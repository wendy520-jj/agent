"""One fresh a0bea04 acceptance; reuse tested recorder, never alter the agent."""
import argparse
import asyncio
from dataclasses import asdict
from datetime import datetime
import importlib
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from time import perf_counter
from uuid import uuid4

import httpx

base = importlib.import_module('reports.final-five-call-acceptance.run')
ROOT = Path(__file__).resolve().parent


async def execute():
    base.ROOT = ROOT  # Only this process's approval lookup; old files remain untouched.
    base.verify_approval()
    output = ROOT/'case'
    output.mkdir(exist_ok=False)
    budget = base.SharedBudget()
    transport, latest, result, error = None, None, None, None
    start = perf_counter()
    try:
        assert base.setting('AIOPS_LLM_ENDPOINT') == base.ENDPOINT
        assert base.setting('AIOPS_LLM_MODEL') == 'deepseek-flash'
        config = base.ModelConfig(endpoint=base.ENDPOINT,model='deepseek-flash',
            api_key=base.setting('AIOPS_LLM_API_KEY'),thinking_mode='disabled',attempt_timeout=40,
            total_timeout=45,retries=0,concurrency=1,json_output=True,max_output_tokens_limit=2048)
        assert config.api_key.get_secret_value()
        base.save(output/'config.json',config.model_dump(mode='json',exclude={'api_key'}))
        records = json.loads((ROOT/'available.json').read_text(encoding='utf-8'))
        alert = base.build_initial_alert(event_id=str(uuid4()),service=records['service'],
            alert_at=datetime.fromisoformat(records['alert_at']),samples=records['alert_samples'])
        base.save(output/'initial-alert.json',alert.model_dump(mode='json'))
        async def checkpoint(state):
            nonlocal latest
            latest = state
            base.save(output/'graph-state.json',state)
            base.save(output/'trace.json',state['trace'])
            base.save(output/'budget.json',asdict(budget))
            return True
        with TemporaryDirectory(prefix='aiops-unified-acceptance-') as temp:
            db = Path(temp)/'case.sqlite3'
            base.initialize_database(db)
            with base.get_connection(db) as conn:
                conn.executemany('INSERT INTO metric_samples(service,metric,value,observed_at) VALUES (?,?,?,?)',
                    [(x['service'],x['metric'],x['value'],x['observed_at']) for x in records['alert_samples']+records['historical_samples']])
            async def dependency(query):return await base.dependency_records(records,query)
            retriever = base.RunbookRetriever.from_directory()
            registry = base.create_registry(db,dependency_query=dependency,retriever=retriever)
            transport = base.RecordingTransport(output,budget)
            async with httpx.AsyncClient(transport=transport,trust_env=False) as client:
                result = await base.run_investigation(base.InferenceManager(base.CompatibleProvider(config,client)),
                    registry,alert,retriever,enable_format_correction=True,budget=budget,checkpoint=checkpoint,
                    task_id='unified-decision-acceptance')
            if result.get('state') is not None:await checkpoint(result['state'])
            report = result.get('report')
            if report:
                base.save(output/'diagnosis.json',report)
                if report.get('raw_output') is not None:
                    (output/'diagnosis-raw.txt').write_text(report['raw_output'],encoding='utf-8')
    except BaseException as exc:
        error = type(exc).__name__
    finally:
        base.save(output/'budget.json',asdict(budget))
        report = (result or {}).get('report')
        state = (result or {}).get('state') or latest
        base.save(output/'outcome.json',{'frozen_implementation_commit':'a0bea04',
            'run_commit':subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip(),
            'error':error or (result or {}).get('error_code') or (report or {}).get('error_code'),
            'graph_status':state.get('status') if state else None,'stop_reason':state.get('stop_reason') if state else None,
            'report_generated':bool(report and report.get('raw_output')),
            'diagnosis_passed_before_independent_review':False,'paid_requests':len(transport.calls) if transport else 0,
            'phases':[r['phase'] for r in budget.records],
            'explicit_corrections':sum(r['phase']=='correction' for r in budget.records),
            'tool_calls':state.get('tool_calls',0) if state else 0,'reserved_cny':str(budget.reserved_cny),
            'elapsed_seconds':perf_counter()-start,'max_paid_calls':5,'budget_cny':1,'network_retries':0,
            'report_contract':True,'uniform_format_correction':True,'worker_used':False,
            'interface_note':'Cloud JSON object mode, original client schema and report scoring; no local schema grammar.'})
    base.verify_approval()
    print((output/'outcome.json').read_text(encoding='utf-8'))


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--execute-approved',action='store_true')
    if parser.parse_args().execute_approved:asyncio.run(execute())
    else:print(json.dumps({'status':'prepared_no_model_call','frozen_implementation':'a0bea04','max_calls':5,'cny':1}))
