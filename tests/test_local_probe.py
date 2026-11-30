import asyncio
import json

import httpx
import pytest

from app.inference.local_probe import BASE_URL, MODEL_ALIAS, LocalRuntime, local_config, require_local, run_probe, stream_probe
from app.inference.manager import ModelConfig


def sse(*payloads):
    return "".join("data: " + (p if isinstance(p, str) else json.dumps({"model": MODEL_ALIAS, **p}))
                   + "\n\n" for p in payloads)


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
        return httpx.Response(200, json={"model": MODEL_ALIAS, "choices": [{"message": {"content": "partial"}, "finish_reason": "length"}],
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


@pytest.mark.parametrize("reason", [None, "", "tool_calls", "content_filter", "unknown", "stop"])
def test_ordinary_requires_confirmed_stop(tmp_path, reason):
    async def handler(request):
        if request.method == "GET":
            return httpx.Response(200, json={"status": "ok"})
        if json.loads(request.content).get("stream"):
            return httpx.Response(200, text=sse(delta("ok", "stop"), "[DONE]"))
        return httpx.Response(200, json={"model": MODEL_ALIAS, "choices": [{
            "message": {"content": "partial"}, "finish_reason": reason}],
            "usage": {"prompt_tokens": 20, "completion_tokens": 1}})
    report = asyncio.run(run_probe(tmp_path / "finish", httpx.MockTransport(handler)))
    assert report["passed"] is (reason == "stop")
    ordinary = report["ordinary"]
    if reason != "stop":
        assert ordinary["status"] == "failed"
        assert ordinary["error_code"] == "completion_unconfirmed"
        assert ordinary["record"]["status"] == "failed"
        assert ordinary["raw_output"] == "partial"
        assert ordinary["finish_reason"] == reason


@pytest.mark.parametrize("tail", ["unexpected body", " ", ""], ids=["body", "whitespace-body", "usage-only"])
def test_stream_rejects_body_after_stop_but_allows_usage(tail):
    async def run():
        chunks = [delta("complete", "stop")]
        if tail:
            chunks.append(delta(tail))
        chunks += [{"choices": [], "usage": {"prompt_tokens": 20, "completion_tokens": 1}}, "[DONE]"]
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(
                200, text=sse(*chunks)))) as client:
            result = await stream_probe(client, local_config())
        assert result["status"] == ("failed" if tail else "succeeded")
        assert result["text"] == "complete"
        if tail:
            assert result["error_code"] == "stream_content_after_stop"
            assert tail in result["raw_lines"][-1]
        else:
            assert result["done"]
            assert result["usage"]["completion_tokens"] == 1
    asyncio.run(run())


@pytest.mark.parametrize("location", ["ordinary", "stream-late", "stream-usage"])
@pytest.mark.parametrize("returned_model", ["different-model", None], ids=["wrong-model", "missing-model"])
def test_response_model_alias_must_match(tmp_path, location, returned_model):
    calls = []
    async def handler(request):
        assert request.url.host == "127.0.0.1"
        assert "authorization" not in request.headers
        calls.append(request)
        if request.method == "GET":
            return httpx.Response(200, json={"status": "ok"})
        if json.loads(request.content).get("stream"):
            chunks = [delta("evidence"), delta(" done", "stop"),
                      {"choices": [], "usage": {"prompt_tokens": 20, "completion_tokens": 6}}]
            if location != "ordinary":
                chunks[1 if location == "stream-late" else 2]["model"] = returned_model
            return httpx.Response(200, text=sse(*chunks, "[DONE]"))
        return httpx.Response(200, json={"model": returned_model if location == "ordinary" else MODEL_ALIAS,
            "choices": [{"message": {"content": "evidence"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 20, "completion_tokens": 6}})
    report = asyncio.run(run_probe(tmp_path / "alias", httpx.MockTransport(handler)))
    failing = report["ordinary" if location == "ordinary" else "streaming"]
    assert failing["status"] == "failed"
    assert failing["error_code"] == "model_alias_mismatch"
    assert not report["passed"]
    assert len(calls) == 3
    if location == "ordinary":
        assert json.loads(failing["raw_response"])["model"] == returned_model
        assert failing["record"]["status"] == "failed"
    else:
        assert any(json.loads(line[6:]).get("model") == returned_model for line in failing["raw_lines"]
                   if line.startswith("data: ") and line != "data: [DONE]")


def test_stream_length_cannot_be_overwritten_by_later_stop(tmp_path):
    async def handler(request):
        assert request.url.host == "127.0.0.1"
        assert "authorization" not in request.headers
        if request.method == "GET":
            return httpx.Response(200, json={"status": "ok"})
        if json.loads(request.content).get("stream"):
            return httpx.Response(200, text=sse(delta("partial", "length"), delta("", "stop"),
                {"choices": [], "usage": {"prompt_tokens": 20, "completion_tokens": 96}}, "[DONE]"))
        return httpx.Response(200, json={"model": MODEL_ALIAS, "choices": [{
            "message": {"content": "ok"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 20, "completion_tokens": 1}})
    report = asyncio.run(run_probe(tmp_path / "truncated", httpx.MockTransport(handler)))
    assert not report["passed"]
    stream = report["streaming"]
    assert stream["status"] == "failed"
    assert stream["error_code"] == "truncated_output"
    assert stream["finish_reason"] == "length"
    assert stream["finish_reasons"] == ["length", "stop"]
    assert stream["text"] == "partial"
    assert stream["usage"]["completion_tokens"] == 96
    assert stream["done"]
    assert '"finish_reason": "stop"' in "\n".join(stream["raw_lines"])
