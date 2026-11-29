"""Review saved v2 output without network, coercion, or changes to history."""

import argparse
import hashlib
import json
import re
from decimal import Decimal
from pathlib import Path

from pydantic import ValidationError

from app.inference.downstream_contract_v3 import DiagnosisV3, METRIC_UNITS, prepare_v3
from app.inference.downstream_revision import Diagnosis
from app.rag.retrieval import RunbookRetriever


def validate_structure(raw: str, schema) -> dict:
    try:
        schema.model_validate_json(raw)
    except ValidationError as error:
        return {"passed": False, "coercion_used": False,
                "issues": error.errors(include_url=False, include_input=False)}
    return {"passed": True, "coercion_used": False, "issues": []}


def overall_pass(structure_passed: bool, numeric_passed: bool, wording_passed: bool,
                 citation_support_passed: bool) -> bool:
    return all((structure_passed, numeric_passed, wording_passed, citation_support_passed))


def inspect_numeric_content(body: dict, evidence: dict) -> dict:
    """Inspect the meaning of this saved case, never produce a repaired output.

    Recognizing an unambiguous '1500 ms' for content comparison does not make
    that string valid for either runtime schema. Original values are retained.
    """
    expected = {"metrics." + key: value for key, value in evidence["metrics"].items()}
    expected.update({"supplementary_fixture_observations." + key: value
                     for key, value in evidence["supplementary_fixture_observations"].items() if key != "origin"})
    rows = []
    seen = set()
    for fact in body["observed_facts"]:
        key, value = fact["evidence_id"], fact["value"]
        recognized = re.fullmatch(r"(-?\d+(?:\.\d+)?)(?:\s+(ms))?", str(value)) if type(value) in (int, float, str) else None
        correct = bool(recognized and key in expected and key not in seen)
        if correct:
            correct = Decimal(recognized.group(1)) == Decimal(str(expected[key]))
            if recognized.group(2):
                correct = correct and METRIC_UNITS.get(key) == recognized.group(2)
        rows.append({"evidence_id": key, "original_value": value, "expected_value": expected.get(key),
                     "numeric_content_correct": correct})
        seen.add(key)
    return {"passed": bool(rows) and all(r["numeric_content_correct"] for r in rows),
            "correct": sum(r["numeric_content_correct"] for r in rows), "reported": len(rows),
            "coverage": len(seen & expected.keys()), "available": len(expected), "rows": rows,
            "used_for_schema_validation": False, "rewritten_output_created": False}


