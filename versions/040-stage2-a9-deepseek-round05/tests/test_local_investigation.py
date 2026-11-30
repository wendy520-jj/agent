import asyncio
import json

import httpx
import pytest

from app.inference.local_investigation import LocalRecordingTransport, local_investigation_config
from app.inference.local_probe import BASE_URL, MODEL_ALIAS


def test_local_recording_transport_keeps_bodies_and_caps_requests(tmp_path):
    async def run():
        recorder = LocalRecordingTransport(tmp_path / "calls.json", inner=httpx.MockTransport(
            lambda r: httpx.Response(200, json={"model": MODEL_ALIAS, "raw": "response"})))
        async with httpx.AsyncClient(transport=recorder, trust_env=False) as client:
            for _ in range(4):
                response = await client.post(BASE_URL + "/v1/chat/completions", json={
                    "model": MODEL_ALIAS, "max_tokens": 512, "messages": [{"role": "user", "content": "neutral"}]})
                assert response.status_code == 200
            with pytest.raises(httpx.TransportError):
                await client.post(BASE_URL + "/v1/chat/completions", json={"model": MODEL_ALIAS, "max_tokens": 512})
        stored = json.loads((tmp_path / "calls.json").read_text(encoding="utf-8"))
        assert len(stored) == 4
        assert stored[0]["request"]["messages"][0]["content"] == "neutral"
        assert json.loads(stored[0]["raw_response"])["raw"] == "response"
        assert all(c["latency_ms"] >= 0 for c in stored)
        assert "headers" not in stored[0]
    asyncio.run(run())


@pytest.mark.parametrize("mode", ["remote", "key", "wrong-model"])
def test_recording_transport_rejects_before_network(tmp_path, mode):
    def forbidden(request):
        pytest.fail("Transport must reject before sending")
    async def run():
        recorder = LocalRecordingTransport(tmp_path / "calls.json", inner=httpx.MockTransport(forbidden))
        async with httpx.AsyncClient(transport=recorder, trust_env=False) as client:
            with pytest.raises(httpx.TransportError):
                await client.post("https://example.com/chat/completions" if mode == "remote" else BASE_URL + "/v1/chat/completions",
                    headers={"Authorization": "Bearer test-secret"} if mode == "key" else {},
                    json={"model": "wrong" if mode == "wrong-model" else MODEL_ALIAS, "max_tokens": 512})
        assert recorder.calls == []
    asyncio.run(run())


def test_investigation_config_never_reads_remote_environment(monkeypatch):
    monkeypatch.setenv("AIOPS_LLM_ENDPOINT", "https://unwanted.example/chat/completions")
    monkeypatch.setenv("AIOPS_LLM_MODEL", "unwanted")
    monkeypatch.setenv("AIOPS_LLM_API_KEY", "unwanted-secret")
    config = local_investigation_config()
    assert config.endpoint == BASE_URL + "/v1/chat/completions"
    assert config.model == MODEL_ALIAS
    assert config.api_key.get_secret_value() == ""
    assert config.retries == 0
