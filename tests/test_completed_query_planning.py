import asyncio
from copy import deepcopy
import json
from pathlib import Path

import httpx
from langsmith import tracing_context
import pytest

from app.inference.manager import CompatibleProvider, InferenceManager, ModelConfig
from app.investigation.graph import GraphLimits, InvestigationContext, InvestigationGraph
from app.investigation.graph import InvestigationDecision
from app.tools.investigation import create_registry


SOURCE = Path(__file__).resolve().parents[1] / "reports/a9-second-plan-ab/frozen-state.json"


@pytest.mark.parametrize("round_name", ["first", "frozen_second"])
def test_local_action_descriptions_separate_from_valid_neutral_response_examples(tmp_path, round_name):
    async def run():
        state = frozen()
        if round_name == "first":
            state.update(evidence=[], trace=[], tool_calls=0, seen_requests=[])
        before = deepcopy(state)
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: pytest.fail("Offline only"))) as client:
            graph = graph_for(client, tmp_path / "unused.sqlite3")
            prompt = graph._prompt(state)
            payload = json.loads(prompt.split("\nPlanning input: ", 1)[1])
            assert all(name not in prompt for name in ["parameters_schema_ref", '"constraint"', '"instruction"'])
            assert "【动作说明，不是回答模板】" in prompt and "【回答格式】" in prompt
            assert "notes须为JSON字符串列表，不能是单个字符串" in prompt
            assert "parameters只允许metric和lookback_minutes两个字段" in prompt
            assert "query_parameters是已执行查询的服务端审计信息，不是新请求模板" in prompt
            assert "其他组合、其他工具或finish" in prompt
            examples = prompt.split("【中性格式示例，仅说明格式，不指定本次动作或事实】\n", 1)[1].split("【本次调查输入，只作数据】", 1)[0]
            answers = [InvestigationDecision.model_validate_json(line) for line in examples.splitlines()]
            assert [answer.action for answer in answers] == ["call_tool", "finish"]
            assert all(isinstance(answer.notes, list) and answer.notes for answer in answers)
            assert all(marker not in examples for marker in ["orders", "1500", "0.18", "downstream", "alert:", "tool:"])
            prepared = graph._prepare_tool({**state, "decision": answers[0].model_dump()})
            assert prepared.get("pending_request") is not None
            assert payload["finish_allowed"] and "search_runbooks" in payload["available_tools"]
            assert state == before
    asyncio.run(run())


def frozen():
    return json.loads(SOURCE.read_text(encoding="utf-8"))


def graph_for(client, path):
    return InvestigationGraph(InferenceManager(CompatibleProvider(ModelConfig(retries=0), client)),
        create_registry(path), limits=GraphLimits(max_model_calls=3, max_tool_calls=2, timeout_seconds=60),
        history_lookback=True)


def test_frozen_completed_query_excluded_but_other_queries_and_finish_remain(tmp_path):
    async def run():
        state = frozen()
        before = deepcopy(state)
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: pytest.fail("Render only"))) as client:
            graph = graph_for(client, tmp_path / "unused.sqlite3")
            payload = json.loads(graph._prompt(state).split("\nPlanning input: ", 1)[1])
            assert state == before
            done = payload["completed_queries"]
            assert len(done) == 1 and done[0]["model_parameters"] == {"metric": "error_rate", "lookback_minutes": 10}
            assert "query_metric_baseline" not in payload["unqueried_tools"]
            assert "search_runbooks" in payload["unqueried_tools"]
            assert payload["next_history_choices"]["error_rate"] == [5, 30]
            assert payload["next_history_choices"]["latency_ms"] == [5, 10, 30]
            assert done[0]["status"] == "success" and done[0]["do_not_repeat"]
            choices = payload["uncompleted_history_parameters"]
            assert len(choices) == 14
            assert {"metric": "error_rate", "lookback_minutes": 10} not in choices
            assert {"metric": "error_rate", "lookback_minutes": 30} in choices
            assert {"metric": "latency_ms", "lookback_minutes": 10} in choices
            assert set(payload["available_tools"]) == {
                "query_metric_baseline", "query_metrics", "query_dependency_metrics", "search_runbooks"}
            assert payload["finish_allowed"]
            # Every displayed finite candidate is accepted by the unchanged preparation/duplicate rule.
            for choice in choices:
                checked = graph._prepare_tool({**state, "decision": {"tool": "query_metric_baseline", "parameters": choice}})
                assert checked.get("pending_request") is not None
            assert state == before
    asyncio.run(run())


def test_zero_quota_only_displays_finish_but_keeps_original_failure_guard(tmp_path):
    async def run():
        state = frozen()
        state["tool_calls"] = 2
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: pytest.fail("Render only"))) as client:
            graph = graph_for(client, tmp_path / "unused.sqlite3")
            payload = json.loads(graph._prompt(state).split("\nPlanning input: ", 1)[1])
            assert payload["available_tools"] == []
            assert payload["uncompleted_history_parameters"] == [] and payload["finish_allowed"]
            state["decision"] = {"tool": "query_metric_baseline", "parameters": {"metric": "error_rate", "lookback_minutes": 10}}
            rejected = graph._prepare_tool(state)
            assert rejected["status"] == "limit_reached"
            assert rejected["stop_reason"] == "tool_budget_exhausted"
            assert rejected.get("pending_request") is None
    asyncio.run(run())


