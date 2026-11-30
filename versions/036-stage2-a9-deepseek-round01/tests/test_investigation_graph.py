import asyncio
import json
from datetime import datetime
from pathlib import Path

import httpx
import pytest

from app.inference.manager import CompatibleProvider, InferenceManager, ModelConfig
from app.investigation.graph import GraphLimits, InvestigationGraph
from app.investigation.graph_demo import run_demo
from app.investigation.inputs import build_initial_alert
from app.tools.investigation import create_registry


ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def records():
    return json.loads((ROOT / "tests/fixtures/a7_observation_records.json").read_text(encoding="utf-8"))


def alert_for(records):
    return build_initial_alert(event_id=records["event_id"], service=records["service"],
        alert_at=datetime.fromisoformat(records["alert_at"]), samples=records["alert_samples"])


def dependency_action(records):
    return {"action": "call_tool", "tool": "query_dependency_metrics", "parameters": {
        "service": "orders", "start": records["alert_at"], "end": records["alert_at"]}}


async def run_graph(records, tmp_path, reply, *, limits=None, allowed=None, dependency=None):
    requests = []
    def handler(request):
        body = json.loads(request.content)
        requests.append(body)
        response = reply(body, len(requests))
        if isinstance(response, httpx.Response):
            return response
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(response)}, "finish_reason": "stop"}]})
    config = ModelConfig(endpoint="https://mock.invalid/chat/completions", model="offline-mock", retries=0,
                         attempt_timeout=1, total_timeout=2)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler), trust_env=False) as client:
        manager = InferenceManager(CompatibleProvider(config, client))
        kwargs = {"allowed_tools": allowed} if allowed is not None else {}
        graph = InvestigationGraph(manager, create_registry(tmp_path / "unused.sqlite3", dependency_query=dependency),
                                   limits=limits, **kwargs)
        alert = alert_for(records)
        before = alert.model_dump_json()
        result = await graph.run(alert)
        assert alert.model_dump_json() == before
    return result, requests


def test_actual_langgraph_routes_on_visible_tool_result_and_never_marks_diagnosis_success(records):
    outcomes, diagram = asyncio.run(run_demo(records))
    found, empty = outcomes["found"], outcomes["no-data"]
    assert found["model_requests"][0] == empty["model_requests"][0]
    assert [e["tool"] for e in found["state"]["evidence"]] == ["query_dependency_metrics", "query_metric_baseline"]
    assert [e["tool"] for e in empty["state"]["evidence"]] == ["query_dependency_metrics", "search_runbooks"]
    assert empty["state"]["evidence"][0]["availability"] == "no_data"
    for result in outcomes.values():
        assert result["state"]["status"] == "needs_review"
        assert result["state"]["stop_reason"] == "model_finished"
        assert result["state"]["model_calls"] == 3
        assert result["state"]["tool_calls"] == 2
        assert result["diagnosis_quality"] == "not_evaluated"
    assert "prepare_model" in diagram and "execute_tool" in diagram
    first = found["model_requests"][0]["messages"][0]["content"]
    assert json.loads(first.rsplit("Initial alert: ", 1)[1]) == found["state"]["initial_alert"]
    assert all(label not in first for label in ("fixture_id", "scenario_id", "downstream_timeout", "1420", "Tool results: "))
    assert "1420" in found["model_requests"][1]["messages"][0]["content"]
    assert "historical_reference_not_verified_healthy" in found["model_requests"][2]["messages"][0]["content"]


def test_tool_results_are_accumulated_in_order_and_trace_counts_actual_starts(records, tmp_path):
    action = dependency_action(records)
    def reply(body, number):
        return action if number == 1 else {"action": "finish", "notes": ["无数据，仍待调查"]}
    state, requests = asyncio.run(run_graph(records, tmp_path, reply))
    assert state["status"] == "needs_review"
    assert state["evidence"][0]["availability"] == "no_data"
    assert sum(t["event"] == "model_started" for t in state["trace"]) == state["model_calls"] == len(requests)
    assert sum(t["event"] == "tool_completed" for t in state["trace"]) == state["tool_calls"] == 1


