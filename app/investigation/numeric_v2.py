"""Frozen adjacent-binary64 equivalence for v2 fact repetition only.
Legacy strict scoring is retained; no threshold, permission or quote tolerance.
"""
from copy import deepcopy
from decimal import Decimal
import math
from app.investigation.report import assess_report

POLICY_ID = "positive-adjacent-binary64-v1-zero-count-exact"

def numeric_equivalent(actual, expected, unit):
    """Exact first; otherwise one binary64 representable step, positive non-count.

    No arbitrary decimal-place rounding or business-scale relative tolerance.
    Zero and counts stay exact. Not used for threshold/permission decisions.
    """
    if type(actual) not in (int, float) or type(expected) not in (int, float):
        return False
    try:
        left, right = float(actual), float(expected)
    except (OverflowError, ValueError):
        return False
    if not all(math.isfinite(v) and v >= 0 for v in (left, right)):
        return False
    if Decimal(str(actual)) == Decimal(str(expected)):
        return True
    if unit == "count" or left == 0 or right == 0:
        return False
    # nextafter expresses a single adjacent float even at exponent boundaries;
    # max(ulp(a),ulp(b)) would admit two smaller steps at such a boundary.
    return math.nextafter(left, right) == right


def reassess_numeric(raw, catalogue, retriever, review):
    original = assess_report(raw, catalogue, retriever, review)
    score = deepcopy(original)
    audit = []
    if not score["structure_passed"]:
        return original, score, audit
    expected = {f["evidence_id"]: f for f in catalogue["facts"]}
    seen = set()
    for fact, check in zip(score["parsed"]["facts"], score["fact_checks"]):
        source = expected.get(fact["evidence_id"])
        gates = bool(source and fact["evidence_id"] not in seen and fact["unit"] == source["unit"])
        passed = gates and numeric_equivalent(fact["value"], source["value"], fact["unit"])
        audit.append({"evidence_id": fact["evidence_id"], "original_passed": check["passed"],
                      "numeric_equivalence_passed": passed, "actual": fact["value"],
                      "expected": source["value"] if source else None,
                      "unit": fact["unit"], "id_unit_uniqueness_passed": gates})
        check["passed"] = passed
        seen.add(fact["evidence_id"])
    valid = {f["evidence_id"] for f in score["fact_checks"] if f["passed"]}
    for conclusion, check in zip(score["parsed"]["conclusions"], score["conclusion_checks"]):
        # Only the derivative invalid_fact_reference can change. All other
        # structural, semantic, source and literal-quote checks stay original.
        issues = [x for x in check["issues"] if x != "invalid_fact_reference"]
        refs = conclusion["evidence_ids"]
        if len(refs) != len(set(refs)) or set(refs) - valid:
            issues.insert(0, "invalid_fact_reference")
        check.update(issues=issues, integrity_passed=not issues)
    initial_ids = {key for key in expected if key.startswith("alert:")}
    score["coverage"]["reported"] = len(valid)
    score["coverage"]["initial_complete"] = initial_ids <= valid
    score["integrity_passed"] = bool(all(f["passed"] for f in score["fact_checks"])
        and initial_ids <= valid and score["unique_conclusion_ids"] and score["source_snapshot_valid"]
        and all(c["integrity_passed"] for c in score["conclusion_checks"])
        and all(c["valid"] for c in score["citation_checks"]))
    score["overall_passed"] = bool(score["integrity_passed"] and score["method_support_complete"]
        and score["review_complete"] and score["conclusion_semantic_passed"] and score["citation_semantic_passed"])
    score["review_status"] = ("passed" if score["overall_passed"] else "needs_evidence"
        if not score["method_support_complete"] else "not_passed" if score["review_complete"] else "needs_review")
    return original, score, audit