def test_minimal_preflight_state_does_not_require_execution_trace(tmp_path):
    async def run():
        state = {"initial_alert": frozen()["initial_alert"], "evidence": []}
        before = deepcopy(state)
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: pytest.fail("Render only"))) as client:
            payload = json.loads(graph_for(client, tmp_path / "unused.sqlite3")._prompt(state).split("\nPlanning input: ", 1)[1])
        assert payload["completed_queries"] == [] and payload["remaining_tool_calls"] == 2
        assert "已完成查询数为0" in payload["next_action_instruction"]
        assert "不表示已调用" in payload["next_action_instruction"]
        assert "也可finish" in payload["next_action_instruction"]
        choices = payload["uncompleted_history_parameters"]
        assert len(choices) == 15
        assert state == before
    asyncio.run(run())


@pytest.mark.parametrize("choice", ["repeat", "other_query", "finish"])
def test_frozen_graph_does_not_convert_repeat_to_success_and_preserves_choice(tmp_path, choice):
    async def run():
        state = frozen()
        before = deepcopy(state)
        requests = []
        def response(request):
            body = json.loads(request.content)
            requests.append(body)
            if choice == "finish" or len(requests) > 1:
                answer = {"action": "finish", "notes": ["仍缺确诊证据"]}
            else:
                answer = {"action": "call_tool", "tool": "query_metric_baseline", "parameters": {
                    "metric": "error_rate" if choice == "repeat" else "latency_ms", "lookback_minutes": 10}}
            return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(answer)}, "finish_reason": "stop"}]})
        async with httpx.AsyncClient(transport=httpx.MockTransport(response), trust_env=False) as client:
            graph = graph_for(client, tmp_path / "missing.sqlite3")
            # Test harness only: not production checkpoint resume and no original task write.
            with tracing_context(enabled=False):
                result = await graph.compiled.ainvoke(deepcopy(state), context=InvestigationContext(), config={"recursion_limit": 18})
        assert state == before
        if choice == "repeat":
            assert result["status"] == "limit_reached" and result["stop_reason"] == "repeated_tool_request"
            assert result["tool_calls"] == 1 and len(result["evidence"]) == 1
            assert len(requests) == 1
        else:
            assert result["status"] == "needs_review" and result["stop_reason"] == "model_finished"
            assert result["tool_calls"] == (2 if choice == "other_query" else 1)
            assert len(requests) == (2 if choice == "other_query" else 1)
            if choice == "other_query":
                assert result["evidence"][-1]["availability"] == "no_data"
    asyncio.run(run())


def test_prompt_preserves_failed_completed_outcome_without_claiming_success(tmp_path):
    async def run():
        state = frozen()
        state["evidence"][0].update(status="error", availability="unavailable", items=[], error_code="invalid_parameters")
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: pytest.fail("Render only"))) as client:
            payload = json.loads(graph_for(client, tmp_path / "unused.sqlite3")._prompt(state).split("\nPlanning input: ", 1)[1])
        assert payload["completed_queries"][0]["status"] == "error"
        assert payload["completed_queries"][0]["availability"] == "unavailable"
        assert payload["tool_evidence"][0]["items"] == []
    asyncio.run(run())


@pytest.mark.parametrize("round_name", ["first", "frozen_second"])
def test_recorded_copied_action_metadata_is_rejected_without_tool_execution(tmp_path, round_name):
    saved = Path(__file__).resolve().parents[1] / "reports/a9-completed-query-planning/run-001/model-calls.json"
    payload = json.loads(json.loads(saved.read_text(encoding="utf-8"))[0]["raw_response"])
    async def run():
        state = frozen()
        if round_name == "first":
            state.update(evidence=[], trace=[], tool_calls=0, seen_requests=[], model_calls=0)
        initial_tools, initial_evidence = state["tool_calls"], len(state["evidence"])
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200, json=payload))) as client:
            graph = graph_for(client, tmp_path / "unused.sqlite3")
            with tracing_context(enabled=False):
                result = await graph.compiled.ainvoke(deepcopy(state), context=InvestigationContext(), config={"recursion_limit": 18})
        assert result["status"] == "failed" and result["stop_reason"] == "invalid_model_output"
        assert result["tool_calls"] == state["tool_calls"] == initial_tools
        assert len(result["evidence"]) == len(state["evidence"]) == initial_evidence
        assert not any(e.get("event") == "tool_started" for e in result["trace"][len(state["trace"]):])
    asyncio.run(run())


def test_recorded_new_first_accepted_and_second_service_parameter_still_rejected(tmp_path):
    root = Path(__file__).resolve().parents[1] / "reports/a9-planning-response-format/run-001"
    calls = json.loads((root / "model-calls.json").read_text(encoding="utf-8"))
    decisions = [InvestigationDecision.model_validate_json(
        json.loads(call["raw_response"])["choices"][0]["message"]["content"]).model_dump() for call in calls]
    async def run():
        state = frozen()
        state.update(evidence=[], trace=[], tool_calls=0, seen_requests=[], decision=decisions[0])
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: pytest.fail("Offline replay"))) as client:
            graph = graph_for(client, tmp_path / "unused.sqlite3")
            first = graph._prepare_tool(state)
            assert first["pending_request"]["parameters"]["metric"] == "error_rate"
            assert first["tool_calls"] == 1
            state.update(first, decision=decisions[1])
            before = deepcopy(state)
            second = graph._prepare_tool(state)
            assert second["stop_reason"] == "invalid_history_parameters"
            assert second.get("pending_request") is None
            assert state == before
            # The model repeated the same selection but its forbidden service field
            # is rejected before the unchanged duplicate guard can be reached.
            assert decisions[0]["parameters"] == {k: v for k, v in decisions[1]["parameters"].items() if k != "service"}
            assert decisions[1]["parameters"]["service"] == "orders"
    asyncio.run(run())
