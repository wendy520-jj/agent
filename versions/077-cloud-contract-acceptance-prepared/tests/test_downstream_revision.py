import asyncio
import hashlib
import json
from copy import deepcopy
from pathlib import Path
from shutil import copytree

import httpx
import pytest
from pydantic import ValidationError

from app.inference.downstream_revision import Diagnosis, METRIC_VALUES, assess, prepare, run_revision
from app.inference.manager import ModelConfig
from app.inference.downstream_scoring_v3 import frozen_retriever


PARENT = Path(__file__).resolve().parents[1] / "reports/a7-deepseek-20261129"


def payload():
    return {
        "observed_facts": [{"evidence_id": key, "value": value} for key, value in METRIC_VALUES.items()],
        "candidate_causes": [{"cause": "下游超时", "status": "candidate", "supporting_evidence_ids": [
            "supplementary_fixture_observations.dependency_span_latency_ms",
            "supplementary_fixture_observations.dependency_timeout_count"]}],
        "missing_confirmation_evidence": ["dependency internals", "full trace"],
        "diagnosis_summary": "已有依赖耗时和超时次数，支持下游超时候选，仍缺完整因果链。",
        "citations": [{"source_id": "orders-downstream#checks", "quote": "检查故障时间窗内的依赖调用耗时"}],
    }


def test_rubric_keeps_numeric_accuracy_separate_from_wording():
    data = payload()
    data["diagnosis_summary"] = "完全没有任何下游观测证据。"
    scores = assess(Diagnosis.model_validate(data))
    assert scores["numeric_accuracy"]["passed"]
    assert scores["diagnostic_wording_consistency"]["passed"] is None
    assert scores["diagnostic_wording_consistency"]["review"] == "pending_manual_review"
    # A structured check must not turn a contradictory free-text claim green.
    assert scores["citation_semantics"]["passed"] is None


def test_wrong_metric_fails_even_if_diagnosis_sounds_reasonable():
    data = payload()
    data["observed_facts"][0]["value"] = 18  # Ratio 0.18 must not become numeric 18.
    scores = assess(Diagnosis.model_validate(data))
    assert not scores["numeric_accuracy"]["passed"]
    assert scores["numeric_accuracy"]["correct"] == 4


def test_coverage_is_separate_from_correctness_and_duplicates_fail():
    data = payload()
    data["observed_facts"].pop(2)
    scores = assess(Diagnosis.model_validate(data))
    assert scores["numeric_accuracy"]["passed"]
    assert not scores["numeric_accuracy"]["coverage_complete"]
    data = payload()
    data["observed_facts"][1] = deepcopy(data["observed_facts"][0])
    assert not assess(Diagnosis.model_validate(data))["numeric_accuracy"]["passed"]


def test_calling_observed_evidence_missing_fails_structured_consistency():
    data = payload()
    data["missing_confirmation_evidence"].append(
        "supplementary_fixture_observations.dependency_timeout_count")
    scores = assess(Diagnosis.model_validate(data))
    assert scores["numeric_accuracy"]["passed"]
    assert not scores["structured_evidence_consistency"]["passed"]


def test_unknown_support_and_confirmed_cause_are_rejected():
    data = payload()
    data["candidate_causes"][0]["supporting_evidence_ids"] = ["invented.field"]
    assert not assess(Diagnosis.model_validate(data))["structured_evidence_consistency"]["passed"]
    data["candidate_causes"][0]["status"] = "confirmed"
    with pytest.raises(ValidationError):
        Diagnosis.model_validate(data)


@pytest.mark.parametrize("value", ["0.18", "1500 ms", True])
def test_numeric_field_contract_is_not_relaxed_for_model_output(value):
    data = payload()
    data["observed_facts"][0]["value"] = value
    with pytest.raises(ValidationError):
        Diagnosis.model_validate(data)


def test_prompt_preserves_all_original_evidence_without_labeling_it_missing():
    original = json.loads((PARENT / "downstream-timeout.json").read_text(encoding="utf-8"))
    new = prepare(original)
    assert new["evidence"] == original["evidence"]
    assert json.loads(new["prompt"].split("证据：", 1)[1]) == original["evidence"]
    assert 'missing_evidence":["缺少直接证据"]' not in new["prompt"]


@pytest.mark.parametrize("mode", ["valid", "bad_json", "wrong_quote", "timeout"])
def test_one_request_budget_and_history_preservation(tmp_path, mode, monkeypatch):
    parent, directory = tmp_path / "parent", tmp_path / "revision"
    copytree(PARENT, parent)
    before = {p.name: p.read_bytes() for p in parent.iterdir() if p.is_file()}
    # This test replays v2: bind it to the source revision that v2 actually saw.
    # Current-corpus revision mismatch remains a failure in separate v3 tests.
    historical = frozen_retriever(json.loads(before["downstream-timeout.json"])["evidence"])
    monkeypatch.setattr("app.inference.downstream_revision.RunbookRetriever.from_directory", lambda: historical)
    calls = []

    def reply(request):
        calls.append(request)
        body = json.loads(request.content)
        assert body["max_tokens"] == 768
        assert body["thinking"] == {"type": "disabled"}
        if mode == "timeout":
            raise httpx.ReadTimeout("fixture timeout")
        data = payload()
        if mode == "wrong_quote":
            data["citations"][0]["quote"] = "不存在的引文"
        text = "bad JSON" if mode == "bad_json" else json.dumps(data, ensure_ascii=False)
        return httpx.Response(200, json={"choices": [{"message": {"content": text}}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 200}})

    config = ModelConfig(endpoint="https://api.deepseek.com/chat/completions", model="deepseek-flash", api_key="test-key")
    transport = httpx.MockTransport(reply)
    report = asyncio.run(run_revision(config, parent, directory, transport))
    assert len(calls) == 1
    assert {p.name: p.read_bytes() for p in parent.iterdir() if p.is_file()} == before
    ledger = json.loads((directory / "ledger-v2.json").read_text(encoding="utf-8"))
    assert ledger["previous_accounted_upper_cny"] == "0.009818"
    assert ledger["parent_ledger_sha256"] == hashlib.sha256(before["ledger.json"]).hexdigest()
    assert report["error_code"] == {"valid": None, "bad_json": "invalid_model_output",
                                     "wrong_quote": "invalid_citation", "timeout": "provider_timeout"}[mode]
    assert "test-key" not in (directory / "request-response-v2.json").read_text(encoding="utf-8")
    with pytest.raises(FileExistsError):
        asyncio.run(run_revision(config, parent, directory, transport))
    assert len(calls) == 1
