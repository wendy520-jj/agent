"""Real local tools + explicit HTTP Mock. No live model calls."""
import asyncio
from copy import deepcopy
from datetime import datetime,timedelta
from decimal import Decimal
import importlib
import json
from pathlib import Path

import httpx
import pytest

from app.inference.manager import ModelConfig,CompatibleProvider,InferenceManager
from app.investigation.correcting_session import SharedBudget,run_investigation
from app.investigation.graph import InvestigationGraph,GraphLimits
from app.investigation.inputs import InitialAlert,tool_evidence
from app.investigation.report import assess_report
from app.rag.retrieval import RunbookRetriever
from app.tools.investigation import READ_TOOLS
from app.tools.registry import ToolContext

e=importlib.import_module('reports.a11-multicase.evaluation')
r=importlib.import_module('reports.a11-multicase.run')
ROOT=Path('reports/a11-multicase')


def fixture(case):return json.loads((ROOT/f'fixtures/{case}.json').read_text(encoding='utf-8'))


@pytest.mark.parametrize('case,availability,count',[('N01','available',4),('N02','no_data',0),('N03','available',1),('N04','unavailable',0)])
def test_actual_tool_states_and_shared_schemas(tmp_path,case,availability,count):
    async def run():
        f=fixture(case);a=InitialAlert.model_validate(f['alert']);retriever=RunbookRetriever.from_directory()
        left=e.make_registry(f,tmp_path/'left.db',retriever);right=e.make_registry(f,tmp_path/'right.db',retriever)
        context=ToolContext(a.service,READ_TOOLS)
        assert left.schemas(context)==right.schemas(context)
        params={'service':a.service,'start':(a.alert_at-timedelta(minutes=5)).isoformat(),'end':a.alert_at.isoformat(),'limit':100}
        l=tool_evidence(await left.execute('query_dependency_metrics',params,context))
        q=tool_evidence(await right.execute('query_dependency_metrics',params,context))
        assert l==q and l['availability']==availability and len(l['items'])==count
        if case=='N01':assert len({x['observed_at'] for x in l['items']})==2
        if case=='N03':assert {x['metric'] for x in l['items']}=={'dependency_latency_ms'}
        if case=='N04':assert l['error_code']=='tool_failed'
        book=await left.execute('search_runbooks',{'service':a.service,'query':a.service+' 服务排查方法','top_k':3},context)
        assert book.status=='success' and book.items
        query={**params,'metric':'latency_ms','end':(a.alert_at-timedelta(microseconds=1)).isoformat(),'alert_at':a.alert_at.isoformat()}
        baseline=tool_evidence(await left.execute('query_metric_baseline',query,context))
        assert baseline['availability']==('unavailable' if case=='N04' else 'no_data' if case=='N02' else 'available')
    asyncio.run(run())


@pytest.mark.parametrize('case',['N01','N02','N03','N04'])
def test_model_first_input_does_not_contain_reference_or_category(tmp_path,case):
    async def run():
        f=fixture(case);alert=InitialAlert.model_validate(f['alert'])
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda req:pytest.fail('No model call'))) as client:
            manager=InferenceManager(CompatibleProvider(ModelConfig(retries=0),client))
            registry=e.make_registry(f,tmp_path/'case.db',RunbookRetriever.from_directory())
            graph=InvestigationGraph(manager,registry,GraphLimits(max_tool_calls=2),history_lookback=True,report_contract=True)
            graph.structured_planning=True
            state={'initial_alert':alert.model_dump(mode='json'),'evidence':[],'trace':[],'model_calls':0,'tool_calls':0,
                'seen_requests':[],'decision':None,'pending_request':None,'status':'running','stop_reason':None,'notes':[]}
            prompt=graph._prompt(state);data=json.loads(prompt.split('\nPlanning input: ',1)[1])
            assert data['tool_evidence']==[]
            assert data['alert_observations']['event_id']==str(alert.event_id)
            assert all(k not in prompt for k in ['EVALUATOR_ONLY_CANARY','fault_reads','reference_candidate','scenario_id','fixture_id'])
    asyncio.run(run())


