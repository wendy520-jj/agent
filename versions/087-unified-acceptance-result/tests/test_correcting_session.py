"""HTTP replay/MOCK integration; no live calls and no model-quality claims."""
import asyncio
from datetime import datetime
from decimal import Decimal
import json
from pathlib import Path

import httpx
import pytest

from app.inference.manager import CompatibleProvider, InferenceManager, ModelConfig
from app.investigation.correcting_session import SharedBudget, run_investigation
from app.investigation.inputs import build_initial_alert
from app.persistence.database import initialize_database, get_connection
from app.rag.retrieval import RunbookRetriever
from app.tools.investigation import create_registry


SAVED = Path('reports/cloud-contract-acceptance-preparation/case/paid-calls.json')
FIXTURE = Path('reports/cloud-contract-acceptance-preparation/available.json')


async def replay(tmp_path, mode='success', *, enabled=True, raw_override=None, correction_override=None):
    originals = json.loads(SAVED.read_text(encoding='utf-8'))
    records = json.loads(FIXTURE.read_text(encoding='utf-8'))
    db = tmp_path / 'temporary.sqlite3'
    initialize_database(db)
    with get_connection(db) as conn:
        conn.executemany('INSERT INTO metric_samples(service,metric,value,observed_at) VALUES (?,?,?,?)',
            [(x['service'], x['metric'], x['value'], x['observed_at'])
             for x in records['alert_samples'] + records['historical_samples']])
    alert = build_initial_alert(event_id='00000000-0000-4000-8000-000000000001',
        service=records['service'], alert_at=datetime.fromisoformat(records['alert_at']), samples=records['alert_samples'])
    retriever = RunbookRetriever.from_directory()
    now = [0.0]
    ledger = SharedBudget(call_cap=4 if mode == 'calls' else 5)
    sent, snapshots, cancelled = [], [], []

    async def checkpoint(state):
        snapshots.append(json.loads(json.dumps(state)))
        return True

    def respond(request):
        body = json.loads(request.content)
        sent.append(body)
        n = len(sent)
        if n <= 3:
            payload = json.loads(originals[n - 1]['raw_response'])
            if mode == 'repeat':
                source = originals[0 if n <= 2 else 1]
                answer = json.loads(source['raw_response'])['choices'][0]['message']['content']
                answer = json.loads(answer)
                if n != 2:
                    answer['type'] = 'json_object'
                payload['choices'][0]['message']['content'] = json.dumps(answer, ensure_ascii=False)
            if n == 3:
                if raw_override is not None:
                    payload['choices'][0]['message']['content'] = raw_override
                if mode == 'truncated':
                    payload['choices'][0]['finish_reason'] = 'length'
                if mode == 'money':
                    ledger.cny_cap = ledger.reserved_cny + Decimal('.15')
                if mode == 'time':
                    now[0] = 60.0  # Investigation deadline exhausted before correction.
                if mode == 'short_time':
                    now[0] = 40.0  # 20s left: shorter than45 but enough for a quick MOCK correction.
                if mode == 'short_timeout':
                    now[0] = 59.9  # Only100ms left for this integration cancellation test.
                if mode == 'missing':
                    payload['choices'][0]['message']['content'] = '{"notes":[],"type":"json_object"}'
                if mode == 'nested':
                    payload['choices'][0]['message']['content'] = '{"action":"finish","notes":[{}],"type":"json_object"}'
                if mode == 'json':
                    payload['choices'][0]['message']['content'] = '{'
                if mode == 'finish_tool':
                    payload['choices'][0]['message']['content'] = '{"action":"finish","tool":"query_metrics","type":"json_object"}'
                if mode == 'http':
                    return httpx.Response(500, json={'error': 'MOCK HTTP failure'})
            return httpx.Response(200, json=payload)
        if n == 4:
            assert snapshots[-1]['model_calls'] == 4  # committed/checkpointed before correction await
            answer = json.loads(originals[2]['raw_response'])['choices'][0]['message']['content']
            answer = {k: v for k, v in json.loads(answer).items() if k != 'type'}
            if correction_override is not None:
                answer = correction_override
            if mode == 'invalid':
                answer['type'] = 'json_object'
            elif mode == 'changed':
                answer = {'action':'call_tool','tool':'search_runbooks','parameters':{'query':'MOCK'},'notes':[]}
            elif mode == 'added':
                answer['parameters'] = {}  # valid schema, but not deletion-only
            elif mode == 'correction_http':
                return httpx.Response(500, json={'error': 'MOCK correction failed'})
            elif mode == 'report_time':
                now[0] = 66.0  # correction returned, only 44s left of total 110s.
            elif mode == 'report_money':
                ledger.cny_cap = ledger.reserved_cny + Decimal('.001')
        else:
            assert n == 5
            if mode == 'report_http':
                return httpx.Response(500, json={'error': 'MOCK report failure'})
            catalogue = json.loads(body['messages'][0]['content'].split('\nDiagnosis evidence: ', 1)[1])
            source = catalogue['runbooks'][0]
            answer = {'summary': 'MOCK 离线报告，根因待人工核实。',
                'facts': [{k: f[k] for k in ('evidence_id', 'value', 'unit')} for f in catalogue['facts']],
                'conclusions': [{'conclusion_id': 'm1', 'kind': 'method',
                    'statement': 'MOCK 手册方法，需进一步核实。', 'evidence_ids': [],
                    'citations': [{'source_id': source['source_id'], 'quote': source['text']}],
                    'gaps': ['orders值班/SRE需取得可比依赖历史；没有历史不能证明升高。']}]}
        return httpx.Response(200, json={'model': 'MOCK_REPLAY_NOT_MODEL_SCORE',
            'usage': {'prompt_tokens': 10, 'completion_tokens': 10},
            'choices': [{'finish_reason': 'stop', 'message': {'content': json.dumps(answer, ensure_ascii=False)}}]})

    config = ModelConfig(model='deepseek-flash', retries=0, json_output=True, thinking_mode='disabled',
                         attempt_timeout=40, total_timeout=45, max_output_tokens_limit=2048)
    async def async_respond(request):
        response = respond(request)
        if mode == 'short_timeout' and len(sent) == 4:
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.append(True)
        return response
    async with httpx.AsyncClient(transport=httpx.MockTransport(async_respond), trust_env=False) as client:
        result = await run_investigation(InferenceManager(CompatibleProvider(config, client)),
            create_registry(db, retriever=retriever), alert, retriever, enable_format_correction=enabled,
            budget=ledger, checkpoint=checkpoint, clock=lambda: now[0])
    result['mock_transport_cancelled'] = bool(cancelled)
    return result, sent, snapshots


