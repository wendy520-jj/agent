"""Read-only batch attribution and additive numeric sensitivity analysis.

No model/client/config credentials are loaded. Frozen artifacts and the app
validator are never modified. Numeric equivalence is an offline proposal only.
"""
from copy import deepcopy
from decimal import Decimal
import hashlib
import json
import math
from pathlib import Path

from app.investigation.report import assess_report
from app.rag.retrieval import RunbookRetriever


ROOT = Path(__file__).resolve().parents[2]
OLD = ROOT / "reports/a11-multicase"
OUT = Path(__file__).resolve().parent


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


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


def coverage(case, state):
    dep = next((e for e in state["evidence"] if e["tool"] == "query_dependency_metrics"), None)
    obs = [e for e in state["evidence"] if e["tool"] != "search_runbooks"]
    seen = {(e["availability"], e["error_code"]) for e in obs}
    # The target for N01/N03 is dependency detail, not merely any available row.
    # These are post-batch evaluator predicates, never model instructions.
    full = bool(dep and dep["availability"] == "available"
        and {r["metric"] for r in dep["items"]} == {"dependency_latency_ms", "dependency_timeout_count"}
        and len({r["observed_at"] for r in dep["items"]}) >= 2)
    partial = bool(dep and dep["availability"] == "available" and len(dep["items"]) == 1
        and dep["items"][0]["metric"] == "dependency_latency_ms")
    triggered = {"N01": full, "N02": ("no_data", None) in seen,
                 "N03": partial, "N04": ("unavailable", "tool_failed") in seen}[case]
    return {"target_triggered": triggered, "target_coverage": "verified" if triggered else "unverified",
            "dependency_state_seen": dep["availability"] if dep else "unqueried",
            "dependency_target_triggered": bool(dep and (
                full if case == "N01" else partial if case == "N03" else
                dep["availability"] == "no_data" if case == "N02" else dep["error_code"] == "tool_failed")),
            "visible_observation_states": [{"tool": e["tool"], "availability": e["availability"],
                                            "error_code": e["error_code"], "items": e["items"]} for e in obs],
            "quality_result_retained_regardless_of_coverage": True}


def build():
    retriever = RunbookRetriever.from_directory()
    verdicts = {v["run"]: v for v in load(OLD / "post-batch/task-verdicts.json")}
    hashes = {str(p.relative_to(ROOT)).replace("\\", "/"): hashlib.sha256(p.read_bytes()).hexdigest()
              for p in OLD.rglob("*") if p.is_file() and "__pycache__" not in p.parts}
    assert all(hashlib.sha256((ROOT / name).read_bytes()).hexdigest() == sha
               for name, sha in load(OLD / "freeze.json")["files"].items())
    rows = []
    scores = {}
    for name in sorted(verdicts):
        folder = OLD / "batch" / name
        state = load(folder / "state.json")
        diagnosis = load(folder / "diagnosis.json")
        calls = load(folder / "paid-calls.json")
        review = load(OLD / f"post-batch/{name}-review.json")
        original, proposed, audit = reassess_numeric(diagnosis["raw_output"], diagnosis["catalogue"], retriever, review)
        assert original == load(OLD / f"post-batch/{name}-scored.json")
        # Check the actual report request delivered exactly the saved catalogue,
        # not merely that the state had information the model might not see.
        report_request = calls[-1]["request"]["messages"][0]["content"]
        sent_catalogue = json.loads(report_request.split("\nDiagnosis evidence: ", 1)[1])
        assert sent_catalogue == diagnosis["catalogue"]
        planning = []
        for call in calls:
            if call["phase"] != "planning":
                continue
            prompt = call["request"]["messages"][0]["content"]
            view = json.loads(prompt.split("\nPlanning input: ", 1)[1])
            planning.append({"remaining_tools": view["remaining_tool_calls"],
                "observed_states": [{"tool": e["tool"], "availability": e["availability"],
                    "error_code": e["error_code"]} for e in view["tool_evidence"]],
                "dangling_next_history_choices_rule": "next_history_choices" in view.get("final_decision_rule", "")
                    and "next_history_choices" not in view,
                "prompt_characters": len(prompt)})
        task_proposed = bool(proposed["overall_passed"] and verdicts[name]["handoff_passed"])
        rows.append({"run": name, "case": name[:3], "arm": name.split("-", 1)[1],
            "tool_path": [e["tool"] for e in state["evidence"]],
            **coverage(name[:3], state), "planning_input_audit": planning,
            "actual_report_catalogue_equals_saved": True,
            "report_seen_facts": sent_catalogue["facts"], "report_seen_outcomes": sent_catalogue["tool_outcomes"],
            "retrieved_sources": [s["source_id"] for s in sent_catalogue["runbooks"]],
            "original_failed_facts": [f for f in original["fact_checks"] if not f["passed"]],
            "original_failed_structure_claims": [c for c in original["conclusion_checks"] if not c["integrity_passed"]],
            "original_failed_literal_quotes": [c for c in original["citation_checks"] if not c["valid"]],
            "original_failed_semantic_claims": {k: v for k, v in review["conclusions"].items() if not v["supported"]},
            "original_failed_semantic_citations": {k: v for k, v in review["citations"].items() if not v["supported"]},
            "original_task": verdicts[name], "proposed_task_passed": task_proposed,
            "numeric_audit": audit})
        scores[name] = {"original": original, "numeric_equivalence_proposal": proposed}
    aggregates = {}
    for arm in ("dynamic", "fixed"):
        group = [r for r in rows if r["arm"] == arm]
        aggregates[arm] = {"runs": len(group), "target_state_coverage": sum(r["target_triggered"] for r in group),
            "dependency_target_state_coverage": sum(r["dependency_target_triggered"] for r in group),
            "original_task_passed": sum(r["original_task"]["task_passed"] for r in group),
            "proposed_task_passed": sum(r["proposed_task_passed"] for r in group),
            "original_fact_passed": sum(a["original_passed"] for r in group for a in r["numeric_audit"]),
            "proposed_fact_passed": sum(a["numeric_equivalence_passed"] for r in group for a in r["numeric_audit"]),
            "fact_total": sum(len(r["numeric_audit"]) for r in group),
            "original_integrity_passed": sum(scores[r["run"]]["original"]["integrity_passed"] for r in group),
            "proposed_integrity_passed": sum(scores[r["run"]]["numeric_equivalence_proposal"]["integrity_passed"] for r in group),
            "original_report_passed": sum(scores[r["run"]]["original"]["overall_passed"] for r in group),
            "proposed_report_passed": sum(scores[r["run"]]["numeric_equivalence_proposal"]["overall_passed"] for r in group)}
    return {"policy": "positive non-count binary64 adjacent-step equivalence; zero/count exact; offline proposal only",
            "new_model_calls": 0, "history_unchanged_sha256": hashes,
            "cases": rows, "aggregates": aggregates}, scores


if __name__ == "__main__":
    result, scores = build()
    for name, content in {"analysis.json": result, "numeric-rescore.json": scores}.items():
        path = OUT / name
        if path.exists():
            raise FileExistsError("Append-only offline review; do not overwrite an existing result")
        path.write_text(json.dumps(content, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"aggregates": result["aggregates"], "new_model_calls": 0}, ensure_ascii=False, indent=2))
