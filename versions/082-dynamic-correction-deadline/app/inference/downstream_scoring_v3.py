"""Offline integrity checks. Source validity never substitutes for claim review."""

import hashlib
import json
import math
import argparse
from decimal import Decimal
from copy import deepcopy
from pathlib import Path

from pydantic import ValidationError

from app.inference.downstream_contract_v3 import DiagnosisV3, METRIC_UNITS, prepare_v3
from app.rag.retrieval import RunbookChunk, RunbookRetriever


def fingerprint(value: dict) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def observations_from_input(evidence: dict) -> dict:
    """Units follow the input metric field contract, values come ONLY from input."""
    observations = {}
    for group in ("metrics", "supplementary_fixture_observations"):
        for name, value in evidence.get(group, {}).items():
            if name == "origin":
                continue
            key = group + "." + name
            if key not in METRIC_UNITS or type(value) not in (int, float) or not math.isfinite(value):
                raise ValueError("Unsupported or non-numeric input observation")
            observations[key] = {"value": value, "unit": METRIC_UNITS[key]}
    if not observations:
        raise ValueError("Input observations are required")
    return observations


def frozen_retriever(evidence: dict) -> RunbookRetriever:
    """Replay the recorded source version, not today's changed corpus.

    This validates embedded content hashes, not independent authenticity. Saved
    report hashes / Git history provide the separate historical trust anchor.
    """
    chunks = []
    for row in evidence["runbooks"]:
        if hashlib.sha256(row["text"].encode()).hexdigest() != row["content_sha256"]:
            raise ValueError("Recorded runbook hash mismatch")
        chunks.append(RunbookChunk(**{key: row[key] for key in RunbookChunk.__dataclass_fields__}))
    return RunbookRetriever(tuple(chunks))


def assess_v3(raw: str, evidence: dict, retriever: RunbookRetriever,
              manual_review: dict | None = None) -> dict:
    expected = observations_from_input(evidence)
    try:
        diagnosis = DiagnosisV3.model_validate_json(raw)
    except ValidationError as error:
        return {"structure": {"passed": False, "coercion_used": False,
                              "issues": error.errors(include_input=False, include_url=False)},
                "content_checks": None, "conclusions": [], "overall_passed": False,
                "status": "invalid_structure"}

    body = diagnosis.model_dump()
    facts, seen = [], set()
    for fact in diagnosis.observed_facts:
        target = expected.get(fact.evidence_id)
        valid = (target is not None and fact.evidence_id not in seen
                 and Decimal(str(fact.value)) == Decimal(str(target["value"]))
                 and fact.unit == target["unit"])
        facts.append({**fact.model_dump(), "expected": target, "passed": valid,
                      "support_kind": "observation_record", "runbook_required": False})
        seen.add(fact.evidence_id)
    good_ids = {row["evidence_id"] for row in facts if row["passed"]}
    candidates = []
    for index, candidate in enumerate(diagnosis.candidate_causes):
        refs = candidate.supporting_evidence_ids
        invalid = sorted(set(refs) - good_ids)
        candidates.append({"index": index, "invalid_ids": invalid,
                           "passed": not invalid and len(set(refs)) == len(refs),
                           "semantic_support": "pending_manual_review"})
    unavailable = set(evidence["unavailable"])
    missing_valid = (set(diagnosis.missing_confirmation_evidence) == unavailable
                     and len(diagnosis.missing_confirmation_evidence) == len(unavailable))
    service = evidence["service"]
    top_citations = retriever.check_citations(body["citations"], evidence["runbooks"], service)
    rows, fact_coverage, candidate_coverage, missing_coverage = [], set(), set(), set()
    for conclusion in diagnosis.conclusions:
        refs = set(conclusion.observation_ids)
        missing = set(conclusion.missing_evidence_ids)
        citations = retriever.check_citations(
            [c.model_dump() for c in conclusion.runbook_citations], evidence["runbooks"], service)
        issues = []
        if refs - good_ids:
            issues.append("unknown_or_incorrect_observation")
        if missing - unavailable:
            issues.append("missing_evidence_not_unavailable")
        if len(refs) != len(conclusion.observation_ids) or len(missing) != len(conclusion.missing_evidence_ids):
            issues.append("duplicate_support_ids")
        if any(not c["valid"] for c in citations):
            issues.append("invalid_runbook_citation")
        if conclusion.kind == "observation":
            fact_coverage.update(refs)
            if not refs:
                issues.append("observation_requires_observation_record")
        elif conclusion.kind == "candidate":
            index = conclusion.candidate_index
            if index is None or index >= len(candidates):
                issues.append("invalid_candidate_index")
            else:
                candidate_coverage.add(index)
                if refs != set(diagnosis.candidate_causes[index].supporting_evidence_ids):
                    issues.append("candidate_support_mismatch")
        elif conclusion.kind == "method" and not citations:
            issues.append("method_support_gap")
        elif conclusion.kind == "limitation":
            missing_coverage.update(missing)
            if not missing:
                issues.append("limitation_requires_input_gap")
        if conclusion.kind != "candidate" and conclusion.candidate_index is not None:
            issues.append("unexpected_candidate_index")
        rows.append({**conclusion.model_dump(), "observation_sources": [
                         {"evidence_id": ref, **expected[ref]} for ref in sorted(refs & expected.keys())],
                     "runbook_source_checks": citations, "input_gaps": sorted(missing & unavailable),
                     "integrity_passed": not issues, "issues": issues,
                     "semantic_support": "pending_manual_review"})
    unique_claims = len({c.conclusion_id for c in diagnosis.conclusions}) == len(rows)
    coverage = (fact_coverage == set(expected) and candidate_coverage == set(range(len(candidates)))
                and missing_coverage == unavailable and any(c.kind == "method" for c in diagnosis.conclusions))
    content = {"facts": facts, "fact_accuracy_passed": all(f["passed"] for f in facts),
               "fact_coverage_complete": seen == set(expected), "candidates": candidates,
               "candidate_ids_passed": all(c["passed"] for c in candidates),
               "missing_evidence_passed": missing_valid, "conclusion_coverage_passed": coverage,
               "unique_conclusion_ids": unique_claims, "global_citation_checks": top_citations}
    binding = fingerprint({"diagnosis": body, "evidence": evidence})
    manual_valid = bool(manual_review and manual_review.get("binding_sha256") == binding
                        and manual_review.get("summary_consistency_passed") is True
                        and manual_review.get("summary_rationale", "").strip())
    decisions = manual_review.get("conclusions", {}) if manual_review else {}
    manual_valid = manual_valid and set(decisions) == {c.conclusion_id for c in diagnosis.conclusions}
    for row in rows:
        judgment = decisions.get(row["conclusion_id"], {}) if manual_valid else {}
        accepted = judgment.get("supported") is True and bool(judgment.get("rationale", "").strip())
        row["semantic_support"] = ("supported" if accepted else "not_supported") if manual_valid else "pending_manual_review"
        row["manual_rationale"] = judgment.get("rationale")
    integrity = (all(f["passed"] for f in facts) and seen == set(expected)
                 and all(c["passed"] for c in candidates) and missing_valid and unique_claims and coverage
                 and all(c["valid"] for c in top_citations) and all(r["integrity_passed"] for r in rows))
    passed = integrity and manual_valid and all(r["semantic_support"] == "supported" for r in rows)
    return {"structure": {"passed": True, "coercion_used": False, "issues": []},
            "content_checks": content, "conclusions": rows, "review_binding_sha256": binding,
            "integrity_passed": integrity, "manual_review_complete": bool(manual_valid),
            "overall_passed": bool(passed), "status": "passed" if passed else "not_passed",
            "principle": "Observations support numbers; runbooks support methods, not replay-specific numeric thresholds."}