def test_full_graph_correction_then_original_report_gate(tmp_path):
    result, sent, snapshots = asyncio.run(replay(tmp_path))
    state, report, ledger = result['state'], result['report'], result['budget']
    assert len(sent) == len(ledger.records) == 5
    assert [r['phase'] for r in ledger.records] == ['planning'] * 3 + ['correction', 'report']
    assert ledger.records[2]['status'] == 'failed' and ledger.records[3]['status'] == 'succeeded'
    assert state['status'] == 'needs_review' and state['model_calls'] == 4 and state['tool_calls'] == 2
    assert all(e['availability'] == 'available' for e in state['evidence'])
    assert state['evidence'][0]['items'][0]['mean'] == 96.3
    assert any(e.get('raw_output', '').startswith('{"type"') for e in state['trace'])
    assert any(e['event'] == 'format_corrected' for e in state['trace'])
    assert report['checks']['structure_passed'] and report['checks']['integrity_passed']
    assert not report['checks']['review_complete'] and not result['diagnosis_passed']
    assert ledger.reserved_cny <= 1
    assert 'Structure errors:' in sent[3]['messages'][0]['content']
    assert sent[4]['max_tokens'] == 2048


def test_full_flow_can_correct_with_less_than_45_seconds_remaining(tmp_path):
    result, sent, _ = asyncio.run(replay(tmp_path, 'short_time'))
    assert len(sent) == 5 and result['state']['stop_reason'] == 'model_finished'
    correction = result['budget'].records[3]
    assert correction['phase'] == 'correction' and correction['effective_timeout_seconds'] == 20
    assert correction['status'] == 'succeeded'
    assert result['budget'].records[4]['phase'] == 'report'
    assert result['budget'].records[4]['effective_timeout_seconds'] == 45
    assert result['report']['checks']['structure_passed'] and not result['diagnosis_passed']