@pytest.mark.parametrize('arm',['dynamic','fixed'])
def test_full_mock_report_and_negative_grading(tmp_path,arm):
    async def run():
        f=fixture('N01');alert=InitialAlert.model_validate(f['alert']);retriever=RunbookRetriever.from_directory()
        registry=e.make_registry(f,tmp_path/'case.db',retriever);requests=[]
        def reply(req):
            body=json.loads(req.content);requests.append(body)
            if body['max_tokens']==2048:
                c=json.loads(body['messages'][0]['content'].split('\nDiagnosis evidence: ',1)[1]);src=c['runbooks'][0]
                answer={'summary':'MOCK: root unknown; handoff needed','facts':[{k:x[k] for k in ('evidence_id','value','unit')} for x in c['facts']],
                    'conclusions':[{'conclusion_id':'m1','kind':'method','statement':'MOCK: collect evidence per handbook',
                    'evidence_ids':[],'citations':[{'source_id':src['source_id'],'quote':src['text']}],'gaps':['MOCK: causal proof missing']}]}
            elif len(requests)==1:
                answer={'action':'call_tool','tool':'query_dependency_metrics','parameters':{'start':(alert.alert_at-timedelta(minutes=5)).isoformat(),'end':alert.alert_at.isoformat()},'notes':[]}
            elif len(requests)==2:answer={'action':'call_tool','tool':'search_runbooks','parameters':{'query':'orders 服务排查方法','top_k':3},'notes':[]}
            else:answer={'action':'finish','notes':['MOCK only']}
            return httpx.Response(200,json={'model':'MOCK_NOT_A_SCORE','usage':{'prompt_tokens':1,'completion_tokens':1},
                'choices':[{'finish_reason':'stop','message':{'content':json.dumps(answer)}}]})
        config=ModelConfig(model='deepseek-flash',thinking_mode='disabled',json_output=True,retries=0,attempt_timeout=40,total_timeout=45,max_output_tokens_limit=2048)
        async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as client:
            manager=InferenceManager(CompatibleProvider(config,client));budget=SharedBudget()
            async def checkpoint(state):return True
            if arm=='dynamic':result=await run_investigation(manager,registry,alert,retriever,enable_format_correction=True,budget=budget,checkpoint=checkpoint)
            else:result=await e.run_fixed(manager,registry,alert,retriever,budget,checkpoint,'MOCK')
        assert result['state']['tool_calls']==2
        report=result['report'];assert report['checks']['structure_passed'] and report['checks']['integrity_passed']
        assert not report['checks']['overall_passed']  # No independent semantic review yet.
        assert len(requests)==(4 if arm=='dynamic' else 1)
        assert all('EVALUATOR_ONLY_CANARY' not in json.dumps(req) for req in requests)
        bad=deepcopy(report['checks']['parsed']);bad['facts'][0]['value']+=123
        assert not assess_report(json.dumps(bad),report['catalogue'],retriever)['integrity_passed']
        bad=deepcopy(report['checks']['parsed']);bad['conclusions'][0]['citations'][0]['quote']='MADE_UP_QUOTE'
        assert not assess_report(json.dumps(bad),report['catalogue'],retriever)['integrity_passed']
        review={'binding_sha256':report['checks']['review_binding_sha256'],'reviewer':'MOCK negative semantic case',
            'summary':{'supported':False,'rationale':'Unsupported healthy/root claim would fail even with numeric integrity.'},
            'conclusions':{'m1':{'supported':True,'rationale':'Mock method quote valid'}},
            'citations':{'m1:0':{'supported':True,'rationale':'Mock exact source quote'}}}
        scored=assess_report(report['raw_output'],report['catalogue'],retriever,review)
        assert scored['review_complete'] and not scored['overall_passed']
    asyncio.run(run())


@pytest.mark.parametrize('mode',['calls','money','leak'])
def test_global_guard_blocks_before_network(tmp_path,monkeypatch,mode):
    monkeypatch.setattr(r,'ROOT',tmp_path);(tmp_path/'batch').mkdir()
    async def run():
        budget=SharedBudget(records=[{'phase':'report'}]);g={'calls':r.MAX_CALLS if mode=='calls' else 0,'reserved_cny':'3.99' if mode=='money' else '0'}
        inner=httpx.MockTransport(lambda req:pytest.fail('Guarded request must not reach network'))
        transport=r.BatchTransport(tmp_path,budget,g,inner=inner)
        async with httpx.AsyncClient(transport=transport) as client:
            body={'model':'deepseek-flash','thinking':{'type':'disabled'},'response_format':{'type':'json_object'},
                'max_tokens':2048,'messages':[{'role':'user','content':'EVALUATOR_ONLY_CANARY' if mode=='leak' else 'MOCK JSON'}]}
            with pytest.raises(httpx.TransportError):await client.post(r.base.ENDPOINT,json=body)
        assert not transport.calls
    asyncio.run(run())
