"""Read-only checks for append-only reassessment, with no model execution."""
import hashlib
import importlib
import json
from pathlib import Path


OLD=Path('reports/unified-decision-acceptance')
NEW=Path('reports/unified-handoff-reassessment')


def load(path):return json.loads(path.read_text(encoding='utf-8'))


def test_all_actual_requests_show_dependency_unqueried_not_no_data():
    audit=importlib.import_module('reports.unified-handoff-reassessment.audit')
    calls=load(OLD/'case/paid-calls.json')
    inputs=audit.extract_inputs(calls)
    assert inputs==load(NEW/'input-audit.json') and len(inputs)==5
    for row in inputs:
        assert not row['dependency_tool_results']
        assert all(not metric.startswith('dependency_') for metric in row['provided_fact_metrics'])
        assert all(tool['availability']=='available' for tool in row['actual_evidence_tools'])
    assert 'query_dependency_metrics' in inputs[2]['explicit_unqueried_tools']
    assert inputs[4]['instruction_mentions_history_gap']  # An instruction, not a result.
    data=inputs[4]['complete_model_visible_data']
    assert [x['tool'] for x in data['tool_outcomes']]==['query_metric_baseline','search_runbooks']
    assert 'dependency_history_status' not in data


def test_comparison_limitations_belong_to_service_reference_not_dependency_absence():
    report=load(OLD/'case/diagnosis.json')
    body=report['checks']['parsed'];conclusions={c['conclusion_id']:c for c in body['conclusions']}
    catalogue={f['evidence_id']:f for f in report['catalogue']['facts']}
    assert conclusions['c2']['evidence_ids']==['tool:0:0']
    assert catalogue['tool:0:0']['metric']=='latency_ms'
    assert catalogue['tool:0:0']['reference_kind']=='historical_reference_not_verified_healthy'
    assert '未查询下游依赖的调用延迟与超时计数' in conclusions['c4']['gaps']
    assert '延迟是否真正升高缺乏健康基线对照' in conclusions['c4']['gaps']
    assert '缺少经确认健康的基线' in conclusions['c6']['gaps']
    assert 'orders 服务值班 SRE' in conclusions['c5']['statement']
    assert load(NEW/'known-state-review.json')['dependency_history_availability']=='unknown_not_queried'


def test_corrected_conclusion_does_not_overwrite_history_or_claim_root_confirmed():
    proof=load(NEW/'original-integrity.json')
    assert all(hashlib.sha256(Path(p).read_bytes()).hexdigest()==h for p,h in proof['original_file_sha256'].items())
    old=load(OLD/'acceptance.json');new=load(NEW/'corrected-conclusion.json')
    assert not old['handoff_passed'] and not old['diagnosis_passed']
    assert load(OLD/'assessed-with-review.json')['overall_passed']
    assert new['handoff_passed_on_reassessment'] and new['diagnosis_task_passed_on_reassessment']
    assert not new['root_cause_confirmed'] and not new['known_missing_dependency_history_proven']
    assert new['new_model_calls']==0 and not new['old_report_modified']
    assert not new['model_success_rate_inferred'] and not new['local_A9_status_changed']
