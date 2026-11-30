"""Mechanical review of a completed round; never supplies semantic pass scores."""
import argparse
import json
from pathlib import Path

from pydantic import ValidationError

from app.investigation.graph import InvestigationDecision


parser = argparse.ArgumentParser()
parser.add_argument("--round", required=True, type=int)
args = parser.parse_args()
root = Path(__file__).resolve().parent / f"round-{args.round:02}"
outcome = json.loads((root / "case/outcome.json").read_text(encoding="utf-8"))
calls = json.loads((root / "case/model-calls.json").read_text(encoding="utf-8"))
state = (outcome["task"]["result"] or {}).get("graph_state", {})
review = {"task_status": outcome["task"]["status"], "task_error": outcome["task"]["error_code"],
    "tool_calls": state.get("tool_calls"), "stop_reason": state.get("stop_reason"), "calls": [],
    "diagnosis_generated": outcome["diagnosis_generated"], "remote_calls": 0,
    "api_cost_usd": 0, "overall_passed": False, "manual_semantics": "pending"}
for i, call in enumerate(calls, 1):
    prompt = call["request"]["messages"][0]["content"]
    (root / f"request-{i:02}.txt").write_text(prompt, encoding="utf-8")
    entry = {"index": i, "kind": "planning" if "Decision schema: " in prompt else "report",
             "latency_ms": call["latency_ms"], "transport_error": call["error_type"]}
    if call["raw_response"]:
        response = json.loads(call["raw_response"])
        message = response.get("choices", [{}])[0].get("message", {})
        raw = message.get("content")
        entry.update(usage=response.get("usage"), finish=response.get("choices", [{}])[0].get("finish_reason"),
                     has_reasoning=bool(message.get("reasoning_content")))
        if isinstance(raw, str):
            (root / f"answer-{i:02}.txt").write_text(raw, encoding="utf-8")
            if entry["kind"] == "planning":
                try:
                    entry["decision"] = InvestigationDecision.model_validate_json(raw).model_dump()
                    entry["structure_valid"] = True
                except ValidationError as error:
                    entry["structure_valid"] = False
                    entry["issues"] = [{"loc": list(e["loc"]), "type": e["type"]} for e in error.errors()]
    review["calls"].append(entry)
diagnosis = json.loads((root / "case/diagnosis.json").read_text(encoding="utf-8"))
review["report_checks"] = diagnosis.get("checks")
review["not_verified"] = (["diagnosis_structure", "diagnosis_facts", "diagnosis_citations", "diagnosis_semantics"]
                          if not outcome["diagnosis_generated"] else ["manual_semantics"])
if outcome["diagnosis_generated"] and not (review["report_checks"] or {}).get("structure_passed"):
    review["not_verified"] = ["formal_fact_checks", "formal_citation_checks", "diagnosis_semantics"]
(root / "mechanical-review.json").write_text(json.dumps(review, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
print(json.dumps(review, ensure_ascii=False))
