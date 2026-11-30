import asyncio
import json

import httpx
import pytest

from app.inference.local_probe import BASE_URL, LocalRuntime, local_config, require_local, run_probe, stream_probe
from app.inference.manager import ModelConfig


def sse(*payloads):
    return "".join("data: " + (p if isinstance(p, str) else json.dumps(p)) + "\n\n" for p in payloads)


def delta(text=None, finish=None):
    return {"choices": [{"delta": {"content": text}, "finish_reason": finish}]}


def test_fixed_cpu_command_and_environment_independence(monkeypatch, tmp_path):
    monkeypatch.setenv("AIOPS_LLM_ENDPOINT", "https://unwanted.example/v1/chat/completions")
    monkeypatch.setenv("AIOPS_LLM_API_KEY", "unwanted-secret")
    config = local_config()
    require_local(config)
    assert config.endpoint == BASE_URL + "/v1/chat/completions"
    assert config.api_key.get_secret_value() == ""
    command = LocalRuntime().command(tmp_path / "server.exe", tmp_path / "model.gguf")
    assert command[command.index("--host") + 1] == "127.0.0.1"
    assert command[command.index("--n-gpu-layers") + 1] == "0"
    assert command[command.index("--parallel") + 1] == "1"


@pytest.mark.parametrize("updates", [{"endpoint": "https://example.com/v1/chat/completions"},
                                     {"api_key": "test-secret"}, {"retries": 1}])
def test_remote_credentials_and_retries_refused(updates):
    values = local_config().model_dump()
    values.update(updates)
    with pytest.raises(ValueError):
        require_local(ModelConfig(**values))


def test_stream_first_text_and_actual_usage():
    async def run():
        async def handler(request):
            assert "authorization" not in request.headers
            assert json.loads(request.content)["stream_options"] == {"include_usage": True}
            return httpx.Response(200, text=sse(delta(""), delta("观测"), delta("事实", "stop"),
                {"choices": [], "usage": {"prompt_tokens": 13, "completion_tokens": 4}}, "[DONE]"))
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            result = await stream_probe(client, local_config())
        assert result["status"] == "succeeded"
        assert result["text"] == "观测事实"
        assert result["usage"]["completion_tokens"] == 4
        assert 0 <= result["first_text_ms"] <= result["latency_ms"]
    asyncio.run(run())


@pytest.mark.parametrize("body", [sse(delta("partial")), sse(delta("partial", "length"), "[DONE]"),
    sse(delta("", "stop"), "[DONE]"), 'data: {broken}\n\n', sse({"error": "failed"}),
    sse(delta(123), "[DONE]"), sse({"choices": "bad"}), sse({"choices": [None]}),
    sse(delta("x" * 66000, "stop"), "[DONE]")], ids=["no-done", "truncated", "empty", "bad-json",
        "error-event", "non-text", "bad-choices", "null-choice", "oversize"])
def test_invalid_incomplete_and_truncated_streams_fail(body):
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200, text=body))) as client:
            result = await stream_probe(client, local_config())
        assert result["status"] == "failed"
        assert result["error_code"] is not None
    asyncio.run(run())


def test_missing_usage_is_unknown():
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(
                200, text=sse(delta("text", "stop"), "[DONE]")))) as client:
            result = await stream_probe(client, local_config())
        assert result["status"] == "succeeded"
        assert result["usage"] is None
    asyncio.run(run())


def test_stream_total_deadline_and_partial_text_preserved():
    class SlowStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield sse(delta("partial")).encode()
            await asyncio.sleep(1)

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(
                200, stream=SlowStream()))) as client:
            config = local_config().model_copy(update={"total_timeout": 0.02})
            result = await stream_probe(client, config)
        assert result["status"] == "failed"
        assert result["error_code"] == "stream_total_timeout"
        assert result["text"] == "partial"
        assert not result["done"]
    asyncio.run(run())


def test_probe_uses_manager_keeps_raw_and_refuses_overwrite(tmp_path, monkeypatch):
    monkeypatch.setenv("AIOPS_LLM_API_KEY", "unwanted-secret")
    calls = []
    async def handler(request):
        assert "authorization" not in request.headers
        assert request.url.host == "127.0.0.1"
        calls.append(request)
        if request.method == "GET":
            return httpx.Response(200, json={"status": "ok"})
        if json.loads(request.content).get("stream"):
            return httpx.Response(200, text=sse(delta("还需证据。", "stop"), "[DONE]"))
        return httpx.Response(200, json={"model": "aiops-local-qwen05", "choices": [{
            "message": {"content": "还需证据。"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 20, "completion_tokens": 6}})
    output = tmp_path / "run"
    report = asyncio.run(run_probe(output, httpx.MockTransport(handler)))
    assert report["passed"]
    assert report["ordinary"]["result"]["record"]["status"] == "succeeded"
    assert report["ordinary"]["result"]["record"]["estimated_cost_usd"] == 0
    assert json.loads(report["ordinary"]["raw_response"])["choices"][0]["message"]["content"] == "还需证据。"
    assert len(calls) == 3
    before = (output / "probe.json").read_bytes()
    assert b"unwanted-secret" not in before
    with pytest.raises(FileExistsError):
        asyncio.run(run_probe(output, httpx.MockTransport(handler)))
    assert before == (output / "probe.json").read_bytes()


def test_probe_keeps_failed_manager_result(tmp_path):
    async def handler(request):
        if request.method == "GET":
            return httpx.Response(200, json={"status": "ok"})
        if json.loads(request.content).get("stream"):
            return httpx.Response(200, text=sse(delta("ok", "stop"), "[DONE]"))
        return httpx.Response(200, json={"choices": [{"message": {"content": "partial"}, "finish_reason": "length"}],
            "usage": {"prompt_tokens": 20, "completion_tokens": 96}})
    report = asyncio.run(run_probe(tmp_path / "failed", httpx.MockTransport(handler)))
    assert not report["passed"]
    assert report["ordinary"]["error_code"] == "truncated_output"
    assert report["ordinary"]["raw_output"] == "partial"
    assert report["ordinary"]["record"]["output_tokens"] == 96


def test_unavailable_service_writes_failure_report(tmp_path):
    report = asyncio.run(run_probe(tmp_path / "unavailable", httpx.MockTransport(
        lambda r: httpx.Response(503, json={"status": "loading model"})) ))
    assert not report["passed"]
    assert report["error_code"] == "local_service_unavailable"
    assert "streaming" not in report
