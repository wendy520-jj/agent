import asyncio
import json
from pathlib import Path

import httpx
import pytest

from evaluations.independent_v1 import run as suite

from aiops_evidence.compact_report import evidence_view
from aiops_evidence.worker import planning_status

LIVE = Path(__file__).resolve().parents[1] / "evaluations/independent_v1/live"


def load(path):
    return json.loads(path.read_bytes())


def planning_input(case, index):
    call = load(LIVE / f"{case}-dynamic/paid-calls.json")[index]
    return json.loads(call["request"]["messages"][0]["content"].split("\nPlanning input: ")[1])


@pytest.mark.parametrize("case", ["I01", "I05", "I08", "I12"])
def test_original_early_finish_is_still_a_failure(case):
    payload = planning_input(case, 2)
    assert payload["remaining_tool_calls"] == 1 and payload["finish_allowed"]
    message = planning_status(payload)
    assert "无法生成完整报告" in message and "现在用search_runbooks" in message
    assert load(LIVE / f"{case}-dynamic/result.json")["failure"] == "missing_method_evidence"


def test_empty_failed_exhausted_and_available():
    assert "保留" in planning_status(planning_input("I01", 0))
    payload = planning_input("I03", 2)
    assert "已取得手册片段" in planning_status(payload)
    for status in ("available", "unavailable"):
        payload["tool_evidence"][-1].update(items=[], availability=status)
        assert "已查但未取得" in planning_status(payload)
    payload["remaining_tool_calls"] = 0
    message = planning_status(payload)
    assert "必须finish" in message and "search_runbooks" not in message


def test_archived_comparisons_are_per_observation():
    seen = set()
    for path in LIVE.glob("*/result.json"):
        cat = load(path)["catalogue"]
        view = evidence_view(cat)
        mapping = view["comparison_by_observation"]
        assert {k for k, v in mapping.items() if not v} == set(view["observations_without_prior_comparison"])
        assert view["facts"] == cat["facts"]
        if path.parent.name.endswith("-fixed"):
            assert mapping["alert:0"] == []
        seen.update(x["relation"] for matches in mapping.values() for x in matches)
    assert seen == {"higher", "lower", "equal"}

@pytest.mark.parametrize("case", ["I01", "I05", "I08", "I12"])
def test_original_decisions_replayed_through_graph(case, tmp_path, monkeypatch):
    replies = iter(load(LIVE / f"{case}-dynamic/paid-calls.json"))
    inputs = []

    def replay(request):
        content = json.loads(request.content)["messages"][0]["content"]
        inputs.append(json.loads(content.split("\nPlanning input: ")[1]))
        return httpx.Response(200, json=json.loads(next(replies)["raw_response"]))

    monkeypatch.setattr(suite, "mock", lambda: httpx.MockTransport(replay))
    config = suite.ModelConfig(endpoint=suite.rec.ENDPOINT, model="deepseek-flash",
                               thinking_mode="disabled", retries=0, concurrency=1,
                               attempt_timeout=40, total_timeout=45, json_output=True,
                               max_output_tokens_limit=2048)
    ledger = dict(freeze=suite.fingerprint(), calls=0, reserved_cny="0", stop_reason=None, live=False)
    out = tmp_path / case
    out.mkdir()
    fixture = load(suite.ROOT / f"cases/{case}.json")
    row = asyncio.run(suite.task(out, fixture, "dynamic", config, ledger, False))
    assert row["failure"] == "missing_method_evidence"
    assert row["calls"] == 3 and row["attempts"] == 0
    assert "现在用search_runbooks" in inputs[-1]["remaining_information"]
    assert inputs[-1]["finish_allowed"]
