"""Read-only regression for one live result; never invokes a model."""
from decimal import Decimal
import hashlib
import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.investigation.graph import InvestigationDecision
from app.investigation.report import assess_report
from app.rag.retrieval import RunbookRetriever


ROOT=Path('reports/unified-decision-acceptance')


def load(name):return json.loads((ROOT/name).read_text(encoding='utf-8'))


def test_one_live_run_used_five_calls_and_one_auditable_correction():
    calls=load('case/paid-calls.json');state=load('case/graph-state.json');budget=load('case/budget.json')
    assert len(calls)==len(budget['records'])==5
    assert [c['phase'] for c in calls]==['planning']*3+['correction','report']
    assert state['model_calls']==4 and state['tool_calls']==2
    original=json.loads(calls[2]['raw_response'])['choices'][0]['message']['content']
    revised=json.loads(calls[3]['raw_response'])['choices'][0]['message']['content']
    with pytest.raises(ValidationError):InvestigationDecision.model_validate_json(original)
    InvestigationDecision.model_validate_json(revised)
    event=next(t for t in state['trace'] if t['event']=='format_corrected')
    assert event['original_raw_preserved']==original and event['raw_correction']==revised
    assert event['locked_controls_unchanged'] and not event['correction_audit']['semantic_preservation_proven']
    assert {d['field'] for d in event['correction_audit']['field_diff']}=={'type','notes'}
    assert all(c['model_call']['attempts']==1 for c in budget['records'])
    assert Decimal(budget['reserved_cny'])==sum(Decimal(c['reserved_cny']) for c in calls)<=1


def test_original_report_grade_and_task_completeness_are_separate():
    report=load('case/diagnosis.json');review=load('independent-review.json')
    scored=assess_report(report['raw_output'],report['catalogue'],RunbookRetriever.from_directory(),review)
    assert scored['overall_passed'] and len(scored['fact_checks'])==4
    assert scored['citation_semantic_score']=={'supported':4,'total':4,'empty_is_not_accuracy':False}
    assert report['checks']['review_complete'] is False  # Original saved result not overwritten.
    contract=load('task-contract-review.json')
    assert contract['report_assess_overall_passed'] and not contract['diagnosis_task_passed']
    assert not contract['handoff_passed'] and not contract['scoring_code_changed']
    required=next(c for c in contract['checks'] if c['id']=='dependency_history_gap_explicit')
    assert not required['passed'] and required['original_requirement'] in report['request_prompt']
    # A valid review cannot silently bind to a changed report.
    changed=json.loads(report['raw_output']);changed['summary']='Changed after review'
    rejected=assess_report(json.dumps(changed),report['catalogue'],RunbookRetriever.from_directory(),review)
    assert not rejected['review_complete'] and not rejected['overall_passed']


def test_frozen_code_and_cost_records_are_intact():
    frozen=load('run-freeze.json')
    assert all(hashlib.sha256(Path(p).read_bytes()).hexdigest()==h for p,h in frozen['files'].items())
    calls=load('case/paid-calls.json');cost=load('cost-summary.json')
    assert cost['actual_calls']==5 and not cost['actual_invoice_available']
    assert cost['usage']['prompt_tokens']==sum(c['usage']['prompt_tokens'] for c in calls)
    assert cost['usage']['completion_tokens']==sum(c['usage']['completion_tokens'] for c in calls)
    assert Decimal(cost['estimated_cny_peak_no_cache'])==sum(Decimal(c['estimated_cny_peak_no_cache']) for c in calls)
