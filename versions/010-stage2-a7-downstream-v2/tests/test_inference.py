import asyncio
import json
import logging
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.inference.manager import CompatibleProvider, InferenceError, InferenceManager, ModelConfig, ModelSummary
from app.main import create_app
from app.monitor.incidents import IncidentService
from app.monitor.simulator import MetricSample
from app.persistence.database import initialize_database
from app.tasks.service import TaskService
from app.worker import Worker


def response(text=None, usage=True, reason="stop"):
    payload = {"choices": [{"message": {"content": text if text is not None else json.dumps({
        "observations": ["Error rate elevated"], "missing_evidence": ["No downstream trace evidence"]
    })}, "finish_reason": reason}]}
    if usage:
        payload["usage"] = {"prompt_tokens": 200, "completion_tokens": 100}
    return httpx.Response(200, json=payload)


def call_records(caplog):
    return [json.loads(r.message.removeprefix("llm_call ")) for r in caplog.records
            if r.message.startswith("llm_call ")]


def test_success_usage_cost_and_redacted_log(caplog):
    caplog.set_level(logging.INFO)
    config = ModelConfig(api_key="test-secret", input_usd_per_million=1, output_usd_per_million=2)

    async def handler(request):
        assert request.headers["Authorization"] == "Bearer test-secret"
        assert json.loads(request.content)["model"] == config.model
        return response()

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            manager = InferenceManager(CompatibleProvider(config, client))
            result = await manager.generate("private-prompt", output_model=ModelSummary)
            assert result.parsed["observations"] == ["Error rate elevated"]
            assert result.record.estimated_cost_usd == pytest.approx(0.0004)
            assert result.record.latency_ms > 0
            assert result.record.attempts == 1
            assert result.record.usage_complete

    asyncio.run(run())
    records = call_records(caplog)
    assert records[-1]["status"] == "succeeded"
    assert records[-1]["input_tokens"] == 200
    assert "test-secret" not in caplog.text
    assert "private-prompt" not in caplog.text


def test_transient_retry_is_bounded_and_cost_is_incomplete(caplog):
    caplog.set_level(logging.INFO)
    calls = []

    async def handler(request):
        calls.append(request)
        return httpx.Response(503) if len(calls) == 1 else response()

    async def run():
        config = ModelConfig(backoff=0, input_usd_per_million=1, output_usd_per_million=1)
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            result = await InferenceManager(CompatibleProvider(config, client)).generate("test")
        assert result.record.attempts == 2
        assert result.record.input_tokens == 200
        assert not result.record.usage_complete
        assert result.record.estimated_cost_usd is None

    asyncio.run(run())
    assert len(calls) == 2


@pytest.mark.parametrize("mode,code,expected_calls", [
    ("unauthorized", "provider_http_401", 1),
    ("overloaded", "provider_http_429", 2),
    ("malformed_provider", "invalid_provider_output", 1),
    ("bad_json", "invalid_model_output", 1),
    ("bad_schema", "invalid_model_output", 1),
    ("truncated", "truncated_output", 1),
    ("timeout", "provider_timeout", 2),
])
def test_failure_classification_and_finite_retry(mode, code, expected_calls, caplog):
    caplog.set_level(logging.INFO)
    calls = []

    async def handler(request):
        calls.append(request)
        if mode == "unauthorized":
            return httpx.Response(401, text="sensitive-provider-error")
        if mode == "overloaded":
            return httpx.Response(429)
        if mode == "malformed_provider":
            return httpx.Response(200, json={"choices": []})
        if mode == "bad_json":
            return response("not JSON")
        if mode == "bad_schema":
            return response('{"wrong_field": 1}')
        if mode == "truncated":
            return response(reason="length")
        await asyncio.sleep(1)
        return response()

    async def run():
        config = ModelConfig(attempt_timeout=0.01, total_timeout=0.5, backoff=0)
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            with pytest.raises(InferenceError) as failure:
                await InferenceManager(CompatibleProvider(config, client)).generate("test", output_model=ModelSummary)
            assert failure.value.code == code
            assert failure.value.request_id

    asyncio.run(run())
    assert len(calls) == expected_calls
    record = call_records(caplog)[-1]
    assert record["error_code"] == code
    assert "sensitive-provider-error" not in caplog.text


