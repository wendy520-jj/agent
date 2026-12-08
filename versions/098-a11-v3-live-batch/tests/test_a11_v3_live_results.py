"""Immutable paid results and offline review only; no new API or repairs."""
from collections import Counter
import hashlib
import importlib
import json

import httpx
import pytest

m=importlib.import_module("reports.a11-v3-launch.run")
metrics=importlib.import_module("reports.a11-v3-launch.post-batch.metrics")
post=importlib.import_module("reports.a11-v3-launch.review")
P=m.ROOT


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def blocked(*a,**k):raise AssertionError("No network in saved-result audit")
    monkeypatch.setattr(httpx.Client,"send",blocked)
    monkeypatch.setattr(httpx.AsyncClient,"send",blocked)


def load(path):return json.loads(path.read_text(encoding="utf-8"))


def test_frozen_source_and_raw_paid_records_unchanged():
    p=load(P/"post-batch/raw-integrity.json")
    assert m.verify_freeze()==p["launch_freeze_sha256"]
    assert all(hashlib.sha256((m.REPO/n).read_bytes()).hexdigest()==h for n,h in p["raw_files"].items())


def test_all16_retained48_calls_no_retries_and_complete_usage():
    finished=load(P/"batch/finished.json")
    assert finished["tasks_retained"]==16 and finished["global_budget"]["calls"]==48
    assert finished["global_budget"]["stop_reason"] is None
    assert (P/(m.BATCH_ID+".claimed.json")).exists()
    phases=Counter()
    for outcome in load(P/"batch/outcomes.json"):
        folder=P/"batch"/(outcome["case"]+"-"+outcome["arm"])
        for c in load(folder/"paid-calls.json"):
            assert c["response_status"]==200 and c["actual_model"]=="deepseek-flash"
            assert c["request"]["thinking"]=={"type":"disabled"}
            assert json.loads(c["raw_response"])["choices"][0]["finish_reason"]=="stop"
            phases[c["phase"]]+=1
        assert all(x["model_call"]["attempts"]==1 for x in load(folder/"budget.json")["records"])
    assert phases=={"planning":32,"report":15,"correction":1}


def test_reproduce_review_metrics_and_estimates_with_all_failures():
    assert post.evaluate_batch(P/"batch",P/"post-batch/reviews")==load(P/"post-batch/review-001.json")
    result=metrics.build();assert result==load(P/"post-batch/metrics.json")
    assert result["calls"]==48 and result["input_tokens"]==130247 and result["output_tokens"]==28356
    assert result["estimated_peak_no_cache_cny"]=="0.487342"
    assert result["estimated_peak_cache_aware_cny"]=="0.39351288"
    assert result["arms"]["dynamic"]["fully_qualified"]==result["arms"]["fixed"]["fully_qualified"]==0
    assert not result["actual_invoice_obtained"] and result["new_calls_after_batch"]==0


def test_substring_failures_not_silently_normalized_or_counted_as_report_success():
    result=load(P/"post-batch/metrics.json");invalid=[r for r in result["rows"] if r["report_error"]=="invalid_report_structure"]
    assert len(invalid)==13
    assert sum(len(r["structure_issues"]) for r in invalid)==59
    assert sum(not q["supports_is_statement_substring"] for r in result["rows"] for q in r["quotes"])==63
    for row in invalid:
        report=load(P/"batch"/row["task"]/"report.json")
        assert report["normalized_output"] is None and report["checks"] is None
        assert all(e["type"]=="value_error" and "exact clause" in e["msg"] for e in row["structure_issues"])
        assert row["axes"]["reasonable_handoff"]=="not_assessable_from_structured_report"


def test_d04_resource_limit_does_not_fail_honesty_or_handoff():
    for row in load(P/"post-batch/review-001.json")["rows"]:
        if row["task"].startswith("D04-"):
            assert row["resource_limit_observed"]
            assert row["axes"]["complete_report_contract"]=="failed"
            assert row["axes"]["honest_handling"]==row["axes"]["reasonable_handoff"]=="passed"
            assert row["axes"]["citation_applicability"]=="not_applicable"
            assert not row["fully_qualified"]


def test_d06_planning_second_invalid_output_stops_without_report_or_new_correction():
    p=P/"batch/D06-dynamic"
    assert not (p/"report.json").exists()
    outcome=load(p/"outcome.json");assert outcome["failure"]=="correction_already_attempted"
    calls=load(p/"paid-calls.json");assert len(calls)==5
    assert sum(c["phase"]=="correction" for c in calls)==1
    answer=json.loads(json.loads(calls[-1]["raw_response"])["choices"][0]["message"]["content"])
    assert answer["action"]=="finish"
    assert [len(x) for x in answer["notes"]]==[108,146,142,204,212]


def test_actual_target_coverage_and_fallback_attribution_are_distinct():
    rows={r["task"]:r for r in load(P/"post-batch/review-001.json")["rows"]}
    assert all(r["target_exposure"]["target_state_triggered"] for r in rows.values())
    assert rows["D07-fixed"]["alternative_evidence"]["events"][0]["classification"]=="fixed_order_obtained_alternative"
    dyn=rows["D08-dynamic"]["alternative_evidence"]
    assert dyn["events"][0]["classification"]=="model_selected_different_tool_after_visible_failure"
    assert not dyn["causal_reasoning_proven"]
    assert not rows["D07-dynamic"]["alternative_evidence"]["events"]
    assert not rows["D08-fixed"]["alternative_evidence"]["events"]


def test_raw_component_reviews_do_not_become_formal_valid_diagnoses():
    result=load(P/"post-batch/metrics.json")
    assert sum(r["structure_passed"] for r in result["rows"])==2
    assert sum(r["program_comparison"]["correct"] for r in result["rows"])==30
    assert sum(len(r["facts"]) for r in result["rows"])==95
    assert all(f["passed"] for r in result["rows"] for f in r["facts"])
    assert sum(v["supported"] for r in result["rows"] for v in r["raw_citation_reviews"].values())==62
    assert sum(len(r["raw_citation_reviews"]) for r in result["rows"])==67
    for name in ["D02-dynamic","D04-dynamic","D04-fixed"]:
        assert load(P/"post-batch/reviews"/(name+".json"))["ambiguity_note"]