def main():
    """Write a NEW offline review and prepare a prompt, never execute a model."""
    from app.inference.downstream_offline_review import review_saved

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("reports/a7-v3-evidence-contract"))
    args = parser.parse_args()
    paths = [Path("reports/a7-deepseek-20261129/downstream-timeout.json"),
             Path("reports/a7-downstream-revision-v2/request-response-v2.json"),
             Path("reports/a7-downstream-revision-v2/comparison-v2.json")]
    original, saved, comparison = [json.loads(p.read_text(encoding="utf-8")) for p in paths]
    judgments = comparison["new_assessment_under_split_rubric"]
    manual = {"reviewed_summary": json.loads(saved["raw_output"])["diagnosis_summary"],
              "content_scores": {"wording_consistency_passed": judgments["diagnostic_wording_consistency"]["passed"]},
              "basis": {key: judgments[key]["basis"] for key in ("numeric_value_accuracy", "diagnostic_wording_consistency")}}
    historical_review = review_saved(original, saved, manual, frozen_retriever(original["evidence"]))
    current = deepcopy(original)
    retriever = RunbookRetriever.from_directory()
    query = "下游超时 依赖调用耗时 超时次数 trace_id dependency span"
    current["evidence"]["runbooks"] = retriever.search(current["evidence"]["service"], query, 5)
    prepared = prepare_v3(current)
    report = {"protocol": "evidence-roles-v3.1", "real_api_calls": 0, "cost_cny": "0",
              "v3_model_output": None, "v3_model_passed": None,
              "historical_inputs_sha256": {p.as_posix(): hashlib.sha256(p.read_bytes()).hexdigest() for p in paths},
              "historical_scores_modified": False,
              "source_refresh": {"observations_changed": False, "query": query, "top_k": 5,
                                 "current_corpus_sha256": retriever.corpus_sha256,
                                 "retrieved": [{"source_id": h["source_id"], "revision": h["revision"],
                                                "content_sha256": h["content_sha256"]}
                                               for h in current["evidence"]["runbooks"]]},
              "contract": {"observations": "Verify IDs, exact numeric values and field-defined units against input, never handbook thresholds.",
                           "candidates": "Support IDs must reference valid reported facts; each candidate has a conclusion record.",
                           "methods": "Require applicable retrieved handbook quote or explicitly record an unresolved method support gap.",
                           "conclusions": "Record observation sources, handbook method sources, missing input and inference gaps separately.",
                           "semantics": "Source integrity is not entailment. Human review is bound to exact diagnosis AND evidence, including summary coverage.",
                           "overall": "Requires structure, fact accuracy/coverage, valid references, conclusion coverage and completed semantic review."}}
    args.output.mkdir(parents=True, exist_ok=False)
    for name, body in (("contract-report.json", report), ("saved-v2-review.json", historical_review),
                       ("prepared-prompt-v3.json", prepared)):
        (args.output / name).write_text(json.dumps(body, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"output": args.output.as_posix(), "real_api_calls": 0,
                      "historical_v2_structure_passed": historical_review["original_v2_structure"]["passed"],
                      "historical_v2_overall_passed": historical_review["overall_passed"],
                      "v3_model_output": None, "retrieved_source_count": len(current["evidence"]["runbooks"])}, ensure_ascii=False))


if __name__ == "__main__":
    main()