def test_full_flow_correction_deadline_cancels_without_report_or_refund(tmp_path):
    result, sent, _ = asyncio.run(replay(tmp_path, 'short_timeout'))
    assert len(sent) == len(result['budget'].records) == 4
    assert result['state']['model_calls'] == 4 and result['state']['tool_calls'] == 2
    assert result['state']['stop_reason'] == 'shared_call_timeout'
    assert result['mock_transport_cancelled']
    assert result['state']['trace'][-1]['event'] == 'correction_failed'
    record = result['budget'].records[-1]
    assert record['status'] == 'cancelled' and not record['usage_complete']
    assert record['effective_timeout_seconds'] == pytest.approx(.1)
    assert result['budget'].reserved_cny == sum(Decimal(r['reserved_cny']) for r in result['budget'].records)
    assert result['report'] is None and not result['diagnosis_passed']


@pytest.mark.parametrize('mode,expected_calls,reason', [
    ('invalid', 4, 'invalid_model_output'),
    ('changed', 4, 'Locked action/tool/parameters changed during correction'),
    ('added', 4, 'Locked action/tool/parameters changed during correction'),
    ('calls', 3, 'shared_call_budget_insufficient'),
    ('money', 3, 'shared_money_budget_insufficient'),
    ('time', 3, 'shared_time_budget_insufficient'),
    ('missing', 3, 'invalid_model_output'),
    ('json', 3, 'invalid_model_output'),
    ('finish_tool', 3, 'invalid_model_output'),
    ('http', 3, 'provider_http_500'),
    ('correction_http', 4, 'provider_http_500'),
])
def test_failures_stop_without_report_or_retry(tmp_path, mode, expected_calls, reason):
    result, sent, _ = asyncio.run(replay(tmp_path, mode))
    assert len(sent) == len(result['budget'].records) == expected_calls
    assert result['budget'].records[-1]['status'] in ('failed', 'succeeded')
    assert result['state']['status'] == 'failed' and result['state']['stop_reason'] == reason
    assert result['report'] is None and not result['diagnosis_passed']
    assert sum(r['phase'] == 'correction' for r in result['budget'].records) <= 1
    assert result['budget'].reserved_cny == sum(Decimal(r['reserved_cny']) for r in result['budget'].records)
    assert result['budget'].reserved_cny > 0  # No refund for failed/unknown usage.
    if mode in ('changed', 'added'):
        assert result['state']['trace'][-1]['raw_output'] == result['budget'].records[-1]['raw_output']
        assert result['state']['trace'][-1]['model_call']['attempts'] == 1


def test_correction_is_disabled_by_default(tmp_path):
    result, sent, _ = asyncio.run(replay(tmp_path, enabled=False))
    assert len(sent) == 3 and result['state']['stop_reason'] == 'invalid_model_output'
    assert not any(t['event'] == 'correction_started' for t in result['state']['trace'])
    assert result['report'] is None


def test_a_later_planning_failure_cannot_trigger_second_correction(tmp_path):
    result, sent, _ = asyncio.run(replay(tmp_path, 'repeat'))
    assert len(sent) == 3 and result['state']['stop_reason'] == 'correction_already_attempted'
    assert [r['phase'] for r in result['budget'].records] == ['planning', 'correction', 'planning']
    assert result['state']['tool_calls'] == 1 and result['report'] is None
    assert result['state']['evidence'][0]['availability'] == 'available'


@pytest.mark.parametrize('mode,expected_calls,code', [
    ('report_time', 4, 'shared_time_budget_insufficient'),
    ('report_money', 4, 'shared_money_budget_insufficient'),
    ('report_http', 5, 'provider_http_500'),
])
def test_report_admission_and_failure_still_fail_closed(tmp_path, mode, expected_calls, code):
    result, sent, _ = asyncio.run(replay(tmp_path, mode))
    assert len(sent) == len(result['budget'].records) == expected_calls
    assert result['state']['status'] == 'needs_review'
    assert result['report']['error_code'] == code
    assert not result['diagnosis_passed']
