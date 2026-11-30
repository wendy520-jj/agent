import asyncio
import json
from decimal import Decimal

import httpx
import pytest

from app.inference.deepseek_validation import PEAK, OFFPEAK, allow_call, estimated_cny, reserve_cny, run_phase
from app.inference.manager import CompatibleProvider, InferenceManager, ModelConfig


def test_deepseek_request_flags_cache_usage_and_currency():
    async def reply(request):
        body = json.loads(request.content)
        assert body["thinking"] == {"type": "disabled"}
        assert body["response_format"] == {"type": "json_object"}
        assert body["max_tokens"] == 256
        return httpx.Response(200, json={"choices": [{"message": {"content": "{}"}}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 10,
                      "prompt_cache_hit_tokens": 60, "prompt_cache_miss_tokens": 40}})

    async def run():
        config = ModelConfig(thinking_mode="disabled", json_output=True, retries=0)
        async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as client:
            result = await InferenceManager(CompatibleProvider(config, client)).generate("Return JSON")
        record = result.record.model_dump()
        assert record["cache_hit_tokens"] == 60
        assert record["estimated_cost_usd"] is None
        assert estimated_cny(record, PEAK) == Decimal("0.0001624")
        assert estimated_cny(record, OFFPEAK) == Decimal("0.0000812")
    asyncio.run(run())


def test_unknown_usage_and_missing_cache_are_conservative():
    assert estimated_cny(None, PEAK) is None
    record = {"usage_complete": True, "input_tokens": 100, "output_tokens": 10}
    assert estimated_cny(record, PEAK) == Decimal("0.00028")
    record["usage_complete"] = False
    assert estimated_cny(record, PEAK) is None


def test_budget_reservation_count_and_unknown_outcomes():
    reserve = reserve_cny(512)
    assert reserve * 4 < Decimal("20")
    allow_call({"calls": [], "accounted_upper_cny": "0"}, reserve)
    with pytest.raises(ValueError, match="budget"):
        allow_call({"calls": [], "accounted_upper_cny": "19"}, reserve)
    with pytest.raises(ValueError, match="Four-call"):
        allow_call({"calls": [{"state": "completed"}] * 4, "accounted_upper_cny": "0"}, reserve)
    with pytest.raises(ValueError, match="unknown"):
        allow_call({"calls": [{"state": "in_flight"}], "accounted_upper_cny": "0"}, reserve)


def test_suite_smoke_gate_and_maximum_four_calls(tmp_path, monkeypatch):
    from app.inference import deepseek_validation as suite
    calls = []

    async def mocked(prepared, retriever, config, max_tokens):
        calls.append(prepared["case_id"])
        assert config.thinking_mode == "disabled"
        assert config.retries == 0
        assert max_tokens in (256, 512)
        return {"technical_checks_passed": True, "error_code": None, "call_record": {
            "usage_complete": True, "input_tokens": 100, "output_tokens": 10, "latency_ms": 10}}

    monkeypatch.setattr(suite, "execute_case", mocked)
    config = ModelConfig(endpoint="https://api.deepseek.com/chat/completions", model="deepseek-flash", api_key="test-key")
    asyncio.run(run_phase(config, tmp_path, "smoke", False))
    with pytest.raises(ValueError, match="reviewed"):
        asyncio.run(run_phase(config, tmp_path, "cases", False))
    result = asyncio.run(run_phase(config, tmp_path, "cases", True))
    assert len(calls) == 4
    assert len(result["calls"]) == 4
    with pytest.raises(ValueError, match="attempted"):
        asyncio.run(run_phase(config, tmp_path, "cases", True))
    assert len(calls) == 4


def test_suite_stops_on_failed_smoke(tmp_path, monkeypatch):
    from app.inference import deepseek_validation as suite

    async def failure(*args, **kwargs):
        return {"technical_checks_passed": False, "error_code": "provider_timeout", "call_record": None}

    monkeypatch.setattr(suite, "execute_case", failure)
    config = ModelConfig(endpoint="https://api.deepseek.com/chat/completions", model="deepseek-flash", api_key="test-key")
    result = asyncio.run(run_phase(config, tmp_path, "smoke", False))
    assert len(result["calls"]) == 1
    assert Decimal(result["accounted_upper_cny"]) == reserve_cny(256)
    with pytest.raises(ValueError, match="reviewed"):
        asyncio.run(run_phase(config, tmp_path, "cases", True))


def test_invalid_cache_usage_is_rejected_without_guessing_cost():
    async def run():
        payload = {"choices": [{"message": {"content": "{}"}}], "usage": {
            "prompt_tokens": 100, "completion_tokens": 10,
            "prompt_cache_hit_tokens": 80, "prompt_cache_miss_tokens": 80}}
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(200, json=payload))) as client:
            from app.inference.manager import InferenceError
            with pytest.raises(InferenceError, match="invalid_provider_output"):
                await InferenceManager(CompatibleProvider(ModelConfig(retries=0), client)).generate("test")
    asyncio.run(run())
