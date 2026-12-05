"""Unified decision-format policy; all generation here is HTTP Mock/replay."""
import asyncio
from decimal import Decimal
import json
from pathlib import Path
import runpy

import httpx
import pytest

from app.inference.manager import CompatibleProvider, InferenceManager, InferenceError, ModelConfig
from app.investigation.format_correction import CorrectionBudget, CorrectionStopped, correction_plan, correction_prompt, correct_once
from app.investigation.graph import InvestigationDecision


replay = runpy.run_path('tests/test_correcting_session.py')['replay']


def saved_answer(folder):
    row = json.loads(Path(folder,'case/paid-calls.json').read_text(encoding='utf-8'))[2]
    return json.loads(row['raw_response'])['choices'][0]['message']['content']


REPAIRABLE = {
    'saved_extra_type': saved_answer('reports/cloud-contract-acceptance-preparation'),
    'saved_281_notes': saved_answer('reports/final-five-call-acceptance'),
    'notes_string': json.dumps({'action':'finish','notes':'not a list'}),
    'notes_null': json.dumps({'action':'finish','notes':None}),
    'notes_object': json.dumps({'action':'finish','notes':{'text':'wrong type'}}),
    'notes_nonstring_item': json.dumps({'action':'finish','notes':[{},17]}),
    'notes_too_many': json.dumps({'action':'finish','notes':['n']*6}),
    'combined_extras_and_notes': json.dumps({'action':'finish','notes':['n'*201], 'type':'json_object','metadata':{}}),
}
UNREPAIRABLE = {
    'missing_action':'{"notes":[]}',
    'bad_action':'{"action":"repair","notes":[]}',
    'action_type':'{"action":1,"notes":null}',
    'tool_missing':'{"action":"call_tool","notes":"bad"}',
    'tool_type':'{"action":"call_tool","tool":27,"notes":[]}',
    'tool_empty':'{"action":"call_tool","tool":"","notes":[]}',
    'tool_too_long':json.dumps({'action':'call_tool','tool':'x'*81,'notes':None}),
    'parameters_type':'{"action":"call_tool","tool":"query_metrics","parameters":[],"notes":[]}',
    'parameters_null':'{"action":"call_tool","tool":"query_metrics","parameters":null,"notes":[]}',
    'parameters_too_many':json.dumps({'action':'call_tool','tool':'query_metrics','parameters':{str(i):i for i in range(13)},'notes':[]}),
    'finish_has_tool':'{"action":"finish","tool":"query_metrics","notes":[]}',
    'finish_has_parameters':'{"action":"finish","parameters":{"metric":"cpu_percent"},"notes":[]}',
    'broken_json':'{"action":"finish",',
    'markdown_fence':'```json\n{"action":"finish","notes":[]}\n```',
    'root_list':'[{"action":"finish"}]',
    'duplicate_key':'{"action":"call_tool","action":"finish","notes":null}',
    'nonfinite':'{"action":"finish","notes":null,"metadata":NaN}',
    'overflow':'{"action":"finish","notes":null,"metadata":1e999}',
}


@pytest.mark.parametrize('case', list(REPAIRABLE))
def test_repairable_formats_go_through_full_graph_and_report(tmp_path, case):
    revised = {'action':'finish','notes':['MOCK：历史参考96.3ms不是健康证明，根因待核实。']}
    result, requests, _ = asyncio.run(replay(tmp_path, raw_override=REPAIRABLE[case], correction_override=revised))
    assert len(requests) == 5 and result['state']['model_calls'] == 4
    assert result['report']['checks']['structure_passed'] and not result['diagnosis_passed']
    event = next(t for t in result['state']['trace'] if t['event']=='format_corrected')
    assert event['original_raw_preserved'] == REPAIRABLE[case]
    assert event['raw_correction'] == json.dumps(revised,ensure_ascii=False)
    assert event['locked_controls_unchanged'] and event['original_schema_rechecked']
    assert not event['correction_audit']['semantic_preservation_proven']
    assert event['correction_audit']['semantic_review_status']=='needs_independent_review'
    assert any(d['field']=='notes' for d in event['correction_audit']['field_diff'])
    prompt=requests[3]['messages'][0]['content']
    assert 'Server evidence:' in prompt and '96.3' in prompt and 'orders-database#checks' in prompt
    assert '已确认根因' not in prompt  # no injected acceptance answer


@pytest.mark.parametrize('case', list(UNREPAIRABLE))
def test_controls_or_unreliable_json_stop_before_correction(tmp_path, case):
    result, requests, _ = asyncio.run(replay(tmp_path,raw_override=UNREPAIRABLE[case]))
    assert len(requests)==3 and result['report'] is None
    assert result['state']['stop_reason']=='invalid_model_output'
    assert not any(r['phase']=='correction' for r in result['budget'].records)
    with pytest.raises(CorrectionStopped):correction_plan(UNREPAIRABLE[case])


