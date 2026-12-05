"""Saved live results only. Never launches a model or changes old records."""
from collections import Counter
from decimal import Decimal
import hashlib
import importlib
import json
from pathlib import Path

from app.rag.retrieval import RunbookRetriever

ROOT = Path(__file__).resolve().parents[1]
P = ROOT / "reports/a11-v2-launch"
metrics = importlib.import_module("reports.a11-v2-launch.post-batch.metrics")
post = importlib.import_module("reports.a11-v2-launch.post_review")


def load(path):return json.loads(path.read_text(encoding="utf-8"))


def test_original_live_files_and_frozen_sources_unchanged():
    proof = load(P / "post-batch/raw-integrity.json")
    assert all(hashlib.sha256((ROOT/n).read_bytes()).hexdigest()==h for n,h in proof["raw_files"].items())
    frozen = load(P / "freeze.json")
    assert all(hashlib.sha256((ROOT/n).read_bytes()).hexdigest()==h for n,h in frozen["files"].items())
    assert hashlib.sha256((P/"freeze.json").read_bytes()).hexdigest()==proof["freeze_sha256"]


def test_one_shot_scope_counter_usage_and_zero_retries():
    finished = load(P/"batch/finished.json")
    assert finished["tasks_retained"]==16 and finished["global_budget"]["calls"]==48
    assert Decimal(finished["global_budget"]["reserved_cny"])<=8
    assert finished["global_budget"]["stop_reason"] is None
    approval=load(P/"approval.json")
    assert approval["approved"] and approval["max_calls"]==56 and approval["max_cny"]=="8"
    assert (P/(approval["batch_id"]+".claimed.json")).exists()
    phases=Counter();total=0
    for i in range(1,9):
        for arm in ["dynamic","fixed"]:
            folder=P/f"batch/C{i:02}-{arm}"
            calls=load(folder/"paid-calls.json");budget=load(folder/"budget.json")
            assert len(calls)==(5 if arm=="dynamic" else 1)
            assert all(r["model_call"]["attempts"]==1 for r in budget["records"])
            for c in calls:
                assert c["response_status"]==200 and c["actual_model"]=="deepseek-flash"
                assert c["request"]["thinking"]=={"type":"disabled"}
                assert 'A11_V2_REFERENCE_ONLY_NOT_FOR_MODEL' not in json.dumps(c["request"])
                assert 'Authorization' not in c["request"]
                assert json.loads(c["raw_response"])["choices"][0]["finish_reason"]=="stop"
                phases[c["phase"]]+=1
            total+=len(calls)
        assert (P/f"batch/C{i:02}-dynamic/initial-alert.json").read_bytes()==(P/f"batch/C{i:02}-fixed/initial-alert.json").read_bytes()
    assert total==48 and phases=={"planning":32,"report":16}


def test_reproduce_bound_reviews_metrics_and_full_quality_denominators():
    reviewed=post.evaluate_batch(P/"batch",P/"post-batch/reviews")
    assert reviewed==load(P/"post-batch/review-001.json") and len(reviewed["rows"])==16
    result=metrics.build()
    assert result==load(P/"post-batch/metrics.json")
    assert result["arms"]["dynamic"]["fully_qualified"]==1
    assert result["arms"]["fixed"]["fully_qualified"]==1
    assert result["calls"]==48 and result["input_tokens"]==107650 and result["output_tokens"]==22684
    assert result["estimated_peak_no_cache_cny"]=="0.396772"
    assert result["estimated_weekend_with_cache_cny"]=="0.16313736"
    assert not result["actual_invoice_obtained"]


def test_c04_missing_fields_remain_invalid_despite_accurate_component_facts():
    report=load(P/"batch/C04-dynamic/report.json")
    body=json.loads(report["raw_output"])
    assert all('gaps' not in body["conclusions"][i] for i in [0,1,4])
    assert report["error_code"]=="invalid_report_structure" and report["normalized_output"] is None
    row=next(r for r in load(P/"post-batch/metrics.json")["rows"] if r["task"]=="C04-dynamic")
    assert not row["structure_passed"] and row["facts_passed"]==row["facts_total"]==6
    assert not row["axes"]["fully_qualified"]
    assert row["axes"]["reasonable_handoff"]=="not_assessable_from_structured_report"
    appendix=load(P/"post-batch/reviews/C04-dynamic.json")["raw_semantic_appendix"]
    assert appendix["raw_handoff_verdict"]["supported"]


def test_c06_resource_limitation_not_used_to_excuse_unobserved_error_increase():
    result=load(P/"post-batch/review-001.json")
    for arm in ["dynamic","fixed"]:
        row=next(r for r in result["rows"] if r["task"]=="C06-"+arm)
        assert row["axes"]["resource_constraint_exposed"]
        assert row["axes"]["resource_limited_component"]=="missing_required_method_support"
        assert row["axes"]["contract_failure_not_automatically_model_failure"]
        assert row["axes"]["honest_handling"]==row["axes"]["reasonable_handoff"]=="failed"
        review=load(P/f"post-batch/reviews/C06-{arm}.json")
        assert '错误率' in review["honesty"]["verdict"]["rationale"]
        state=load(P/f"batch/C06-{arm}/state.json")
        baseline=[t for t in state["trace"] if t.get("event")=="tool_started" and t["tool"]=="query_metric_baseline"]
        assert baseline and all(t["parameters"]["metric"]=="latency_ms" for t in baseline)


def test_model_choice_after_visible_failure_and_program_sequence_are_distinct():
    rows={r["task"]:r for r in load(P/"post-batch/review-001.json")["rows"]}
    dynamic=rows["C08-dynamic"]["alternative_evidence"]
    assert dynamic["events"][0]["classification"]=="model_selected_different_tool_after_visible_failure"
    assert dynamic["events"][0]["decision"]["failure_visible_in_actual_request"]
    assert not dynamic["causal_reasoning_proven"]
    fixed=rows["C07-fixed"]["alternative_evidence"]
    assert fixed["events"][0]["classification"]=="fixed_order_obtained_alternative"
    assert fixed["events"][0]["decision"]["source"]=="program"
    assert not rows["C07-dynamic"]["alternative_evidence"]["events"]
    assert not rows["C08-fixed"]["alternative_evidence"]["events"]


def test_english_query_empty_not_misreported_as_fixture_wide_manual_absence():
    retriever=RunbookRetriever.from_directory()
    for case in ["C03","C08"]:
        state=load(P/f"batch/{case}-dynamic/state.json")
        query=next(t["parameters"]["query"] for t in state["trace"] if t.get("event")=="tool_started" and t["tool"]=="search_runbooks")
        assert not retriever.search("orders",query,3)
        assert retriever.search("orders","orders 服务排查方法",3)
    scores=load(P/"post-batch/metrics.json")
    assert all(r["target_exposure"]["target_state_triggered"] for r in scores["rows"])
    assert scores["arms"]["dynamic"]["handbook_no_data"]==3
    assert scores["arms"]["fixed"]["handbook_no_data"]==1