def test_missing_usage_is_unknown(caplog):
    async def run():
        config = ModelConfig(input_usd_per_million=0, output_usd_per_million=0)
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: response(usage=False))) as client:
            result = await InferenceManager(CompatibleProvider(config, client)).generate("test")
            assert result.record.input_tokens is None
            assert result.record.estimated_cost_usd is None
            assert not result.record.usage_complete
    asyncio.run(run())


def test_concurrency_queue_timeout_releases_slot(caplog):
    caplog.set_level(logging.INFO)

    async def run():
        active = 0
        peak = 0
        started = asyncio.Event()
        release = asyncio.Event()

        async def handler(_):
            nonlocal active, peak
            active += 1
            peak = max(active, peak)
            started.set()
            try:
                await release.wait()
                return response()
            finally:
                active -= 1

        config = ModelConfig(concurrency=1, total_timeout=0.06, attempt_timeout=1, retries=0)
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            manager = InferenceManager(CompatibleProvider(config, client))
            first = asyncio.create_task(manager.generate("first"))
            await started.wait()
            second = asyncio.create_task(manager.generate("second"))
            results = await asyncio.gather(first, second, return_exceptions=True)
            assert all(isinstance(item, InferenceError) and item.code == "total_timeout" for item in results)
            release.set()
            assert (await manager.generate("after timeout")).record.status == "succeeded"
        assert peak == 1
        assert active == 0

    asyncio.run(run())
    assert len(call_records(caplog)) == 3


def test_total_timeout_includes_retry_backoff(caplog):
    caplog.set_level(logging.INFO)

    async def run():
        config = ModelConfig(total_timeout=0.02, backoff=1)
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(503))) as client:
            with pytest.raises(InferenceError, match="total_timeout"):
                await InferenceManager(CompatibleProvider(config, client)).generate("test")
    asyncio.run(run())
    assert call_records(caplog)[-1]["attempts"] == 1


@pytest.mark.parametrize("kwargs", [
    {"total_timeout": 0}, {"attempt_timeout": float("inf")}, {"concurrency": 0},
    {"retries": 3}, {"endpoint": "file:///tmp/model"},
    {"endpoint": "https://example.test/?api_key=secret"},
])
def test_invalid_configuration(kwargs):
    with pytest.raises(ValidationError):
        ModelConfig(**kwargs)


def test_inference_api_with_mock_provider(tmp_path):
    transport = httpx.MockTransport(lambda _: response())
    with TestClient(create_app(tmp_path / "api.sqlite3", model_transport=transport)) as client:
        result = client.post("/api/v1/inference/summary", json={"prompt": "Summarize evidence"})
        assert result.status_code == 200
        assert result.json()["record"]["status"] == "succeeded"
        assert client.post("/api/v1/inference/summary", json={"prompt": " "}).status_code == 422
    with TestClient(create_app(tmp_path / "bad.sqlite3", model_transport=httpx.MockTransport(
        lambda _: httpx.Response(401)
    ))) as client:
        error = client.post("/api/v1/inference/summary", json={"prompt": "test"})
        assert error.status_code == 502
        assert error.json()["detail"]["request_id"]


def make_task(path):
    initialize_database(path)
    incidents = IncidentService(path)
    start = datetime(2026, 1, 1, tzinfo=UTC)
    incidents.process_sample(MetricSample("orders", "error_rate", 0.1, start))
    incident = incidents.process_sample(MetricSample("orders", "error_rate", 0.2,
                                                  start + timedelta(seconds=1))).incident
    tasks = TaskService(path)
    return tasks, tasks.enqueue(incident["id"])


