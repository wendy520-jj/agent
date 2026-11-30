import asyncio
import json

import httpx
import pytest

from app.inference.local_investigation import LocalRecordingTransport, local_investigation_config
from app.inference.local_probe import BASE_URL, DEEPSEEK_ALIAS, MODEL_ALIAS


def test_explicit_deepseek_profile_preserves_budget_and_default(monkeypatch):
    monkeypatch.setenv("AIOPS_LLM_MODEL", "remote")
    original = local_investigation_config()
    new = local_investigation_config(model=DEEPSEEK_ALIAS)
    assert original.model == MODEL_ALIAS and new.model == DEEPSEEK_ALIAS
    assert new.model_dump(exclude={"model"}) == original.model_dump(exclude={"model"})
    assert new.api_key.get_secret_value() == ""
    with pytest.raises(ValueError):
        local_investigation_config(model="arbitrary")


def test_deepseek_recording_rejects_wrong_alias_and_remote_or_key(tmp_path):
    async def run():
        recorder = LocalRecordingTransport(tmp_path / "calls.json", model=DEEPSEEK_ALIAS,
            inner=httpx.MockTransport(lambda r: httpx.Response(200, json={"model": DEEPSEEK_ALIAS})))
        async with httpx.AsyncClient(transport=recorder, trust_env=False) as client:
            for url, alias, headers in [(BASE_URL, MODEL_ALIAS, {}), ("https://example.com", DEEPSEEK_ALIAS, {}),
                    (BASE_URL, DEEPSEEK_ALIAS, {"Authorization": "Bearer synthetic-test"})]:
                with pytest.raises(httpx.TransportError):
                    await client.post(url + "/v1/chat/completions", json={"model": alias, "max_tokens": 512}, headers=headers)
            assert recorder.calls == []
            response = await client.post(BASE_URL + "/v1/chat/completions", json={"model": DEEPSEEK_ALIAS, "max_tokens": 512})
            assert response.status_code == 200
        assert len(json.loads((tmp_path / "calls.json").read_text())) == 1
    asyncio.run(run())
