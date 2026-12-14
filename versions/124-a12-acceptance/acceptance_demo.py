"""Offline release audit. Never sends a prompt or signs an approval."""
import json
from pathlib import Path

from app.investigation.review_demo import run_demo
from app.recovery_demo import demonstrate


def replay():
    root = Path(__file__).resolve().parent / "reports/a11-v3-launch"
    cases = json.loads((root / "CASES-reference-only.json").read_bytes())["cases"]
    expected = {x["case"]: x for x in cases}
    rows = json.loads((root / "post-batch/metrics.json").read_bytes())["rows"]
    assert len(rows) == 2 * len(expected) == 16
    assert {r["task"] for r in rows} == {f"{k}-{a}" for k in expected for a in ("dynamic", "fixed")}
    for row in rows:
        target = expected[row["outcome"]["case"]]
        print(json.dumps(dict(task=row["task"], expected=target["case_success"],
            target_tool=target["target_tool"], target_state=target["target_availability"],
            evidence=row["tool_states"], coverage=row["target_exposure"], axes=row["axes"],
            failure=row["outcome"].get("failure"), issues=row["structure_issues"],
            citation_gaps=[v["rationale"] for v in row["raw_citation_reviews"].values() if not v["supported"]],
            tokens=[row["input_tokens"], row["output_tokens"]], seconds=row["elapsed_seconds"],
            estimate_cny=row["estimated_peak_no_cache_cny"]), ensure_ascii=False))
    for arm in ("dynamic", "fixed"):
        group = [r for r in rows if r["arm"] == arm]
        citations = [x for r in group for x in r["raw_citation_reviews"].values()]
        print(arm, "tasks", len(group), "generated", sum(r["report_generated"] for r in group),
              "qualified", sum(r["axes"].get("fully_qualified") is True for r in group),
              "no_report", sum(not r["report_generated"] for r in group),
              "target_exposed", sum(r["target_exposure"]["target_state_triggered"] for r in group),
              "appendix_supported", sum(x["supported"] for x in citations), "/", len(citations))


def lifecycle():
    data = run_demo(on_reviewed=demonstrate)
    task = data["task_api"]
    sim = data["extension"]
    effect, = sim["effects"]
    recovery = sim["recovery"]
    record = recovery["last_response"]["record"]
    incident = task["incident_id"]
    assert task["id"] == data["history_api"]["task_id"] == data["notifications_api"]["task_id"]
    assert data["notifications_api"]["items"] and task["steps"]
    requests = [sim["first_request"], sim["second_request"]]
    assert all(r["task_id"] == task["id"] and r["incident_id"] == incident for r in requests)
    assert {r["request_id"] for r in sim["receipts"]} == {r["id"] for r in requests}
    assert {r["effect_id"] for r in sim["receipts"]} == {effect["id"]} == {record["effect_id"]}
    assert incident == effect["incident_id"] == record["incident_id"] == recovery["incident"]["id"]
    assert recovery["incident"]["status"] == "resolved" and recovery["record_count"] == 1
    print(json.dumps(dict(mode="independent_A8_controlled_mock", incident=incident, task=task["id"],
                          steps=len(task["steps"]), receipts=len(sim["receipts"]), effect=effect["id"],
                          proof=recovery["proof_sample_ids"], status=recovery["incident"]["status"])))


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("Assertions required")
    replay()
    lifecycle()
