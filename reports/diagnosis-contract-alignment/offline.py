"""Real tools with explicitly scripted choices; no LLM/paid calls or model score."""
import asyncio
from copy import deepcopy
from datetime import datetime, timedelta
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

import httpx

from app.inference.manager import ModelConfig, CompatibleProvider, InferenceManager
from app.inference.local_investigation import dependency_records
from app.investigation.graph import InvestigationGraph, InvestigationContext, GraphLimits
from app.investigation.report import evidence_catalogue, assess_report
from app.persistence.database import initialize_database, get_connection
from app.rag.retrieval import RunbookRetriever
from app.tools.investigation import create_registry, BaselineLookbackQuery

ROOT=Path(__file__).resolve().parent


def save(name,obj):
    (ROOT/name).write_text(json.dumps(obj,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')


async def main():
    record=Path('reports/deepseek-recorder-continuation/cloud/diagnosis.json')
    original_hash=hashlib.sha256(record.read_bytes()).hexdigest()
    records=json.loads(Path('reports/deepseek-dynamic-validation/available.json').read_text(encoding='utf-8'))
    first=json.loads(Path('reports/deepseek-dynamic-validation/case/paid-calls.json').read_text(encoding='utf-8'))[0]
    source=json.loads(Path('reports/deepseek-recorder-continuation/cloud/state.json').read_text(encoding='utf-8'))
    initial={'initial_alert':source['initial_alert'],'evidence':[],'trace':[],'model_calls':0,'tool_calls':0,
             'seen_requests':[],'decision':None,'pending_request':None,'status':'running','stop_reason':None,'notes':[]}
    at=datetime.fromisoformat(records['alert_at'])
    actions={
        'baseline':{'tool':'query_metric_baseline','parameters':{'metric':'error_rate','lookback_minutes':30}},
        'dependency':{'tool':'query_dependency_metrics','parameters':{'start':(at-timedelta(minutes=30)).isoformat(),'end':at.isoformat(),'limit':100}},
        'manual':{'tool':'search_runbooks','parameters':{'query':'orders 服务排查方法','top_k':3}}}
    results={}
    with TemporaryDirectory(prefix='diagnosis-contract-offline-') as temp:
        path=Path(temp)/'tools.db';initialize_database(path)
        with get_connection(path) as conn:
            conn.executemany('INSERT INTO metric_samples(service,metric,value,observed_at) VALUES(?,?,?,?)',
                [(x['service'],x['metric'],x['value'],x['observed_at']) for x in records['historical_samples']+records['alert_samples']])
        async def dependency(q):return await dependency_records(records,q)
        retriever=RunbookRetriever.from_directory();registry=create_registry(path,dependency_query=dependency,retriever=retriever)
        def forbidden(request):raise AssertionError('No model requests permitted')
        async with httpx.AsyncClient(transport=httpx.MockTransport(forbidden)) as client:
            manager=InferenceManager(CompatibleProvider(ModelConfig(retries=0),client))
            old=InvestigationGraph(manager,registry,limits=GraphLimits(max_tool_calls=2),history_lookback=True)
            old.structured_planning=True
            assert old._prompt(initial)==first['request']['messages'][0]['content']
            fixed=InvestigationGraph(manager,registry,limits=GraphLimits(max_tool_calls=2),history_lookback=True,report_contract=True)
            fixed.structured_planning=True
            prompt=fixed._prompt(initial)
            assert '完整验收要求至少一条kind=method' in prompt and '三类齐备至少3次' in prompt
            assert 'no dependency baseline' in prompt and 'only if stored' in prompt
            (ROOT/'proposed-planning-input.txt').write_text(prompt,encoding='utf-8')
            for name,limit,sequence in [('current_two',2,['baseline','dependency','manual']),
                                       ('feasible_two',2,['dependency','manual']),
                                       ('complete_three',3,['baseline','dependency','manual'])]:
                graph=InvestigationGraph(manager,registry,limits=GraphLimits(max_tool_calls=limit),history_lookback=True,report_contract=True)
                state=deepcopy(initial);attempts=[]
                for key in sequence:
                    state['decision']={'action':'call_tool',**deepcopy(actions[key]),'notes':['SCRIPTED_OFFLINE_NOT_MODEL_CHOICE']}
                    update=graph._prepare_tool(state);state.update(update)
                    attempts.append({'requested':key,'prepared_status':state['status']})
                    if state['status']!='running':break
                    state.update(await graph._execute_tool(state,SimpleNamespace(context=InvestigationContext())))
                results[name]={'source':'SCRIPTED_OFFLINE_REAL_TOOLS_NOT_MODEL_SCORE','attempts':attempts,
                    'tool_calls':state['tool_calls'],'state':state}
                save(name+'.json',results[name])
            assert results['current_two']['state']['stop_reason']=='tool_budget_exhausted'
            assert results['current_two']['tool_calls']==2
            assert results['feasible_two']['tool_calls']==2 and results['complete_three']['tool_calls']==3
            for name in ['current_two','feasible_two','complete_three']:
                dep=next(x for x in results[name]['state']['evidence'] if x['tool']=='query_dependency_metrics')
                assert len(dep['items'])==2 and len({x['observed_at'] for x in dep['items']})==1
            for metric in ['dependency_latency_ms','dependency_timeout_count']:
                try:BaselineLookbackQuery(metric=metric,lookback_minutes=30)
                except ValueError:pass
                else:raise AssertionError('Dependency baseline must remain unsupported')
    assert record.read_bytes() and hashlib.sha256(record.read_bytes()).hexdigest()==original_hash
    save('verification.json',{'model_calls':0,'paid_calls':0,'source':'Scripted selection with real ToolRegistry/SQLite/retrieval',
        'default_prompt_byte_identical_to_original':True,'citation_requirement_now_explicit_opt_in':True,
        'source_case_unchanged':True,'current_fixture_dependency_times':1,'dependency_rows':2,
        'dependency_baseline_enum_rejects_both_metrics':True,'three_categories_need_at_least_three_queries':True,
        'two_queries_can_cover_dependency_and_method_if_baseline_optional':True,
        'original_cloud_report_sha256':original_hash,'original_cloud_report_unchanged':True,
        'model_performance_not_measured':True})
    print('PASS: real-tool budget paths 2/2/3; default prompt identical; no dependency history; zero model calls.')


if __name__=='__main__':asyncio.run(main())
