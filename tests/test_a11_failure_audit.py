"""Saved evidence audit only; network calls explicitly forbidden."""
import asyncio
import importlib
import json
from pathlib import Path

import httpx
import pytest

audit = importlib.import_module("reports.a11-v2-failure-audit.audit")


@pytest.fixture(autouse=True)
def forbid_http(monkeypatch):
    def blocked(*args, **kwargs):
        raise AssertionError("No HTTP allowed in offline audit")
    monkeypatch.setattr(httpx.Client, "send", blocked)
    monkeypatch.setattr(httpx.AsyncClient, "send", blocked)


@pytest.fixture(scope="module")
def result():
    return audit.load(audit.HERE / "audit.json")


def test_reproduce_whole_audit_without_network_or_source_changes(result):
    assert audit.build() == result
    assert audit.original_hashes() == result["original_hashes"]
    assert result["new_model_calls"] == 0


def test_all_sixteen_and_each_claim_are_retained_with_originals(result):
    assert len(result["rows"]) == 16
    for row in result["rows"]:
        old = audit.load(audit.OLD / "batch" / row["task"] / "report.json")
        raw = json.loads(old["raw_output"])
        assert [r["raw"] for r in row["claims"]] == raw["conclusions"]
        assert row["summary_review"]["raw"] == raw["summary"]
        assert row["handoff"]["raw"] == raw["handoff"]
        assert row["actual_request_catalogue_verified"]
        assert row["visible_evidence"] == old["catalogue"]
        for claim in row["claims"]:
            for citation in claim["citations"]:
                assert citation["exact_quote"] in citation["full_visible_source"]["text"]
        for failure in row["failures"]:
            assert failure["raw"] and failure["basis"] and failure["stage"] and failure["source_pointer"]


def test_original_failure_items_not_silently_discarded(result):
    for row in result["rows"]:
        semantic, _, handoff = audit.old_verdicts(audit.load(
            audit.OLD / "post-batch/reviews" / (row["task"] + ".json")))
        failed = {f["item"] for f in row["failures"]}
        assert {k for k,v in semantic["conclusions"].items() if not v["supported"]} <= failed
        assert {k for k,v in semantic["citations"].items() if not v["supported"]} <= failed
        if not handoff["supported"]:
            assert "handoff.reason" in failed


def test_same_conditional_citation_rule_applied_to_both_groups(result):
    rows = {r["task"]:r for r in result["rows"]}
    for name in ["C02-fixed", "C05-dynamic", "C07-dynamic"]:
        c = next(c for c in rows[name]["claims"] if c["raw"]["conclusion_id"] == "c5")
        assert c["raw"]["kind"] == "candidate"
        assert c["recheck_verdict"]["supported"]
        assert not c["citations"][0]["recheck_verdict"]["supported"]
    assert rows["C05-dynamic"]["original_axes"]["fully_qualified"]
    assert not rows["C05-dynamic"]["recheck_axes"]["fully_qualified"]
    assert result["group_results"] == {
        "dynamic":{"original_fully_qualified":1,"recheck_fully_qualified":0},
        "fixed":{"original_fully_qualified":1,"recheck_fully_qualified":1}}
    assert len(result["review_differences"]) == 1


def test_actual_english_queries_reproduce_zero_overlap_not_absent_library(result):
    replays = {r["task"]:r for r in result["retrieval_reproduction"]}
    assert replays["C03-dynamic"]["actual_parameters"]["query"] == "orders error rate latency db connections troubleshooting"
    assert replays["C08-dynamic"]["actual_parameters"]["query"] == "orders latency error rate db connections troubleshooting"
    for name in ["C03-dynamic", "C08-dynamic"]:
        row = replays[name]
        assert row["direct_retriever_count"] == 0
        assert all(not matched for matched in row["matched_terms_by_source"].values())
        assert row["controls"]["orders 服务排查方法"]
        assert row["controls"]["error_rate latency_ms db_connections"]
        assert not row["controls"]["orders"]


def test_resource_empty_is_real_adapter_result_not_hidden_evidence_requirement(result):
    for row in result["retrieval_reproduction"]:
        if row["task"].startswith("C06-"):
            assert row["fixture_handler_replay"] == {"status":"empty","items":0,"error_code":None}
    for row in result["rows"]:
        if row["task"].startswith("C06-"):
            assert any(f["category"]=="resource_limit" for f in row["failures"])
            # Independent bad reason remains a failure, not missing manual alone.
            assert any(f["item"]=="handoff.reason" and "错误率" in f["raw"] for f in row["failures"])
        assert all(row["misjudgment_checks"][key] is False for key in [
            "requires_hidden_unqueried_data", "conditional_candidate_counted_as_confirmed_root",
            "resource_absence_counted_as_model_semantic_error"])


def test_existing_report_path_does_not_repair_saved_missing_fields(result):
    replay = asyncio.run(audit.replay_missing_report())
    assert replay == result["report_missing_fields_replay"]
    assert replay["offline_stub_calls"] == 1 and replay["report_correction_attempts"] == 0
    assert replay["error_code"] == "invalid_report_structure"
    assert replay["gaps_required_in_actual_prompt_schema"]
    assert replay["actual_response_format"] == {"type":"json_object"}
    assert replay["actual_completion_tokens"] == 1140 < replay["actual_max_tokens"] == 2048
    assert replay["raw_equal"] and replay["original_prompt_equal"]
    row = next(r for r in result["rows"] if r["task"] == "C04-dynamic")
    assert [e["loc"] for e in row["structure_errors"]] == [
        ["conclusions",0,"gaps"],["conclusions",1,"gaps"],["conclusions",4,"gaps"]]
    assert row["handoff"]["component_only_if_structure_invalid"]
    assert row["recheck_axes"]["reasonable_handoff"] == "not_assessable_from_structured_report"


def test_overlapping_counts_not_confused_with_missing_handoff_fields(result):
    counts = result["overlapping_categories"]
    assert counts["structure_missing_field"]["tasks"] == 1
    assert counts["structure_missing_field"]["items"] == 3
    assert counts["unsupported_comparison"]["tasks"] == 9
    assert counts["retrieval_matching"]["tasks"] == 2
    assert counts["citation_applicability"]["tasks"] == 10
    assert counts["handoff_missing_field_or_role_or_action"]["tasks"] == 0
    assert counts["handoff_reason_inaccurate"]["tasks"] == 5
    assert all(all(r["handoff"][k] for k in ["role_present","actions_present","gaps_present"]) for r in result["rows"])


def test_saved_audit_report_matches_current_renderer(result):
    assert (audit.HERE / "REPORT.txt").read_text(encoding="utf-8") == audit.render(result)