def test_repeated_tool_request_stops_before_second_execution(records, tmp_path):
    state, requests = asyncio.run(run_graph(records, tmp_path, lambda body, n: dependency_action(records)))
    assert state["stop_reason"] == "repeated_tool_request"
    assert state["tool_calls"] == len(state["evidence"]) == 1
    assert len(requests) == 2


def test_model_and_tool_budgets_are_separate(records, tmp_path):
    action = dependency_action(records)
    state, requests = asyncio.run(run_graph(records, tmp_path, lambda body, n: action,
        limits=GraphLimits(max_model_calls=1)))
    assert state["stop_reason"] == "model_budget_exhausted"
    assert len(requests) == state["model_calls"] == state["tool_calls"] == 1
    def distinct(body, n):
        return {"action": "call_tool", "tool": "search_runbooks", "parameters": {"query": "指标" if n == 1 else "服务"}}
    state, requests = asyncio.run(run_graph(records, tmp_path, distinct, limits=GraphLimits(max_tool_calls=1)))
    assert state["stop_reason"] == "tool_budget_exhausted"
    assert len(requests) == 2 and state["tool_calls"] == 1


@pytest.mark.parametrize("mode", ["unknown_tool", "repair", "cross_service", "forged_alert_time"])
def test_server_context_and_read_only_allowlist_cannot_be_overridden(records, tmp_path, mode):
    action = dependency_action(records)
    expected = "tool_not_allowed"
    if mode in ("unknown_tool", "repair"):
        action["tool"] = "invented_tool" if mode == "unknown_tool" else "restart_database"
    elif mode == "cross_service":
        action["parameters"]["service"] = "payments"
        expected = "invalid_tool_context"
    else:
        action.update(tool="query_metric_baseline", parameters={"service": "orders", "metric": "latency_ms",
            "start": "2026-11-29T00:00:00Z", "end": "2026-11-29T00:01:00Z", "alert_at": "2026-11-30T00:00:00Z"})
        expected = "invalid_tool_context"
    async def backend(_):
        pytest.fail("Rejected context must not reach backend")
    state, requests = asyncio.run(run_graph(records, tmp_path, lambda body, n: action, dependency=backend))
    assert state["status"] == "failed" and state["stop_reason"] == expected
    assert state["tool_calls"] == 0 and state["evidence"] == []
    assert len(requests) == 1


def test_baseline_alert_time_is_injected_from_trusted_state(records, tmp_path):
    action = {"action": "call_tool", "tool": "query_metric_baseline", "parameters": {
        "metric": "latency_ms", **records["reference_window"]}}
    state, _ = asyncio.run(run_graph(records, tmp_path,
        lambda body, n: action if n == 1 else {"action": "finish"}))
    request = next(t for t in state["trace"] if t["event"] == "tool_started")
    assert datetime.fromisoformat(request["parameters"]["alert_at"]) == datetime.fromisoformat(records["alert_at"])
    assert request["parameters"]["service"] == "orders"
    assert state["evidence"][0]["availability"] == "no_data"


@pytest.mark.parametrize("mode,expected", [("json", "invalid_model_output"), ("schema", "invalid_model_output"),
    ("truncated", "truncated_output"), ("http", "provider_http_503")])
def test_model_failures_stop_without_extra_provider_attempts(records, tmp_path, mode, expected):
    def reply(body, n):
        if mode == "http":
            return httpx.Response(503)
        text = "not JSON" if mode == "json" else json.dumps({"action": "finish", "tool": "query_metrics"})
        return httpx.Response(200, json={"choices": [{"message": {"content": text},
            "finish_reason": "length" if mode == "truncated" else "stop"}]})
    state, requests = asyncio.run(run_graph(records, tmp_path, reply))
    assert state["stop_reason"] == expected
    assert state["status"] == "failed" and state["tool_calls"] == 0
    assert len(requests) == state["model_calls"] == 1


