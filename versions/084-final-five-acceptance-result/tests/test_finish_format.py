import asyncio
from decimal import Decimal
import json
from pathlib import Path

import httpx
import pytest
from pydantic import ValidationError

from app.inference.manager import ModelConfig, CompatibleProvider, InferenceManager, InferenceError
from app.investigation.graph import InvestigationDecision
from app.investigation.compact import project
from app.investigation.format_correction import CorrectionBudget,CorrectionStopped,correct_once

SAVED=Path('reports/cloud-contract-acceptance-preparation/case/paid-calls.json')


def failed():
    return json.loads(SAVED.read_text(encoding='utf-8'))[2]


def test_raw_still_rejected_and_finish_prompt_preserves_evidence():
    original=failed();text=json.loads(original['raw_response'])['choices'][0]['message']['content']
    with pytest.raises(ValidationError) as error:InvestigationDecision.model_validate_json(text)
    assert error.value.errors()[0]['loc']==('type',)
    # Replay the saved model-visible input through the revised presentation.
    old=original['request']['messages'][0]['content']
    tools=json.JSONDecoder().raw_decode(old.split('Tools:',1)[1])[0]
    payload=json.loads(old.split('\nPlanning input: ',1)[1])
    legacy=' Available tools: '+json.dumps(tools,ensure_ascii=False)+'\nPlanning input: '+json.dumps(payload,ensure_ascii=False)
    prompt,_,_=project(legacy,report_contract=True)
    actual=json.loads(prompt.split('\nPlanning input: ',1)[1])
    assert '本轮唯一回答格式' in prompt
    assert 'json_object' not in prompt
    assert 'final_decision_rule' not in actual and 'remaining_information' not in actual
    assert 'query_dependency_metrics' in actual['unqueried_tools']
    assert actual['tool_evidence']==payload['tool_evidence']
    assert 'Tools:[]' in prompt


@pytest.mark.parametrize('mode',['success','invalid','changed','calls','money'])
def test_bounded_correction_only_structure_and_revalidates(mode):
    raw=json.loads(failed()['raw_response'])['choices'][0]['message']['content']
    body=json.loads(raw)
    # Explicit MOCK model correction, not a real model achievement.
    corrected={k:v for k,v in body.items() if k!='type'}
    if mode=='invalid':corrected['unexpected']=True
    if mode=='changed':corrected['notes']=['Changed investigation meaning']
    async def run():
        requests=[]
        def reply(req):
            requests.append(json.loads(req.content))
            return httpx.Response(200,json={'model':'MOCK','usage':{'prompt_tokens':1,'completion_tokens':1},
                'choices':[{'finish_reason':'stop','message':{'content':json.dumps(corrected,ensure_ascii=False)}}]})
        async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as client:
            manager=InferenceManager(CompatibleProvider(ModelConfig(retries=0,json_output=True),client))
            budget=CorrectionBudget(4 if mode=='calls' else 5,3,Decimal('.01') if mode=='money' else Decimal(1))
            if mode=='success':
                result=await correct_once(manager,raw,budget)
                assert result['decision']['action']=='finish' and not result['diagnosis_passed']
                assert result['original_raw_preserved']==raw and result['original_schema_rechecked']
                with pytest.raises(CorrectionStopped):await correct_once(manager,raw,budget)
            else:
                expected=InferenceError if mode=='invalid' else CorrectionStopped
                with pytest.raises(expected) as error:await correct_once(manager,raw,budget)
                if mode=='invalid':assert error.value.code=='invalid_model_output'
            assert len(requests)==(0 if mode in ['calls','money'] else 1)
            if requests:
                prompt=requests[0]['messages'][0]['content']
                assert 'Structure errors:' in prompt and '额外调用手册' not in prompt
                assert budget.attempted and budget.used_calls==4
    asyncio.run(run())


def test_structural_correction_cannot_bypass_original_service_guard(tmp_path):
    from app.investigation.graph import InvestigationGraph
    from app.tools.investigation import create_registry
    raw=json.dumps({'action':'call_tool','tool':'query_metrics','parameters':{
        'service':'other-service','metric':'error_rate','start':'2026-12-01T09:00:00Z',
        'end':'2026-12-01T10:00:00Z'},'notes':[],'type':'json_object'})
    corrected={k:v for k,v in json.loads(raw).items() if k!='type'}
    async def run():
        def reply(request):return httpx.Response(200,json={'model':'MOCK','choices':[{
            'finish_reason':'stop','message':{'content':json.dumps(corrected)}}]})
        async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as client:
            manager=InferenceManager(CompatibleProvider(ModelConfig(retries=0),client))
            result=await correct_once(manager,raw,CorrectionBudget(5,1,Decimal(1)))
            graph=InvestigationGraph(manager,create_registry(tmp_path/'never-opened.db'))
            state={'initial_alert':{'service':'orders'},'tool_calls':0,'trace':[],
                   'seen_requests':[],'decision':result['decision']}
            prepared=graph._prepare_tool(state)
            assert prepared['stop_reason']=='invalid_tool_context'
            assert 'pending_request' not in prepared
    asyncio.run(run())
