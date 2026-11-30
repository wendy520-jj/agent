import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path

import httpx
import pytest

from app.inference.manager import ModelConfig
from app.inference.smoke import execute_case, prepare_case
from app.rag.retrieval import RunbookRetriever


@pytest.mark.parametrize("mode,expected", [
    ("valid", None), ("bad_json", "invalid_model_output"),
    ("missing", "missing_citation"), ("wrong_quote", "invalid_citation"),
    ("overloaded", "provider_http_503"),
])
def test_smoke_checks_use_mock_and_preserve_debug_evidence(mode, expected):
    retriever = RunbookRetriever.from_directory()
    case = prepare_case(retriever)
    calls = []

    def reply(request):
        calls.append(request)
        assert json.loads(request.content)["max_tokens"] == 256
        if mode == "overloaded":
            return httpx.Response(503)
        hit = case["evidence"]["runbooks"][0]
        payload = {"observations": ["订单错误率升高"], "missing_evidence": ["缺少依赖调用链"],
                   "citations": [] if mode == "missing" else [{
                       "source_id": hit["source_id"],
                       "quote": "不存在的引用" if mode == "wrong_quote" else hit["text"][:20],
                   }]}
        text = "invalid JSON" if mode == "bad_json" else json.dumps(payload, ensure_ascii=False)
        return httpx.Response(200, json={
            "model": "test-model-version",
            "choices": [{"message": {"content": text}}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 80},
        })

    report = asyncio.run(execute_case(case, retriever, ModelConfig(retries=2),
                                     transport=httpx.MockTransport(reply)))
    assert len(calls) == 1
    assert report["error_code"] == expected
    assert report["technical_checks_passed"] == (expected is None)
    assert report["diagnosis_quality"] == "pending_manual_review"
    assert "api_key" not in report["config"]
    assert report["config"]["retries"] == 0
    assert report["call_record"]["attempts"] == 1
    assert report["call_record"]["latency_ms"] > 0
    if mode != "overloaded":
        assert report["call_record"]["provider_model"] == "test-model-version"
    if mode == "bad_json":
        assert report["raw_output"] == "invalid JSON"
        assert report["call_record"]["input_tokens"] == 100


def test_prepare_cli_does_not_call_configured_unavailable_endpoint(tmp_path):
    report_path = tmp_path / "prepared.json"
    environment = dict(os.environ, AIOPS_LLM_ENDPOINT="http://127.0.0.1:1/v1/chat/completions")
    command = [sys.executable, "-B", "-m", "app.inference.smoke", "--output", str(report_path)]
    result = subprocess.run(command, capture_output=True, text=True, env=environment,
                            cwd=Path(__file__).resolve().parents[1], timeout=15)
    assert result.returncode == 0, result.stderr
    saved = report_path.read_bytes()
    report = json.loads(saved)
    assert report["executed"] is False
    assert report["status"] == "prepared_only"
    assert report["evidence"]["runbooks"]
    repeated = subprocess.run(command, capture_output=True, text=True, env=environment,
                              cwd=Path(__file__).resolve().parents[1], timeout=15)
    assert repeated.returncode != 0
    assert report_path.read_bytes() == saved
