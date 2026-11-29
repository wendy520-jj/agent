import json
from copy import deepcopy
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.inference.downstream_contract_v3 import DiagnosisV3, FactV3, format_example, prepare_v3
from app.inference.downstream_offline_review import inspect_numeric_content, overall_pass, review_saved
from app.inference.downstream_scoring_v3 import frozen_retriever


ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("value", ["1500 ms", "1500", True])
def test_value_must_be_json_number(value):
    with pytest.raises(ValidationError):
        FactV3.model_validate({"evidence_id": "metrics.latency_ms", "value": value, "unit": "ms"})


def test_legal_numeric_value_with_separate_unit_passes():
    fact = FactV3.model_validate_json('{"evidence_id":"metrics.latency_ms","value":1500,"unit":"ms"}')
    assert fact.value == 1500
    assert fact.unit == "ms"
    with pytest.raises(ValidationError):
        FactV3.model_validate({"evidence_id": "metrics.latency_ms", "value": 1500, "unit": "count"})


def test_prompt_example_is_validated_by_actual_v3_schema():
    original = json.loads((ROOT / "reports/a7-deepseek-20261129/downstream-timeout.json").read_text(encoding="utf-8"))
    prepared = prepare_v3(original)
    example = prepared["format_example"]
    assert DiagnosisV3.model_validate(example)
    assert json.loads(prepared["prompt"].split("。证据：", 1)[1]) == original["evidence"]
    assert example["observed_facts"][1] == {"evidence_id": "metrics.latency_ms", "value": 1500, "unit": "ms"}
    assert "value必须是JSON number" in prepared["prompt"]
    assert "缺少支持该结论的手册引用" in prepared["prompt"]


def test_absent_citation_is_explicit_and_does_not_make_overall_pass():
    example = format_example()
    assert DiagnosisV3.model_validate(example).citation_gaps
    assert not overall_pass(True, True, True, False)
    example["citation_gaps"] = []
    with pytest.raises(ValidationError):
        DiagnosisV3.model_validate(example)


def test_structure_failure_cannot_be_overridden_by_content_passes():
    assert not overall_pass(False, True, True, True)
    assert overall_pass(True, True, True, True)


def test_offline_numeric_content_check_catches_wrong_number_without_repair():
    original = json.loads((ROOT / "reports/a7-deepseek-20261129/downstream-timeout.json").read_text(encoding="utf-8"))
    saved = json.loads((ROOT / "reports/a7-downstream-revision-v2/request-response-v2.json").read_text(encoding="utf-8"))
    body = json.loads(saved["raw_output"])
    before = json.dumps(body, ensure_ascii=False)
    inspected = inspect_numeric_content(body, original["evidence"])
    assert inspected["passed"]
    assert inspected["correct"] == 5
    assert not inspected["used_for_schema_validation"]
    assert json.dumps(body, ensure_ascii=False) == before
    body["observed_facts"][1]["value"] = "1499 ms"
    assert not inspect_numeric_content(body, original["evidence"])["passed"]
    body["observed_facts"][1]["value"] = "1500 count"
    assert not inspect_numeric_content(body, original["evidence"])["passed"]


def test_saved_v2_is_reviewed_without_repair_or_substituting_quotes():
    original_path = ROOT / "reports/a7-deepseek-20261129/downstream-timeout.json"
    saved_path = ROOT / "reports/a7-downstream-revision-v2/request-response-v2.json"
    original_bytes, saved_bytes = original_path.read_bytes(), saved_path.read_bytes()
    original, saved = json.loads(original_bytes), json.loads(saved_bytes)
    body = json.loads(saved["raw_output"])
    report = review_saved(original, saved, {
        "reviewed_summary": body["diagnosis_summary"],
        "content_scores": {"numeric_accuracy_passed": True, "wording_consistency_passed": True},
        "basis": "人工内容判断明确与结构分开，仅在此回归中固定为真以验证整体不会误通过。",
    }, frozen_retriever(original["evidence"]))
    assert not report["original_v2_structure"]["passed"]
    assert len(report["original_v2_structure"]["issues"]) == 5
    assert report["content_scores"]["numeric_accuracy_passed"]
    assert report["content_scores"]["wording_consistency_passed"]
    assert not report["overall_passed"]
    claims = report["claim_citation_review"]
    assert claims[0]["available_support"]["source_id"] == "orders-downstream#signals"
    assert all(not row["original_quote_applicable"] for row in claims)
    assert claims[1]["observation_sources"] == {"dependency_span_latency_ms": 1420, "dependency_timeout_count": 12}
    assert claims[1]["support_found"]
    assert claims[2]["input_gap_sources"] == ["dependency internals", "full trace"]
    assert all(row["support_found"] for row in claims)
    assert all(not row["applied_to_saved_answer"] for row in claims)
    assert report["real_api_calls"] == 0
    assert original_path.read_bytes() == original_bytes
    assert saved_path.read_bytes() == saved_bytes
    # Newly suggested methods must actually be in the saved retrieval too.
    absent_original, absent_saved = deepcopy(original), deepcopy(saved)
    absent_original["evidence"]["runbooks"] = [r for r in original["evidence"]["runbooks"]
                                              if r["source_id"] != "orders-downstream#checks"]
    absent_saved["evidence"] = absent_original["evidence"]
    with pytest.raises(ValueError, match="method support is unavailable"):
        review_saved(absent_original, absent_saved, {
            "reviewed_summary": body["diagnosis_summary"],
        }, frozen_retriever(absent_original["evidence"]))
