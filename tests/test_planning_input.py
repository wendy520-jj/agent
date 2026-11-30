import asyncio
from copy import deepcopy
from datetime import datetime, timedelta
import json
from pathlib import Path

import httpx
import pytest

from app.inference.manager import CompatibleProvider, InferenceManager, ModelConfig
from app.investigation.graph import GraphLimits, InvestigationGraph
from app.investigation.inputs import build_initial_alert
from app.investigation.report import evidence_catalogue
from app.tools.investigation import baseline_from_lookback, create_registry


@pytest.fixture
def state():
    records = json.loads((Path(__file__).resolve().parents[1] / "tests/fixtures/a7_observation_records.json").read_text(encoding="utf-8"))
    alert = build_initial_alert(event_id=records["event_id"], service="orders",
        alert_at=datetime.fromisoformat(records["alert_at"]), samples=records["alert_samples"])
    return {"initial_alert": alert.model_dump(mode="json"), "evidence": [], "trace": [], "tool_calls": 0}


def add_result(state, *, availability="available", minutes=10):
    at = datetime.fromisoformat(state["initial_alert"]["alert_at"])
    selected = {"metric": "error_rate", "lookback_minutes": minutes}
    parameters = baseline_from_lookback(selected, service="orders", alert_at=at).model_dump(mode="json")
    rows = [{"service": "orders", "metric": "error_rate", "mean": .01, "unit": "ratio", "sample_count": 2,
        "first_observed_at": (at - timedelta(minutes=5)).isoformat(),
        "last_observed_at": (at - timedelta(minutes=4)).isoformat(),
        "reference_kind": "historical_reference_not_verified_healthy"}] if availability == "available" else []
    status = {"available": "success", "no_data": "empty", "unavailable": "error"}[availability]
    error = "invalid_parameters" if status == "error" else None
    result = {"tool": "query_metric_baseline", "status": status, "availability": availability,
              "items": rows, "error_code": error}
    state["evidence"].append(result)
    state["trace"] += [{"event": "tool_started", "tool": "query_metric_baseline", "parameters": parameters,
                         "requested_parameters": selected},
                       {"event": "tool_completed", "request": {"tool": "query_metric_baseline", "parameters": parameters},
                        "result": {"status": status, "items": rows}}]
    state["tool_calls"] += 1


def render(tmp_path, state, *, local=True):
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: pytest.fail("No model call"))) as client:
            config = ModelConfig(retries=0)
            graph = InvestigationGraph(InferenceManager(CompatibleProvider(config, client)),
                create_registry(tmp_path / "unused.sqlite3"),
                limits=GraphLimits(max_model_calls=3, max_tool_calls=2, timeout_seconds=60), history_lookback=local)
            return graph._prompt(state)
    prompt = asyncio.run(run())
    return (json.loads(prompt.split("\nPlanning input: ", 1)[1]) if local else None), prompt


def test_first_turn_only_shows_neutral_alert_and_no_prefetched_evidence(tmp_path, state):
    payload, prompt = render(tmp_path, state)
    assert payload["remaining_tool_calls"] == 2
    assert payload["tool_evidence"] == []
    alert = payload["alert_observations"]
    assert set(alert) == {"event_id", "service", "alert_at", "facts"}
    assert [f["evidence_id"] for f in alert["facts"]] == ["alert:0", "alert:1", "alert:2"]
    assert alert["facts"][0]["value"] == .18 and alert["facts"][0]["kind"] == "alert_measurement"
    assert all(x not in prompt for x in ["scenario_id", "fixture_id", "downstream_timeout", "1420", '"mean"'])


def test_tool_evidence_has_actual_query_id_kind_and_budget_without_mutating_state(tmp_path, state):
    add_result(state)
    before = deepcopy(state)
    payload, _ = render(tmp_path, state)
    result = payload["tool_evidence"][0]
    assert result["evidence_id"] == "result:0"
    assert result["query_parameters"] == {"metric": "error_rate", "lookback_minutes": 10}
    assert "service" not in result["query_parameters"]
    assert state["trace"][1]["request"]["parameters"] == before["trace"][1]["request"]["parameters"]
    assert result["requested_parameters"] == {"metric": "error_rate", "lookback_minutes": 10}
    assert result["remaining_tool_calls_after_result"] == payload["remaining_tool_calls"] == 1
    assert result["items"][0]["evidence_id"] == "tool:0:0"
    assert result["items"][0]["kind"] == "historical_reference"
    assert result["items"][0]["mean"] == .01
    assert payload["alert_observations"]["facts"][0]["value"] == .18
    assert state == before


def test_zero_budget_requests_finish_and_ids_match_unchanged_report_catalogue(tmp_path, state):
    add_result(state)
    add_result(state, minutes=30)
    payload, prompt = render(tmp_path, state)
    assert payload["remaining_tool_calls"] == 0
    assert "finish" in payload["next_action_instruction"] and "缺口" in payload["next_action_instruction"]
    assert [r["remaining_tool_calls_after_result"] for r in payload["tool_evidence"]] == [1, 0]
    ids = [r["items"][0]["evidence_id"] for r in payload["tool_evidence"]]
    assert ids == ["tool:0:0", "tool:1:0"]
    assert ids == [f["evidence_id"] for f in evidence_catalogue(state)["facts"] if f["evidence_id"].startswith("tool:")]
    # Prompt guidance does not alter the Decision action schema or tool capability schemas.
    assert '"call_tool", "finish"' in prompt


@pytest.mark.parametrize("availability", ["no_data", "unavailable"])
def test_empty_or_failed_result_keeps_status_and_does_not_invent_numeric_facts(tmp_path, state, availability):
    add_result(state, availability=availability)
    payload, _ = render(tmp_path, state)
    result = payload["tool_evidence"][0]
    assert result["evidence_id"] == "result:0"
    assert result["availability"] == availability and result["items"] == []
    assert result["query_parameters"] is not None


def test_missing_query_metadata_is_explicit_not_fabricated(tmp_path, state):
    add_result(state)
    state["trace"] = []
    payload, _ = render(tmp_path, state)
    result = payload["tool_evidence"][0]
    assert result["query_parameters"] is None
    assert result["metadata_gap"] == "query_parameters_not_recorded"


def test_handbook_evidence_uses_real_source_id_and_method_kind(tmp_path, state):
    state["evidence"] = [{"tool": "search_runbooks", "status": "success", "availability": "available",
        "items": [{"source_id": "handbook#checks", "text": "排查方法，不是本次观测。"}], "error_code": None}]
    state["tool_calls"] = 1
    payload, _ = render(tmp_path, state)
    item = payload["tool_evidence"][0]["items"][0]
    assert item["evidence_id"] == "handbook#checks" and item["kind"] == "runbook_method"


def test_legacy_prompt_unchanged_without_local_flag(tmp_path, state):
    add_result(state)
    _, prompt = render(tmp_path, state, local=False)
    assert "\nPlanning input: " not in prompt
    assert "Tool results: " in prompt and "Initial alert: " in prompt