@pytest.mark.parametrize('changed', ['action','tool','parameters','parameter_number_type','parameter_nested_value'])
def test_correction_cannot_change_execution_controls(changed):
    original={'action':'call_tool','tool':'query_metrics','parameters':{'limit':1,'nested':{'id':'a'}},'notes':['x'*201]}
    corrected={**original,'notes':['short']}
    if changed=='action':corrected={'action':'finish','notes':['short']}
    if changed=='tool':corrected['tool']='query_dependency_metrics'
    if changed=='parameters':corrected['parameters']={}
    if changed=='parameter_number_type':corrected['parameters']={'limit':1.0,'nested':{'id':'a'}}
    if changed=='parameter_nested_value':corrected['parameters']={'limit':1,'nested':{'id':'b'}}
    async def run():
        def respond(request):return httpx.Response(200,json={'choices':[{'finish_reason':'stop',
            'message':{'content':json.dumps(corrected)}}]})
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            manager=InferenceManager(CompatibleProvider(ModelConfig(retries=0),client))
            budget=CorrectionBudget(5,3,Decimal(1))
            with pytest.raises(CorrectionStopped,match='Locked action/tool/parameters') as error:
                await correct_once(manager,json.dumps(original),budget,evidence={'catalogue':{'facts':[]}})
            assert budget.used_calls==4 and budget.attempted
            assert error.value.correction_audit['field_diff']
            assert not error.value.correction_audit['semantic_preservation_proven']
    asyncio.run(run())


def test_schema_advertises_existing_notes_bounds_and_valid_decision_needs_no_repair():
    schema=InvestigationDecision.model_json_schema()['properties']['notes']
    assert schema['maxItems']==5 and schema['items']['maxLength']==200
    with pytest.raises(CorrectionStopped,match='No structural failure'):
        correction_plan('{"action":"finish"}')  # notes default remains allowed
    with pytest.raises(CorrectionStopped,match='Trusted evidence required'):
        correction_prompt(REPAIRABLE['saved_281_notes'])


def test_notes_rewrite_is_not_a_programmatic_semantic_proof(tmp_path):
    revised={'action':'finish','notes':['MOCK unsupported claim: every service is healthy.']}
    result,_,_=asyncio.run(replay(tmp_path,raw_override=REPAIRABLE['saved_281_notes'],correction_override=revised))
    event=next(t for t in result['state']['trace'] if t['event']=='format_corrected')
    assert event['original_schema_rechecked'] and not event['diagnosis_passed']
    assert event['correction_audit']['semantic_review_status']=='needs_independent_review'
    # Report is independently generated from original evidence, not rewritten notes.
    assert 'every service is healthy' not in result['report']['request_prompt']
    assert not result['diagnosis_passed']


@pytest.mark.parametrize('source', ['saved_extra_type','saved_281_notes'])
@pytest.mark.parametrize('mode,expected_calls,reason', [
    ('calls',3,'shared_call_budget_insufficient'),
    ('money',3,'shared_money_budget_insufficient'),
    ('time',3,'shared_time_budget_insufficient'),
    ('short_timeout',4,'shared_call_timeout'),
    ('invalid',4,'invalid_model_output'),
    ('changed',4,'Locked action/tool/parameters changed during correction'),
    ('truncated',3,'truncated_output'),
])
def test_both_saved_failures_obey_budget_deadline_and_single_attempt(tmp_path, source, mode, expected_calls, reason):
    result, sent, _=asyncio.run(replay(tmp_path,mode,raw_override=REPAIRABLE[source],
        correction_override={'action':'finish','notes':['MOCK: short planning notes, root unknown.']}))
    assert len(sent)==len(result['budget'].records)==expected_calls
    assert result['state']['stop_reason']==reason and result['report'] is None
    assert result['budget'].reserved_cny==sum(Decimal(r['reserved_cny']) for r in result['budget'].records)
    assert sum(r['phase']=='correction' for r in result['budget'].records)<=1
    if expected_calls==4:
        audit=result['state']['trace'][-1]['correction_audit']
        assert audit['original_raw']==REPAIRABLE[source]
        assert not audit['semantic_preservation_proven']


def test_original_200_character_boundary_remains_strict():
    InvestigationDecision.model_validate({'action':'finish','notes':['字'*200]})
    with pytest.raises(ValueError):
        InvestigationDecision.model_validate({'action':'finish','notes':['字'*201]})


def test_old_live_approval_does_not_authorize_changed_implementation(monkeypatch):
    import importlib
    old=importlib.import_module('reports.final-five-call-acceptance.run')
    monkeypatch.setattr(old,'setting',lambda name:pytest.fail('No key read with stale freeze'))
    with pytest.raises(PermissionError,match='Frozen implementation changed'):
        asyncio.run(old.execute())


