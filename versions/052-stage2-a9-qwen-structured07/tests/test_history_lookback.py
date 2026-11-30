import asyncio
import json
from datetime import datetime, timedelta
from pathlib import Path

import httpx
import pytest
from pydantic import ValidationError

from app.inference.manager import CompatibleProvider, InferenceManager, ModelConfig
from app.investigation.graph import GraphLimits, InvestigationGraph
from app.investigation.inputs import build_initial_alert
from app.persistence.database import get_connection, initialize_database
from app.tools.investigation import BaselineQuery, baseline_from_lookback, create_registry
from app.tools.registry import ToolContext


@pytest.fixture
def case(tmp_path):
    records = json.loads((Path(__file__).resolve().parents[1] / "tests/fixtures/a7_observation_records.json").read_text(encoding="utf-8"))
    path = tmp_path / "historical.sqlite3"
    initialize_database(path)
    at = datetime.fromisoformat(records["alert_at"])
    rows = records["alert_samples"] + records["historical_samples"] + [
        {"service": "orders", "metric": "error_rate", "value": .8, "observed_at": (at - timedelta(minutes=31)).isoformat()},
        {"service": "orders", "metric": "error_rate", "value": .9, "observed_at": (at + timedelta(seconds=1)).isoformat()},
        {"service": "payments", "metric": "error_rate", "value": .7, "observed_at": (at - timedelta(minutes=1)).isoformat()},
        {"service": "orders", "metric": "error_rate", "value": .01, "observed_at": (at - timedelta(microseconds=1)).isoformat()}]
    with get_connection(path) as connection:
        connection.executemany("INSERT INTO metric_samples(service,metric,value,observed_at) VALUES (?,?,?,?)",
            [(r["service"], r["metric"], r["value"], r["observed_at"]) for r in rows])
    alert = build_initial_alert(event_id=records["event_id"], service=records["service"], alert_at=at, samples=records["alert_samples"])
    return path, alert


@pytest.mark.parametrize("minutes", [5, 10, 30])
def test_window_is_computed_from_alert_and_original_validator_still_applies(minutes):
    at = datetime.fromisoformat("2026-11-29T08:00:00+08:00")
    query = baseline_from_lookback({"metric": "error_rate", "lookback_minutes": minutes}, service="orders", alert_at=at)
    assert query.start == at - timedelta(minutes=minutes)
    assert query.end == at - timedelta(microseconds=1)
    assert query.end < query.alert_at
    assert query.limit == 100 and query.service == "orders"
    with pytest.raises(ValidationError):
        BaselineQuery(**{**query.model_dump(), "end": at})


@pytest.mark.parametrize("selection", [
    {"metric": "error_rate", "lookback_minutes": x} for x in [0, -5, 60, "5", 5.0, True, None]
] + [{"metric": "unknown", "lookback_minutes": 5}, {"metric": "error_rate"},
     {"metric": "error_rate", "lookback_minutes": 5, "start": "2026-11-29T00:00:00Z"},
     {"metric": "error_rate", "lookback_minutes": 5, "service": "payments"},
     {"metric": "error_rate", "lookback_minutes": 5, "limit": 500}],
    ids=["zero", "negative", "unbounded", "string", "float", "bool", "null", "metric", "missing", "time", "service", "limit"])
def test_model_cannot_override_trusted_window_or_expand_lookback(selection):
    with pytest.raises(ValidationError):
        baseline_from_lookback(selection, service="orders", alert_at=datetime.fromisoformat("2026-11-29T00:00:00Z"))


def test_naive_alert_time_is_still_rejected():
    with pytest.raises(ValidationError):
        baseline_from_lookback({"metric": "error_rate", "lookback_minutes": 5}, service="orders", alert_at=datetime(2026, 11, 29))


async def run_case(case, selections):
    path, alert = case
    bodies = []
    def handler(request):
        body = json.loads(request.content)
        bodies.append(body)
        number = len(bodies)
        decision = ({"action": "call_tool", "tool": "query_metric_baseline", "parameters": selections[number - 1]}
                    if number <= len(selections) else {"action": "finish"})
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(decision)}, "finish_reason": "stop"}]})
    registry = create_registry(path)
    config = ModelConfig(retries=0, attempt_timeout=1, total_timeout=2)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler), trust_env=False) as client:
        graph = InvestigationGraph(InferenceManager(CompatibleProvider(config, client)), registry,
            limits=GraphLimits(max_model_calls=3, max_tool_calls=2, timeout_seconds=60), history_lookback=True)
        state = await graph.run(alert)
    return state, bodies, registry


def test_actual_graph_expands_window_and_reads_only_historical_scoped_values(case):
    selection = {"metric": "error_rate", "lookback_minutes": 10}
    state, bodies, registry = asyncio.run(run_case(case, [selection]))
    assert state["status"] == "needs_review"
    assert state["tool_calls"] == 1 and len(bodies) == 2
    schemas = json.loads(bodies[0]["messages"][0]["content"].split(" Available tools: ", 1)[1].split("\n", 1)[0])
    schema = next(s["parameters"] for s in schemas if s["name"] == "query_metric_baseline")
    assert set(schema["properties"]) == {"metric", "lookback_minutes"}
    assert schema["properties"]["lookback_minutes"]["enum"] == [5, 10, 30]
    assert schema["additionalProperties"] is False
    # The underlying registry and legacy contract were not rewritten.
    raw = next(s["parameters"] for s in registry.schemas(ToolContext("orders", frozenset({"query_metric_baseline"})))
               if s["name"] == "query_metric_baseline")
    assert {"start", "end", "alert_at", "service", "limit"} <= raw["properties"].keys()
    started = next(t for t in state["trace"] if t["event"] == "tool_started")
    assert started["requested_parameters"] == selection
    assert started["window_source"] == "server_alert_time"
    assert datetime.fromisoformat(started["parameters"]["end"]) < case[1].alert_at
    item = state["evidence"][0]["items"][0]
    assert item["mean"] == pytest.approx(.01) and item["sample_count"] == 3
    assert item["reference_kind"] == "historical_reference_not_verified_healthy"
    assert state["evidence"][0]["status"] == "success"


def test_absent_history_remains_no_data(case):
    state, _, _ = asyncio.run(run_case(case, [{"metric": "cpu_percent", "lookback_minutes": 5}]))
    assert state["evidence"][0]["availability"] == "no_data"
    assert state["evidence"][0]["items"] == []


def test_repeated_selection_stops_before_duplicate_query(case):
    choice = {"metric": "error_rate", "lookback_minutes": 10}
    state, bodies, _ = asyncio.run(run_case(case, [choice, choice]))
    assert state["stop_reason"] == "repeated_tool_request"
    assert state["tool_calls"] == 1 and len(bodies) == 2


def test_existing_two_tool_limit_is_not_expanded(case):
    choices = [{"metric": name, "lookback_minutes": 10} for name in ["error_rate", "latency_ms", "db_connections"]]
    state, bodies, _ = asyncio.run(run_case(case, choices))
    assert state["stop_reason"] == "tool_budget_exhausted"
    assert state["tool_calls"] == len(state["evidence"]) == 2
    assert len(bodies) == 3


def test_raw_timestamp_override_is_rejected_before_tool(case):
    choice = {"metric": "error_rate", "lookback_minutes": 10, "alert_at": "2026-12-01T00:00:00Z"}
    state, bodies, _ = asyncio.run(run_case(case, [choice]))
    assert state["stop_reason"] == "invalid_history_parameters"
    assert state["tool_calls"] == 0 and state["evidence"] == []
    assert len(bodies) == 1
