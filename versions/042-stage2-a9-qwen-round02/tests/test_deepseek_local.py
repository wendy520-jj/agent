import asyncio
import json

import httpx
import pytest

from app.inference.local_investigation import LocalRecordingTransport, local_investigation_config
from app.inference.local_probe import BASE_URL, DEEPSEEK_ALIAS, MODEL_ALIAS
from app.investigation.report import DiagnosisDraft, report_prompt
from pydantic import ValidationError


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


def test_explicit_report_shape_does_not_relax_original_schema():
    catalogue = {"service": "neutral", "runbooks": [], "facts": []}
    original = report_prompt(catalogue)
    explicit = report_prompt(catalogue, explicit_shape=True)
    assert explicit.endswith(original)
    assert "不代表告警检测器识别错误率" in explicit
    assert "不要用DiagnosisDraft" in explicit and "$defs路径" in explicit
    body = {"summary": "仍缺证据", "facts": [], "conclusions": [{"conclusion_id": "gap",
        "kind": "limitation", "statement": "尚待调查", "evidence_ids": [], "citations": [], "gaps": ["尚待调查"]}]}
    DiagnosisDraft.model_validate(body)
    with pytest.raises(ValidationError):
        DiagnosisDraft.model_validate({"DiagnosisDraft": body})
    body["facts"] = [{"evidence_id": "example", "value": 1, "unit": "count", "metric": "db_connections"}]
    with pytest.raises(ValidationError):
        DiagnosisDraft.model_validate(body)