def test_worker_model_summary_is_saved_and_finishes_within_lease(tmp_path):
    tasks, task = make_task(tmp_path / "summary.sqlite3")
    worker = Worker(tasks, model_config=ModelConfig(), lease_seconds=45,
                    model_transport=httpx.MockTransport(lambda _: response()))
    assert worker.run_once()
    result = tasks.get(task["id"])
    assert result["status"] == "succeeded"
    assert result["attempt"] == 1
    assert result["result"]["kind"] == "model_evidence_summary"
    assert result["result"]["model_call"]["task_id"] == task["id"]
    assert result["result"]["model_call"]["input_tokens"] == 200
    assert result["result"]["tool_calls"][1]["status"] == "success"
    assert result["result"]["citation_checks"] == []


def test_worker_model_timeout_does_not_multiply_retries(tmp_path):
    tasks, task = make_task(tmp_path / "timeout.sqlite3")

    async def slow(_):
        await asyncio.sleep(1)
        return response()

    worker = Worker(tasks, model_config=ModelConfig(attempt_timeout=0.01, total_timeout=0.1, backoff=0),
                    lease_seconds=45, model_transport=httpx.MockTransport(slow))
    worker.run_once()
    result = tasks.get(task["id"])
    assert result["status"] == "failed"
    assert result["error_code"] == "provider_timeout"
    assert result["attempt"] == 1
    assert not worker.run_once()


def test_worker_rejects_incompatible_lease_budget(tmp_path):
    tasks, _ = make_task(tmp_path / "budget.sqlite3")
    with pytest.raises(ValueError, match="margin"):
        Worker(tasks, model_config=ModelConfig(), lease_seconds=30)
    with pytest.raises(ValueError, match="Reserve time"):
        Worker(tasks, model_config=ModelConfig(total_timeout=18), lease_seconds=45)


def test_cancelled_model_call_releases_concurrency_slot(caplog):
    caplog.set_level(logging.INFO)

    async def run():
        started, release = asyncio.Event(), asyncio.Event()

        async def handler(_):
            started.set()
            await release.wait()
            return response()

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            manager = InferenceManager(CompatibleProvider(ModelConfig(), client))
            task = asyncio.create_task(manager.generate("cancel me"))
            await started.wait()
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            release.set()
            assert (await manager.generate("after cancellation")).record.status == "succeeded"
    asyncio.run(run())
    assert call_records(caplog)[0]["status"] == "cancelled"


@pytest.mark.parametrize("elapsed,expected_status", [(10, "succeeded"), (46, "running")])
def test_worker_lease_survives_bounded_call_and_rejects_expired_result(tmp_path, elapsed, expected_status):
    base_tasks, task = make_task(tmp_path / "lease.sqlite3")
    clock = [datetime.now(UTC) + timedelta(seconds=1)]
    tasks = TaskService(base_tasks.database_path, clock=lambda: clock[0])

    async def handler(_):
        # Simulate elapsed wall time without waiting for a real 45s lease.
        clock[0] += timedelta(seconds=elapsed)
        return response()

    worker = Worker(tasks, model_config=ModelConfig(), lease_seconds=45,
                    model_transport=httpx.MockTransport(handler))
    worker.run_once()
    result = tasks.get(task["id"])
    assert result["status"] == expected_status
    if elapsed == 46:
        assert result["result"] is None


def test_whole_model_handler_times_out_before_lease(tmp_path):
    import time

    tasks, task = make_task(tmp_path / "handler-budget.sqlite3")
    worker = Worker(tasks, model_config=ModelConfig(total_timeout=0.005),
                    handler_budget=4.01, lease_seconds=30,
                    model_transport=httpx.MockTransport(lambda _: response()))
    original = worker.collect_evidence

    def slow_read(claim):
        time.sleep(4.05)
        return original(claim)

    worker.collect_evidence = slow_read
    worker.run_once()
    result = tasks.get(task["id"])
    assert result["status"] == "failed"
    assert result["error_code"] == "handler_timeout"
    assert result["attempt"] == 1
