import asyncio
from copy import deepcopy
import hashlib
import json
from pathlib import Path

import httpx
import pytest

from app.inference import second_plan_ab as ab
from app.inference.local_investigation import LocalRecordingTransport
from app.inference.local_probe import BASE_URL, MODEL_ALIAS


SOURCE = Path(__file__).resolve().parents[1] / "reports/a9-planning-evidence/run-001"


def test_frozen_state_and_single_variable_input_change_preserve_source():
    before = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in SOURCE.iterdir() if p.is_file()}
    prepared = ab.prepare_inputs(SOURCE)
    original = json.loads((SOURCE / "model-calls.json").read_text(encoding="utf-8"))[1]["request"]
    assert prepared["control"] == original
    frozen = prepared["frozen_state"]
    assert frozen["model_calls"] == frozen["tool_calls"] == 1
    assert frozen["status"] == "running" and frozen["stop_reason"] is None
    assert frozen["trace"][-1]["event"] == "tool_completed"
    assert len(frozen["trace"]) == 4 and len(frozen["seen_requests"]) == 1
    left = prepared["control"]["messages"][0]["content"]
    right = prepared["without_server_parameters"]["messages"][0]["content"]
    prefix, block = left.split("\nPlanning input: ", 1)
    other_prefix, other = right.split("\nPlanning input: ", 1)
    assert prefix == other_prefix
    original_payload = json.loads(block)
    expected = deepcopy(original_payload)
    expected["tool_evidence"][0]["query_parameters"] = {"metric": "error_rate"}
    assert json.loads(other) == expected
    assert expected["tool_evidence"][0]["requested_parameters"] == {"metric": "error_rate", "lookback_minutes": 10}
    assert expected["tool_evidence"][0]["items"][0]["service"] == "orders"
    assert expected["remaining_tool_calls"] == 1
    assert set(prepared["removed_fields"]) == {"service", "start", "end", "limit", "alert_at"}
    assert before == {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in SOURCE.iterdir() if p.is_file()}


@pytest.mark.parametrize("parameters,valid,repeat", [
    ({"metric": "error_rate", "lookback_minutes": 10}, True, True),
    ({"metric": "latency_ms", "lookback_minutes": 10}, True, False),
    ({"metric": "error_rate", "lookback_minutes": 10, "service": "orders", "tool": "0:0"}, False, True),
])
def test_legality_and_repeat_intent_are_separate_without_repair(parameters, valid, repeat):
    state = ab.prepare_inputs(SOURCE)["frozen_state"]
    before = deepcopy(state)
    result = ab.validate_proposal({"action": "call_tool", "tool": "query_metric_baseline", "parameters": parameters}, state)
    assert result["parameters_valid"] is valid
    assert result["repeats_completed_baseline_choice"] is repeat
    assert result["repeats_completed_request_exact"] is (repeat if valid else None)
    assert result["tool_executed"] is False
    assert state == before


def test_finish_has_no_tool_parameter_accuracy():
    result = ab.validate_proposal({"action": "finish", "notes": ["待复核"]}, ab.prepare_inputs(SOURCE)["frozen_state"])
    assert result["parameters_valid"] is None and result["repeats_completed_request_exact"] is None
    assert result["tool_executed"] is False


def test_custom_validation_errors_are_serializable_without_exception_context():
    state = ab.prepare_inputs(SOURCE)["frozen_state"]
    result = ab.validate_proposal({"action": "call_tool", "tool": "query_metric_baseline",
        "parameters": {"metric": "error_rate", "lookback_minutes": "10"}}, state)
    assert result["parameters_valid"] is False
    assert all("ctx" not in e for e in result["parameter_errors"])
    assert json.loads(json.dumps(result))["parameters_valid"] is False


@pytest.mark.parametrize("first_http_error", [False, True], ids=["two-decisions", "no-retry-on-failure"])
def test_two_arms_each_once_no_tools_no_overwrite(tmp_path, monkeypatch, first_http_error):
    calls = []
    def handler(request):
        assert str(request.url) == BASE_URL + "/v1/chat/completions"
        assert "authorization" not in request.headers
        calls.append(json.loads(request.content))
        if len(calls) == 1 and first_http_error:
            return httpx.Response(503)
        parameters = {"metric": "error_rate", "lookback_minutes": 10}
        if len(calls) == 1:
            parameters["service"] = "orders"
        return httpx.Response(200, json={"model": MODEL_ALIAS, "choices": [{"message": {"content": json.dumps({
            "action": "call_tool", "tool": "query_metric_baseline", "parameters": parameters})}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 20}})
    monkeypatch.setattr(ab, "LocalRecordingTransport", lambda output: LocalRecordingTransport(
        output, inner=httpx.MockTransport(handler)))
    monkeypatch.setenv("AIOPS_LLM_API_KEY", "unwanted-secret")
    output = tmp_path / "ab"
    result = asyncio.run(ab.run_experiment(output, SOURCE))
    assert len(calls) == 2
    assert result["tool_executions"] == result["graph_continuations"] == 0
    experiment = result["results"]["without_server_parameters"]
    assert experiment["proposal_check"]["parameters_valid"] is True
    assert experiment["proposal_check"]["repeats_completed_request_exact"] is True
    if first_http_error:
        assert result["results"]["control"]["error_code"] == "provider_http_503"
    else:
        assert result["results"]["control"]["proposal_check"]["parameters_valid"] is False
    original = (output / "summary.json").read_bytes()
    with pytest.raises(FileExistsError):
        asyncio.run(ab.run_experiment(output, SOURCE))
    assert (output / "summary.json").read_bytes() == original
    assert len(calls) == 2 and b"unwanted-secret" not in original
