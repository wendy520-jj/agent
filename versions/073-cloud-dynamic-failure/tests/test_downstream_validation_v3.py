import asyncio
import hashlib
import json
from pathlib import Path
from shutil import copytree

import httpx
import pytest
from pydantic import ValidationError

from app.inference.downstream_validation_v3 import OUTPUT_LIMIT, complete_length_example, preflight, run_once
from app.inference.manager import CompatibleProvider, InferenceManager, ModelConfig


ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def source(tmp_path):
    root = tmp_path / "source"
    for name in ("a7-deepseek-20261129", "a7-downstream-revision-v2", "a7-v3-evidence-contract"):
        copytree(ROOT / "reports" / name, root / "reports" / name)
    return root


def test_length_budget_checks_include_v2_extension_without_model_request(source):
    plan = preflight(source)
    assert OUTPUT_LIMIT > 1024
    assert plan["token_estimate"]["buffered_target"] <= OUTPUT_LIMIT
    assert plan["budget"]["previous_peak_upper_cny"] == "0.014724"
    assert plan["budget"]["reserved_cumulative_cny"] == "2.144644"
    assert plan["token_estimate"]["actual_usage_authoritative"]


@pytest.mark.parametrize("mode", ["stop", "length", "bad_json", "timeout", "no_usage", "aborted"])
def test_one_request_retains_raw_and_classifies_truncation_separately(source, tmp_path, mode):
    plan = preflight(source)
    payload = complete_length_example(plan["evidence"])
    raw = json.dumps(payload, ensure_ascii=False) if mode not in ("length", "bad_json") else '{"observed_facts":['
    calls = []
    before = {p: p.read_bytes() for p in (source / "reports").rglob("*") if p.is_file()}

    def response(request):
        calls.append(request)
        body = json.loads(request.content)
        assert body["max_tokens"] == OUTPUT_LIMIT
        assert body["thinking"] == {"type": "disabled"}
        assert body["response_format"] == {"type": "json_object"}
        if mode == "timeout":
            raise httpx.ReadTimeout("controlled timeout")
        data = {"model": "deepseek-flash", "choices": [{"message": {"content": raw},
                 "finish_reason": mode if mode in ("length", "aborted") else "stop"}]}
        if mode != "no_usage":
            data["usage"] = {"prompt_tokens": 3000, "completion_tokens": 1000}
        return httpx.Response(200, json=data)

    config = ModelConfig(endpoint="https://api.deepseek.com/chat/completions", model="deepseek-flash", api_key="mock-only-key")
    directory = tmp_path / "once"
    report = asyncio.run(run_once(config, source, directory, httpx.MockTransport(response)))
    assert len(calls) == 1
    assert {p: p.read_bytes() for p in before} == before
    expected = {"stop": None, "length": "truncated_output", "bad_json": "invalid_model_output",
                "timeout": "provider_timeout", "no_usage": None, "aborted": "unconfirmed_completion"}
    assert report["error_code"] == expected[mode]
    if mode != "timeout":
        assert report["raw_output"] == raw
        assert (directory / "response-raw.txt").read_bytes() == raw.encode()
    if mode in ("length", "aborted"):
        assert report["assessment"] is None  # Not a malformed-schema diagnosis.
    elif mode == "stop":
        assert report["assessment"]["structure"]["passed"]
        assert report["assessment"]["integrity_passed"]
        assert not report["assessment"]["overall_passed"]  # Semantic review still pending.
    ledger = json.loads((directory / "ledger-v3.json").read_text())
    assert ledger["state"] == ("usage_unknown_stop" if mode in ("timeout", "no_usage") else "completed")
    assert "mock-only-key" not in (directory / "request-response-v3.json").read_text(encoding="utf-8")
    with pytest.raises(FileExistsError):
        asyncio.run(run_once(config, source, directory, httpx.MockTransport(response)))
    assert len(calls) == 1


def test_budget_exhaustion_fails_before_directory_or_request(source, tmp_path):
    base_path = source / "reports/a7-deepseek-20261129/ledger.json"
    prior_path = source / "reports/a7-downstream-revision-v2/ledger-v2.json"
    base = json.loads(base_path.read_text()); base["accounted_upper_cny"] = "18"
    base_path.write_text(json.dumps(base))
    prior = json.loads(prior_path.read_text())
    prior.update(parent_ledger_sha256=hashlib.sha256(base_path.read_bytes()).hexdigest(), accounted_upper_cny="18.004906")
    prior_path.write_text(json.dumps(prior))
    with pytest.raises(ValueError, match="20 CNY"):
        preflight(source)


def test_default_cap_stays_small_and_explicit_limit_is_validated():
    assert ModelConfig().max_output_tokens_limit == 1024
    with pytest.raises(ValidationError):
        ModelConfig(max_output_tokens_limit=8193)
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: pytest.fail("Must not send"))) as client:
            manager = InferenceManager(CompatibleProvider(ModelConfig(), client))
            with pytest.raises(ValueError, match="output limit"):
                await manager.generate("test", max_tokens=4096)
    asyncio.run(run())


def test_saved_real_response_separates_structure_facts_and_failed_semantics():
    directory = ROOT / "reports/a7-v3-real-validation"
    report_path = directory / "request-response-v3.json"
    raw_path = directory / "response-raw.txt"
    raw_before, report_before = raw_path.read_bytes(), report_path.read_bytes()
    report = json.loads(report_before)
    review = json.loads((directory / "manual-review-v3.json").read_text(encoding="utf-8"))
    scored = json.loads((directory / "reviewed-assessment-v3.json").read_text(encoding="utf-8"))
    assert report["finish_reason"] == "stop"
    assert report["call_record"]["attempts"] == 1
    assert report["call_record"]["output_tokens"] > 1024
    assert report["assessment"]["structure"]["passed"]
    assert report["assessment"]["content_checks"]["fact_accuracy_passed"]
    assert report["assessment"]["content_checks"]["fact_coverage_complete"]
    assert all(c["valid"] for c in report["assessment"]["content_checks"]["global_citation_checks"])
    assert not review["citation_semantics"][1]["applicable"]
    assert not review["conclusions"]["C2"]["supported"]
    assert not scored["overall_passed"]
    assert review["raw_output_sha256"] == hashlib.sha256(raw_before).hexdigest()
    assert review["original_request_response_sha256"] == hashlib.sha256(report_before).hexdigest()
    assert raw_path.read_bytes() == raw_before
    assert report_path.read_bytes() == report_before