def test_oversized_evidence_is_not_silently_truncated_or_sent():
    async def run():
        def respond(request):pytest.fail('Oversized correction must not call the provider')
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            manager=InferenceManager(CompatibleProvider(ModelConfig(retries=0),client))
            budget=CorrectionBudget(5,3,Decimal(1))
            with pytest.raises(CorrectionStopped):
                await correct_once(manager,REPAIRABLE['saved_281_notes'],budget,
                    evidence={'catalogue':{'facts':[{'text':'x'*16000}]}})
            assert not budget.attempted and budget.used_calls==3 and budget.remaining_cny==1
    asyncio.run(run())


@pytest.mark.parametrize('case,tool,params,reason', [
    ('scope','query_metrics',{'service':'other','metric':'error_rate'},'invalid_tool_context'),
    ('permission','run_shell',{},'tool_not_allowed'),
    ('history','query_metric_baseline',{'metric':'dependency_latency_ms','lookback_minutes':30},'invalid_history_parameters'),
])
def test_notes_correction_keeps_original_execution_guards(tmp_path,case,tool,params,reason):
    from app.investigation.correcting_session import BudgetedManager,SharedBudget
    from app.investigation.graph import InvestigationGraph,GraphLimits
    from app.investigation.inputs import InitialAlert
    from app.tools.investigation import create_registry
    async def run():
        sent=[]
        def respond(request):
            sent.append(request)
            answer={'action':'call_tool','tool':tool,'parameters':params,'notes':'wrong list type' if len(sent)==1 else ['MOCK short notes']}
            return httpx.Response(200,json={'choices':[{'finish_reason':'stop','message':{'content':json.dumps(answer)}}]})
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            manager=BudgetedManager(InferenceManager(CompatibleProvider(ModelConfig(retries=0),client)),SharedBudget())
            graph=InvestigationGraph(manager,create_registry(tmp_path/'never-opened.db'),
                GraphLimits(max_model_calls=4,max_tool_calls=2),history_lookback=True,format_correction=manager)
            alert=InitialAlert.model_validate_json(Path('reports/final-five-call-acceptance/case/initial-alert.json').read_text(encoding='utf-8'))
            state=await graph.run(alert)
            assert state['stop_reason']==reason and state['tool_calls']==0
            assert len(sent)==2
            event=next(t for t in state['trace'] if t['event']=='format_corrected')
            assert event['locked_controls_unchanged'] and not event['diagnosis_passed']
    asyncio.run(run())


def test_rewritten_notes_cannot_convert_a_repeated_query_to_success(tmp_path):
    from app.investigation.correcting_session import BudgetedManager,SharedBudget
    from app.investigation.graph import InvestigationGraph,GraphLimits
    from app.investigation.inputs import InitialAlert
    from app.persistence.database import initialize_database
    from app.tools.investigation import create_registry
    async def run():
        db=tmp_path/'empty.db';initialize_database(db)
        sent=[]
        def respond(request):
            sent.append(request)
            answer={'action':'call_tool','tool':'query_metric_baseline','parameters':{'metric':'latency_ms','lookback_minutes':30},
                    'notes':'wrong type' if len(sent)==2 else ['MOCK repeated query']}
            return httpx.Response(200,json={'choices':[{'finish_reason':'stop','message':{'content':json.dumps(answer)}}]})
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            manager=BudgetedManager(InferenceManager(CompatibleProvider(ModelConfig(retries=0),client)),SharedBudget())
            graph=InvestigationGraph(manager,create_registry(db),GraphLimits(max_model_calls=4,max_tool_calls=2),
                history_lookback=True,format_correction=manager)
            alert=InitialAlert.model_validate_json(Path('reports/final-five-call-acceptance/case/initial-alert.json').read_text(encoding='utf-8'))
            state=await graph.run(alert)
            assert state['stop_reason']=='repeated_tool_request'
            assert len(sent)==3 and state['tool_calls']==1 and len(state['evidence'])==1
            assert state['status']!='needs_review'
    asyncio.run(run())


def test_still_overlong_correction_is_rejected_with_original_and_diff(tmp_path):
    result,sent,_=asyncio.run(replay(tmp_path,raw_override=REPAIRABLE['saved_281_notes'],
        correction_override={'action':'finish','notes':['x'*201]}))
    assert len(sent)==4 and result['report'] is None
    assert result['state']['stop_reason']=='invalid_model_output'
    audit=result['state']['trace'][-1]['correction_audit']
    assert audit['original_raw']==REPAIRABLE['saved_281_notes']
    assert not audit['structure_passed'] and audit['controls_unchanged']
    assert audit['field_diff'] and not audit['semantic_preservation_proven']
