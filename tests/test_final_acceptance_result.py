"""Regression on preserved live failure; no generation or score relaxation."""
from decimal import Decimal
import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.investigation.graph import InvestigationDecision
from app.investigation.format_correction import correction_prompt, CorrectionStopped


ROOT = Path('reports/final-five-call-acceptance/case')


def test_saved_finish_stays_invalid_and_new_policy_requires_original_evidence():
    calls = json.loads((ROOT/'paid-calls.json').read_text(encoding='utf-8'))
    raw = json.loads(calls[2]['raw_response'])['choices'][0]['message']['content']
    answer = json.loads(raw)
    assert set(answer) == {'action', 'notes'}
    assert len(answer['notes'][2]) == 281 > 200
    assert '每项最多200字' in calls[2]['request']['messages'][0]['content']
    with pytest.raises(ValidationError) as error:
        InvestigationDecision.model_validate_json(raw)
    assert all(issue['type'] == 'value_error' for issue in error.value.errors())
    with pytest.raises(CorrectionStopped, match='Trusted evidence required'):
        correction_prompt(raw)
    from app.investigation.report import evidence_catalogue
    state = json.loads((ROOT/'graph-state.json').read_text(encoding='utf-8'))
    assert 'Server evidence:' in correction_prompt(raw,evidence={'catalogue':evidence_catalogue(state)})
    outcome = json.loads((ROOT/'outcome.json').read_text(encoding='utf-8'))
    assert outcome['stop_reason'] == 'invalid_model_output'
    assert not outcome['graph_completed'] and not outcome['diagnosis_generated']
    assert outcome['paid_requests'] == 3 and all(c['phase'] == 'planning' for c in calls)


def test_failure_stays_charged_and_no_report_or_correction_is_hidden():
    calls = json.loads((ROOT/'paid-calls.json').read_text(encoding='utf-8'))
    budget = json.loads((ROOT/'budget.json').read_text(encoding='utf-8'))
    assert len(calls) == len(budget['records']) == 3
    assert budget['records'][2]['status'] == 'failed'
    assert Decimal(budget['reserved_cny']) == sum(Decimal(r['reserved_cny']) for r in calls)
    assert all(c['response_status'] == 200 for c in calls)
    assert all(c['model_call']['attempts'] == 1 for c in budget['records'])
    assert not (ROOT/'diagnosis.json').exists()
    for c in calls:
        u = c['usage']
        assert Decimal(c['estimated_cny_peak_no_cache']) == (Decimal(u['prompt_tokens'])*2+Decimal(u['completion_tokens'])*8)/1000000