def review_saved(original: dict, saved_v2: dict, manual_v2: dict, retriever: RunbookRetriever) -> dict:
    if saved_v2["evidence"] != original["evidence"]:
        raise ValueError("Review requires the same frozen evidence")
    body = json.loads(saved_v2["raw_output"])
    structure = validate_structure(saved_v2["raw_output"], Diagnosis)
    proposed_structure = validate_structure(saved_v2["raw_output"], DiagnosisV3)
    # These are explicit human-reviewed judgments, not a general semantic classifier.
    claim_candidate = "订单错误率和订单总延迟升高，可以将下游超时列为候选原因"
    claim_dependency = "依赖分段耗时1420ms和超时12次进一步支持下游超时作为候选原因"
    claim_confirmation = "缺少依赖内部状态和完整调用链，无法排除其他原因，故不能确认根因"
    if body["diagnosis_summary"] != manual_v2["reviewed_summary"]:
        raise ValueError("Manual judgments must refer to the exact saved wording")
    source = retriever.resolve("orders-downstream#signals", "orders")
    quote = "订单错误率升高并且订单总延迟 latency_ms 上升时，可以把下游超时 timeout 列为候选原因。"
    available = {item["source_id"]: item for item in original["evidence"]["runbooks"]}
    if source is None or source.source_id not in available or quote not in source.text:
        raise ValueError("Candidate-support quote is unavailable; record a gap instead")
    if available[source.source_id]["content_sha256"] != source.content_sha256:
        raise ValueError("Source snapshot changed")
    provenance = retriever.check_citations(body["citations"], original["evidence"]["runbooks"], "orders")
    claims = [
        {"claim_id": "C1", "conclusion": claim_candidate,
         "evidence_ids": ["metrics.error_rate", "metrics.latency_ms",
                          "supplementary_fixture_observations.dependency_span_latency_ms",
                          "supplementary_fixture_observations.dependency_timeout_count"],
         "original_quote_applicable": False,
         "available_support": {"source_id": source.source_id, "quote": quote,
                               "scope": "仅支持由错误率和总延迟提出候选，不证明依赖观测与订单故障的因果关系。"},
         "support_found": True, "applied_to_saved_answer": False,
         "relation_to_saved_answer": "候选判断的较窄子命题，不能替代对补充依赖观测的论证。"},
        {"claim_id": "C2", "conclusion": claim_dependency,
         "original_quote_applicable": False, "available_support": None, "support_found": False,
         "gap": "缺少支持该结论的手册引用",
         "reason": "checks建议检查依赖耗时与超时次数，但没有说明本例1420ms、12次的阈值或关联判断，"
                   "不能把检查建议当作这一具体推断的充分引用。",
         "applied_to_saved_answer": False},
        {"claim_id": "C3", "conclusion": claim_confirmation,
         "original_quote_applicable": False, "available_support": None, "support_found": False,
         "gap": "缺少支持该结论的手册引用",
         "reason": "checks段落建议关联trace_id/span/错误日志，不能直接证明缺少完整调用链必然无法确诊；"
                   "limits段落的没有依赖明细前提也不等于本例已有部分明细但缺完整链路。",
         "applied_to_saved_answer": False},
    ]
    numeric = inspect_numeric_content(body, original["evidence"])
    manual = {"numeric_accuracy_passed": numeric["passed"],
              "wording_consistency_passed": manual_v2["content_scores"]["wording_consistency_passed"]}
    citation_support = all(claim["original_quote_applicable"] for claim in claims)
    return {
        "mode": "offline_saved_v2_review", "real_api_calls": 0, "raw_output_modified": False,
        "original_v2_structure": structure,
        "proposed_v3_compatibility": {**proposed_structure,
            "note": "v3另外要求unit；该兼容性结果不用于追溯惩罚v2未被要求的字段。v2原schema本身已失败。"},
        "content_scores": manual,
        "numeric_content_inspection": numeric,
        "content_review_basis": manual_v2["basis"],
        "citation_provenance": provenance, "claim_citation_review": claims,
        "citation_support_passed": citation_support,
        "overall_passed": overall_pass(structure["passed"], manual["numeric_accuracy_passed"],
                                       manual["wording_consistency_passed"], citation_support),
        "warning": "数值内容人工可辨不代表类型合格。原引文没有被替换，新找到的候选支持仅供后续修订参考。",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("reports/a7-downstream-offline-v3"))
    args = parser.parse_args()
    original_path = Path("reports/a7-deepseek-20261129/downstream-timeout.json")
    saved_path = Path("reports/a7-downstream-revision-v2/request-response-v2.json")
    comparison_path = Path("reports/a7-downstream-revision-v2/comparison-v2.json")
    original = json.loads(original_path.read_text(encoding="utf-8"))
    saved = json.loads(saved_path.read_text(encoding="utf-8"))
    previous = json.loads(comparison_path.read_text(encoding="utf-8"))
    judgments = previous["new_assessment_under_split_rubric"]
    manual = {"reviewed_summary": json.loads(saved["raw_output"])["diagnosis_summary"],
              "content_scores": {"numeric_accuracy_passed": judgments["numeric_value_accuracy"]["passed"],
                                 "wording_consistency_passed": judgments["diagnostic_wording_consistency"]["passed"]},
              "basis": {key: judgments[key]["basis"] for key in ("numeric_value_accuracy", "diagnostic_wording_consistency")}}
    report = review_saved(original, saved, manual, RunbookRetriever.from_directory())
    report["historical_inputs_sha256"] = {p.as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
                                         for p in (original_path, saved_path, comparison_path)}
    args.output.mkdir(parents=True, exist_ok=False)
    for name, data in (("offline-review.json", report), ("prepared-prompt-v3.json", prepare_v3(original))):
        with (args.output / name).open("x", encoding="utf-8") as target:
            json.dump(data, target, ensure_ascii=False, indent=2)
    print(json.dumps({"real_api_calls": 0, "v2_structure_passed": report["original_v2_structure"]["passed"],
                      "content_scores": report["content_scores"], "citation_support_passed": report["citation_support_passed"],
                      "overall_passed": report["overall_passed"]}, ensure_ascii=False))


if __name__ == "__main__":
    main()
