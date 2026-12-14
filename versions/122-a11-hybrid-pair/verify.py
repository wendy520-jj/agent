"""Run from the checkout root. Read-only verification of archived calls."""
import json
from decimal import Decimal
from pathlib import Path


def read(path):
    return json.loads(path.read_bytes())


base = Path("evaluations")
live = base / "hybrid_v1/live"
ledger = read(live / "global-budget.json")
assert ledger["batch"] == (live.parent / "freeze.txt").read_text().strip()
for arm in ("dynamic", "fixed", "hybrid"):
    root = live if arm == "hybrid" else base / "readiness_v1/live"
    records = []
    for case in ("R1", "R2"):
        p = root / f"{case}-{arm}"
        result = read(p / "result.json")
        prior = read(base / f"readiness_v1/live/{case}-dynamic/result.json")
        assert result["initial_alert"] == prior["initial_alert"]
        calls = read(p / "paid-calls.json")
        records.extend(calls)
        attempts = result["compact_draft"]["attempts"]
        assert [a["raw_output"] for a in attempts] == [
            json.loads(c["raw_response"])["choices"][0]["message"]["content"]
            for c in calls if c["phase"] == "report"]
        assert all(c["actual_model"] == "deepseek-flash" and c["response_status"] == 200 for c in calls)
        assert attempts[-1]["assessment"]["checks"]["structure_passed"]
        if arm == "hybrid":
            assert result["handoff_summary"]["not_model_diagnosis"] and not result["approval_granted"]
            state = result["graph_state"]
            done = [e for e in state["trace"] if e["event"] == "tool_completed"]
            assert [e["request"]["tool"] for e in done] == ["query_dependency_metrics", "search_runbooks"]
            assert all(e["source"] == "program:orders_minimum_v1" for e in done)
            assert state["tool_calls"] == 2 and state["decision"]["action"] == "finish"
            assert state["evidence"][0]["availability"] == ("available" if case == "R1" else "unavailable")
            assert len(attempts) == 1 and len(calls) == 2
    inputs = sum(c["usage"]["prompt_tokens"] for c in records)
    outputs = sum(c["usage"]["completion_tokens"] for c in records)
    estimate = Decimal(inputs * 2 + outputs * 8) / 1000000
    assert estimate == sum(Decimal(c["estimated_cny_peak_no_cache"]) for c in records)
    print(arm, len(records), inputs, outputs, estimate)
assert len(records) == ledger["calls"] <= 8
assert sum(Decimal(c["reserved_cny"]) for c in records) == Decimal(ledger["reserved_cny"]) <= 1
