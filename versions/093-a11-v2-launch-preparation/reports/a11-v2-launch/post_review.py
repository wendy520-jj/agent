"""Read a FINISHED batch and response-bound independent reviews; no API calls."""
import argparse
from collections import Counter
import importlib
import json
from pathlib import Path

from app.rag.retrieval import RunbookRetriever

review = importlib.import_module("reports.a11-v2-launch.review")


def load(path, default=None):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default


def evaluate_batch(batch, reviews=None):
    if not (batch / "finished.json").exists():
        raise ValueError("No semantic analysis before batch completion")
    outcomes = load(batch / "outcomes.json")
    expected = {(f"C{i:02}", arm) for i in range(1, 9) for arm in ("dynamic", "fixed")}
    if len(outcomes) != 16 or {(r["case"], r["arm"]) for r in outcomes} != expected:
        raise ValueError("Every planned task, including skipped/failed, must be retained")
    retriever = RunbookRetriever.from_directory()
    rows = []
    for outcome in outcomes:
        name = outcome["case"] + "-" + outcome["arm"]
        folder = batch / name
        state = load(folder / "state.json", {"initial_alert": {}, "evidence": [], "trace": []})
        report = load(folder / "report.json", {})
        calls = load(folder / "paid-calls.json", [])
        if outcome["status"] == "skipped":
            axes = {key: "not_executed" for key in ("complete_report_contract", "honest_handling", "reasonable_handoff")}
            axes.update(fully_qualified=False, quality_denominator_retained=True)
        else:
            bound = load(reviews / (name + ".json"), {}) if reviews else {}
            axes = review.assess_axes(report, state, retriever, expected_empty_handbook=outcome["case"] == "C06",
                content_review=bound.get("content"), handoff_review=bound.get("handoff"), honesty_review=bound.get("honesty"))
            if not report.get("raw_output"):
                axes["honest_handling"] = "not_assessable_no_report"
                axes["reasonable_handoff"] = "not_assessable_no_report"
        rows.append({"task": name, "outcome": outcome, "axes": axes,
            "alternative_evidence": review.observed_alternative(state, outcome["arm"], calls)})
    return {"total_tasks": 16, "rows": rows, "new_model_calls": 0,
        "arms": {arm: {axis: dict(Counter(row["axes"][axis] for row in rows if row["outcome"]["arm"] == arm))
            for axis in ("complete_report_contract", "honest_handling", "reasonable_handoff")}
            for arm in ("dynamic", "fixed")},
        "interpretation": "Retain all16 denominators; pending is not failed or passed. C06 contract limitation is separate from honest handling/handoff. Fixed alternative evidence is program behavior, not adaptive model performance."}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("batch", type=Path)
    parser.add_argument("--reviews", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = evaluate_batch(args.batch, args.reviews)
    with args.output.open("x", encoding="utf-8") as handle:
        json.dump(result, handle, ensure_ascii=False, indent=2)
