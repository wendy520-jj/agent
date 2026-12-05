import asyncio
import json
from pathlib import Path
from datetime import datetime
import httpx
import pytest
from app.inference.local_investigation import dependency_records, local_investigation_config
from app.inference.local_probe import LocalProbeProvider
from app.inference.manager import InferenceManager
from app.investigation.graph import InvestigationGraph, GraphLimits
from app.investigation.inputs import build_initial_alert
from app.investigation.hybrid import handoff
from app.tools.investigation import create_registry


@pytest.mark.parametrize('name,availability,count',[
    ('available','available',2),('no_data','no_data',0),
    ('partial','available',1),('tool_failure','unavailable',0)])
@pytest.mark.parametrize('decision',['finish','search','duplicate'])
def test_real_bootstrap_outcomes_count_budget_and_preserve_source(tmp_path,name,availability,count,decision):
    async def run():
        r=json.loads(Path(f'reports/a9-qwen15-comparison/cases/{name}.json').read_text(encoding='utf-8'))
        async def dependency(q):return await dependency_records(r,q)
        registry=create_registry(tmp_path/'unused.db',dependency_query=dependency)
        def reply(request):
            prompt=json.loads(request.content)['messages'][0]['content']
            payload=json.loads(prompt.split('\nPlanning input: ',1)[1])
            assert payload['remaining_tool_calls'] in [0,1]
            assert payload['tool_evidence'][0]['availability']==availability
            body={'action':'finish','notes':['需要人工补证']}
            if payload['remaining_tool_calls']==1 and decision=='search':
                body={'action':'call_tool','tool':'search_runbooks','parameters':{'query':'orders 服务排查方法','top_k':3},'notes':[]}
            if decision=='duplicate':
                body={'action':'call_tool','tool':'query_dependency_metrics',
                      'parameters':payload['completed_queries'][0]['model_parameters'],'notes':[]}
                body['parameters'].pop('service',None)
            return httpx.Response(200,json={'model':local_investigation_config().model,
                'choices':[{'finish_reason':'stop','message':{'content':json.dumps(body)}}]})
        async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as client:
            graph=InvestigationGraph(InferenceManager(LocalProbeProvider(local_investigation_config(),client)),registry,
                limits=GraphLimits(max_tool_calls=2),history_lookback=True,hybrid=True)
            graph.structured_planning=True
            alert=build_initial_alert(event_id='00000000-0000-4000-8000-000000000001',service=r['service'],
                alert_at=datetime.fromisoformat(r['alert_at']),samples=r['alert_samples'])
            state=await graph.run(alert)
        assert state['tool_calls']==(2 if decision=='search' else 1)
        assert state['model_calls']==(2 if decision=='search' else 1)
        if decision=='duplicate': assert state['stop_reason']=='repeated_tool_request'
        assert len(state['evidence'][0]['items'])==count
        assert state['evidence'][0]['availability']==availability
        assert state['trace'][0]['source']=='program:orders_dependency_window_v1'
        if name=='tool_failure':assert state['evidence'][0]['error_code']=='tool_failed'
        summary=handoff(state,None)
        assert summary['actual_tool_outcomes'][0]['availability']==availability
        assert summary['not_model_diagnosis'] and not summary['notification_sent']
        assert summary['recipient'] and summary['next_actions']
        report={'catalogue':None,'checks':{'parsed':{'conclusions':[{'conclusion_id':'x',
            'statement':'延迟正常且可接受','evidence_ids':[],'citations':[]}]}}}
        audit=handoff(state,report)
        assert audit['claim_review'][0]['normality_claim_requires_threshold_or_valid_baseline']
        assert audit['claim_review'][0]['semantic_passed'] is None
        assert audit['required']
        return state
    asyncio.run(run())


def test_hybrid_cannot_be_enabled_for_remote_worker():
    from app.worker import Worker
    with pytest.raises(ValueError,match='local-only'):Worker(None,local_hybrid=True)
