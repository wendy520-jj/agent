"""Read-only audit of the single real native-contract failure. No repair/calls."""
import asyncio
import hashlib
import importlib
import json

import httpx
import pytest
from pydantic import ValidationError

m = importlib.import_module("reports.a11-report-basis-experiment.run")
P = m.ROOT / "live"
C = importlib.import_module("reports.a11-report-basis-design.prototype").Conclusion


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    async def blocked(*args, **kwargs):
        raise AssertionError("No new HTTP in saved-native-report audit")
    monkeypatch.setattr(httpx.AsyncClient, "send", blocked)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", blocked)


def test_frozen_implementation_and_old_grades_unchanged():
    assert m.verify_freeze() == "46e6c59c0904821013ce280480ab5756720ae1836cc9f509516a13005abd177d"
    assert m.parent.load(m.parent.ROOT / "live/finished.json")["stage_A_passed"] is False


def test_exactly_one_real_request_complete_response_and_measured_usage():
    calls = m.load(P / "report/paid-calls.json")
    assert len(calls) == 1
    call = calls[0]
    assert call["actual_model"] == "deepseek-flash" and call["response_status"] == 200
    assert call["request"]["messages"] == [{"role": "user", "content": (m.ROOT / "prompt.txt").read_text(encoding="utf-8")}]
    assert call["request"]["thinking"] == {"type": "disabled"}
    assert call["request"]["max_tokens"] == 2048
    assert call["usage"]["prompt_tokens"] == 4591 and call["usage"]["completion_tokens"] == 1381
    assert call["estimated_cny_peak_no_cache"] == "0.02023"
    raw = json.loads(call["raw_response"])
    report = m.load(P / "report/report.json")
    assert raw["choices"][0]["finish_reason"] == "stop"
    assert raw["choices"][0]["message"]["content"] == report["raw_output"]
    assert report["request_prompt"] == call["request"]["messages"][0]["content"]


def test_original9_items_rejected_by_native_schema_without_deletion_or_conversion():
    report = m.load(P / "report/report.json")
    assert len(json.loads(report["raw_output"])["conclusions"]) == 9
    assert report["error_code"] == "invalid_report_structure"
    assert report["structure_issues"] == [{"type": "too_long", "loc": ["conclusions"],
        "msg": "List should have at most 8 items after validation, not 9"}]
    with pytest.raises(ValidationError):
        m.report.assess(report["raw_output"], report["catalogue"], m.AliasRunbookRetriever.from_directory())
    assert not report.get("checks") and not report["axes"]["fully_qualified"]


def test_individual_validation_exposes_inline_candidate_citations_hidden_by_length_error():
    report = m.load(P / "report/report.json")
    bad = []
    for item in json.loads(report["raw_output"])["conclusions"]:
        try:
            C.model_validate(item)
        except ValidationError as error:
            bad.append(item["conclusion_id"])
            assert item["kind"] == "candidate" and item["citations"]
            assert "not inline handbook citations" in error.errors(include_input=False)[0]["msg"]
    assert bad == ["cand-db-pressure", "cand-dep-timeout"]


def test_raw_appendix_never_becomes_native_semantic_pass():
    appendix = m.load(P / "raw-item-review.json")
    assert len(appendix["per_item"]) == 9
    assert len(appendix["raw_numeric_fact_checks"]) == 8 and all(x["passed"] for x in appendix["raw_numeric_fact_checks"])
    assert len(appendix["raw_citation_existence_checks"]) == 6 and all(x["source_exists_and_span_matches"] for x in appendix["raw_citation_existence_checks"])
    assert set(appendix["formal_semantic_axes"].values()) == {"not_assessable_structure_failed"}
    assert appendix["raw_handoff"]["reason_support"] == "failed"
    report = m.load(P / "report/report.json")
    metrics = {c["metric"] for c in report["catalogue"]["comparison_options"]}
    assert "error_rate" not in metrics and "latency_ms" not in metrics
    assert "dependency_latency_ms" in metrics
    for name, expected in appendix["original_raw_file_hashes"].items():
        assert hashlib.sha256((m.REPO / name).read_bytes()).hexdigest() == expected


def test_allowance_consumed_once_no_dynamic_or_second_report(tmp_path):
    budget = m.load(P / "global-budget.json")
    assert budget["calls"] == 1 and budget["max_cny"] == "0.15"
    assert budget["reserved_cny"] == "0.081536" and budget["stop_reason"] == "invalid_report_structure"
    assert not m.load(P / "finished.json")["diagnosis_passed"]
    assert m.load(P / "finished.json")["no_dynamic_stage"]
    with pytest.raises(FileExistsError):
        asyncio.run(m.execute(m.ROOT / "approval.json", output=tmp_path / "retry", config_loader=lambda: object()))
    assert m.load(P / "global-budget.json")["calls"] == 1
