"""Generate offline Worker draft reports plus clearly labeled gate fixtures."""

import argparse
import json
from copy import deepcopy
from pathlib import Path

from app.investigation.report import assess_report
from app.investigation.worker_demo import run_demo
from app.rag.retrieval import RunbookRetriever


def controlled_gate_examples(artifact: dict) -> dict:
    """Counterfactual review inputs are TESTS, not ratings of the model draft."""
    body = json.loads(artifact["raw_output"])
    method = next(c for c in body["conclusions"] if c["kind"] == "method")
    body["conclusions"] = [c for c in body["conclusions"] if c["kind"] != "method"] + [
        {**deepcopy(method), "conclusion_id": "M" + str(index)} for index in range(4)]
    raw = json.dumps(body, ensure_ascii=False)
    retriever = RunbookRetriever.from_directory()
    checks = assess_report(raw, artifact["catalogue"], retriever)
    review = {"binding_sha256": checks["review_binding_sha256"], "reviewer": "controlled-demo-fixture-not-human",
        "summary": {"supported": True, "rationale": "Synthetic gate fixture only."},
        "conclusions": {c["conclusion_id"]: {"supported": True, "rationale": "Synthetic gate fixture only."} for c in checks["conclusion_checks"]},
        "citations": {c["citation_id"]: {"supported": True, "rationale": "Synthetic gate fixture only."} for c in checks["citation_checks"]}}
    accepted = assess_report(raw, artifact["catalogue"], retriever, review)
    rejected_review = deepcopy(review)
    rejected_review["citations"]["M3:0"] = {"supported": False, "rationale": "Deliberately false review input to test the all-citations gate."}
    rejected = assess_report(raw, artifact["catalogue"], retriever, rejected_review)
    assert accepted["overall_passed"] and not rejected["overall_passed"]
    return {"mode": "controlled_counterfactual_review_test_not_human_assessment", "draft": body,
            "all_supported_review": review, "one_bad_citation_review": rejected_review,
            "all_supported_checks": accepted, "one_bad_citation_checks": rejected,
            "warning": "These judgments were constructed to exercise the gate, not to claim measured semantic accuracy."}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--records", type=Path, default=Path("tests/fixtures/a7_observation_records.json"))
    parser.add_argument("--output", type=Path, default=Path("reports/a7-diagnosis-draft/demo"))
    args = parser.parse_args()
    if args.output.exists():
        parser.error("Output exists; preserve history and choose a new directory")
    outcomes = run_demo(json.loads(args.records.read_text(encoding="utf-8")), with_report=True)
    controls = controlled_gate_examples(outcomes["found"]["task_api"]["result"]["diagnosis_report"])
    args.output.mkdir(parents=True, exist_ok=False)
    for name, data in {**outcomes, "gate-counterexamples": controls}.items():
        (args.output / (name + ".json")).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({name: {"task_status": r["task_api"]["status"], "mock_requests": len(r["model_requests"]),
        "draft_integrity": r["task_api"]["result"]["diagnosis_report"]["checks"]["integrity_passed"],
        "review_status": r["task_api"]["result"]["diagnosis_report"]["checks"]["review_status"],
        "overall_passed": r["task_api"]["result"]["diagnosis_report"]["checks"]["overall_passed"]} for name, r in outcomes.items()}, ensure_ascii=False))


if __name__ == "__main__":
    main()