def test_tool_failure_is_visible_and_can_be_followed_by_other_tool(records, tmp_path):
    async def backend(_):
        raise RuntimeError("PRIVATE_BACKEND_ERROR")
    def reply(body, n):
        if n == 1:
            return dependency_action(records)
        if n == 2:
            assert '"availability": "unavailable"' in body["messages"][0]["content"]
            return {"action": "call_tool", "tool": "search_runbooks", "parameters": {"query": "服务告警"}}
        return {"action": "finish"}
    state, _ = asyncio.run(run_graph(records, tmp_path, reply, dependency=backend))
    assert state["status"] == "needs_review"
    assert [e["tool"] for e in state["evidence"]] == ["query_dependency_metrics", "search_runbooks"]
    assert state["evidence"][0]["error_code"] == "tool_failed"
    assert "PRIVATE_BACKEND_ERROR" not in json.dumps(state)


def test_deadline_preserves_started_model_count(records, tmp_path):
    async def run():
        async def slow(request):
            await asyncio.sleep(0.3)
            return httpx.Response(200, json={"choices": [{"message": {"content": '{"action":"finish"}'}}]})
        config = ModelConfig(retries=0, attempt_timeout=1, total_timeout=2)
        async with httpx.AsyncClient(transport=httpx.MockTransport(slow)) as client:
            graph = InvestigationGraph(InferenceManager(CompatibleProvider(config, client)),
                create_registry(tmp_path / "unused.sqlite3"), limits=GraphLimits(timeout_seconds=0.05))
            return await graph.run(alert_for(records))
    state = asyncio.run(run())
    assert state["stop_reason"] == "total_timeout" and state["status"] == "failed"
    assert state["model_calls"] == 1 and state["tool_calls"] == 0
    assert state["trace"][-1]["usage_may_be_incomplete"]


def test_prompt_growth_stops_before_an_unbounded_model_request(records, tmp_path):
    async def backend(_):
        # Legitimate shaped large observation set, not a prompt override.
        from uuid import uuid4
        row = records["dependency_observations"][0]
        return [{**row, "observation_id": str(uuid4())} for _ in range(100)]
    state, requests = asyncio.run(run_graph(records, tmp_path, lambda body, n: dependency_action(records), dependency=backend))
    assert state["stop_reason"] == "invalid_model_request"
    assert len(requests) == 1 and state["tool_calls"] == 1


def test_no_langsmith_network_trace_even_if_environment_enables_it(records, tmp_path, monkeypatch):
    import requests
    network = []
    def forbidden(*args, **kwargs):
        network.append(True)
        raise AssertionError("Cloud tracing is disabled for this graph")
    monkeypatch.setenv("LANGSMITH_TRACING", "true")
    monkeypatch.setenv("LANGCHAIN_TRACING_V2", "true")
    monkeypatch.setattr(requests.Session, "request", forbidden)
    state, _ = asyncio.run(run_graph(records, tmp_path, lambda body, n: {"action": "finish"}))
    assert state["status"] == "needs_review"
    assert network == []


def test_graph_refuses_hidden_retries_and_non_read_only_allowlist(tmp_path):
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: pytest.fail("No calls"))) as client:
            registry = create_registry(tmp_path / "unused.sqlite3")
            with pytest.raises(ValueError, match="retries=0"):
                InvestigationGraph(InferenceManager(CompatibleProvider(ModelConfig(), client)), registry)
            with pytest.raises(ValueError, match="read-only"):
                InvestigationGraph(InferenceManager(CompatibleProvider(ModelConfig(retries=0), client)), registry,
                                   allowed_tools=frozenset({"restart_database"}))
    asyncio.run(run())
