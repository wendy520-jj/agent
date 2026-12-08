"""Read-only audit of the one authorized real report; no new model requests."""
import asyncio
from decimal import Decimal
import hashlib
import importlib

import httpx
import pytest

m = importlib.import_module("reports.a11-v4-two-stage.run")
OUT = m.ROOT / "live"


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    async def blocked(*args, **kwargs):
        raise AssertionError("No new HTTP in saved-live-result tests")
    monkeypatch.setattr(httpx.AsyncClient, "send", blocked)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", blocked)


def test_frozen_implementation_and_old_raw_records_unchanged():
    assert m.verify_freeze() == "a18b5031f2ff56de43bbc0137c852f1f9c08b375e400e3ad540a428954d2cdd1"
    assert m.prior.verify()["old_raw_files_verified"] == 133


def test_one_real_report_request_matches_exact_frozen_prompt_and_has_full_usage():
    calls = m.load(OUT / "A/paid-calls.json")
    assert len(calls) == 1
    call = calls[0]
    assert call["stage"] == "A" and call["phase"] == "report"
    assert call["actual_model"] == "deepseek-flash" and call["response_status"] == 200
    assert call["request"]["messages"] == [{"role": "user", "content": (m.ROOT / "stage-a-prompt.txt").read_text(encoding="utf-8")}]
    assert call["request"]["thinking"] == {"type": "disabled"}
    assert call["request"]["max_tokens"] == 2048
    assert call["usage"]["prompt_tokens"] == 5162 and call["usage"]["completion_tokens"] == 1486
    assert Decimal(call["estimated_peak_no_cache_cny"]) == Decimal(".022212")
    report = m.load(OUT / "A/report.json")
    assert report["finish_reason"] == "stop" and report["checks"]["integrity_passed"]
    assert report["request_prompt"] == call["request"]["messages"][0]["content"]
    assert m.load(OUT / "A/budget.json")["records"][0]["prompt"] == report["request_prompt"]


def test_independent_manual_votes_reproduce_failure_without_rewriting_report():
    report = m.load(OUT / "A/report.json")
    review = m.load(OUT / "stage-a-review-input.json")
    score = m.v4.assess_v4(report["raw_output"], report["catalogue"], m.AliasRunbookRetriever.from_directory(), review)
    assert score == m.load(OUT / "stage-a-reviewed-result.json")
    assert score["checks"]["structure_passed"] and score["checks"]["integrity_passed"]
    assert len(score["checks"]["fact_checks"]) == 8 and all(x["passed"] for x in score["checks"]["fact_checks"])
    assert score["axes"]["complete_report_contract"] == "failed"
    assert score["axes"]["citation_applicability"] == "failed"
    assert not score["axes"]["fully_qualified"]
    assert score["axes"]["reasonable_handoff"] == "passed"
    assert report["axes"]["complete_report_contract"] == "pending_review"  # original retained


def test_citation_failures_remain_separate_from_conditional_candidate_boundary():
    review = m.load(OUT / "stage-a-review-input.json")
    assert review["candidate_boundary"]["supported"]
    assert not review["citations"]["cand-db-pressure:0"]["supported"]
    assert not review["citations"]["cand-downstream-timeout:0"]["supported"]
    items = m.load(OUT / "stage-a-item-review.json")
    assert len(items["per_item"]) == 8 and len(items["warnings"]) == 2
    assert items["citation_semantics"]["supported"] == 2
    assert "scope-qualified" in items["citation_semantics"]["note"]
    assert items["single_observation_not_success_rate"]


def test_gate_rejects_report_and_b_was_never_run():
    with pytest.raises(PermissionError):
        m.review_gate(m.load(OUT / "A/report.json"), m.load(OUT / "stage-a-review-input.json"))
    ledger = m.load(OUT / "global-budget.json")
    assert ledger["calls"] == 1 and ledger["stop_reason"] == "stage_a_citation_semantics_failed"
    assert ledger["reserved_cny"] == "0.086926" and ledger["max_calls"] == 7
    assert not (OUT / "B").exists()
    assert m.load(OUT / "finished.json")["stage_B_status"] == "not_run_gate_failed"
    # Even with no network Mock injected, the stopped allowance blocks before
    # constructing any transport; don't actually re-enter the graph.
    with pytest.raises(PermissionError, match="Same one-shot allowance"):
        asyncio.run(m.execute("B", m.ROOT / "approval.json", config_loader=lambda: object()))


def test_all_original_a_artifacts_retain_raw_byte_hashes():
    review = m.load(OUT / "stage-a-item-review.json")
    for name, expected in review["raw_files"].items():
        assert hashlib.sha256((m.REPO / name).read_bytes()).hexdigest() == expected
