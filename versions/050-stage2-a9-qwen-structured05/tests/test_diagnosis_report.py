import asyncio
import json
import os
import sqlite3
import subprocess
import sys
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from app.inference.manager import ModelConfig
from app.investigation.graph import GraphLimits
from app.investigation.report import OUTPUT_TOKENS, assess_report, evidence_catalogue
from app.investigation.report_mock import mock_draft, report_mode_reply
from app.investigation.worker_demo import run_demo
from app.monitor.incidents import IncidentService
from app.monitor.simulator import MetricSample
from app.persistence.database import initialize_database
from app.rag.retrieval import RunbookRetriever
from app.tasks.service import TaskService
from app.worker import Worker


ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def case():
    old = json.loads((ROOT / "reports/a7-worker-investigation/demo/no-data.json").read_text(encoding="utf-8"))
    catalogue = evidence_catalogue(old["task_api"]["result"]["graph_state"])
    return catalogue, mock_draft(catalogue), RunbookRetriever.from_directory()


def assess(case, review=None):
    catalogue, body, retriever = case
    return assess_report(json.dumps(body, ensure_ascii=False), catalogue, retriever, review)


def review_for(checks):
    return {"binding_sha256": checks["review_binding_sha256"], "reviewer": "controlled-test-fixture-not-human",
            "summary": {"supported": True, "rationale": "Test fixture only."},
            "conclusions": {c["conclusion_id"]: {"supported": True, "rationale": "Test fixture only."}
                            for c in checks["conclusion_checks"]},
            "citations": {c["citation_id"]: {"supported": True, "rationale": "Test fixture only."}
                          for c in checks["citation_checks"]}}


def test_real_task_evidence_drives_facts_and_pending_review_never_passes(case):
    checks = assess(case)
    assert checks["structure_passed"] and checks["integrity_passed"]
    assert checks["coverage"]["initial_complete"]
    assert not checks["overall_passed"] and not checks["review_complete"]
    assert checks["review_status"] == "needs_review"
    assert all(not f["runbook_required"] for f in checks["fact_checks"])
    assert assess(case, review_for(checks))["overall_passed"]


@pytest.mark.parametrize("mutation", ["wrong_value", "unknown_id", "duplicate", "missing_initial", "wrong_unit", "string", "bool"])
def test_fact_types_values_units_ids_and_initial_coverage_are_checked(case, mutation):
    facts = case[1]["facts"]
    if mutation == "wrong_value":
        facts[0]["value"] = 18
    elif mutation == "unknown_id":
        facts[0]["evidence_id"] = "invented"
    elif mutation == "duplicate":
        facts[1] = deepcopy(facts[0])
    elif mutation == "missing_initial":
        facts.pop()
    elif mutation == "wrong_unit":
        facts[0]["unit"] = "ms"
    else:
        facts[0]["value"] = "0.18 ratio" if mutation == "string" else True
    result = assess(case)
    assert not result["overall_passed"]
    assert not result.get("integrity_passed", False)


@pytest.mark.parametrize("mutation", ["unknown_ref", "duplicate_ref", "duplicate_conclusion", "forged_quote", "unretrieved", "source_changed", "cross_service"])
def test_claim_and_source_integrity_is_separate_from_semantics(case, mutation):
    catalogue, body, _ = case
    if mutation == "unknown_ref":
        body["conclusions"][0]["evidence_ids"] = ["invented"]
    elif mutation == "duplicate_ref":
        body["conclusions"][0]["evidence_ids"] *= 2
    elif mutation == "duplicate_conclusion":
        body["conclusions"][1]["conclusion_id"] = body["conclusions"][0]["conclusion_id"]
    elif mutation == "forged_quote":
        body["conclusions"][1]["citations"][0]["quote"] = "可以立即确认本次根因。"
    elif mutation == "unretrieved":
        catalogue["runbooks"] = []
    elif mutation == "source_changed":
        catalogue["runbooks"][0]["text"] += "tampered"
    else:
        catalogue["service"] = "payments"
    assert not assess(case)["integrity_passed"]


def test_three_of_four_citations_blocks_core_gate_without_external_and(case):
    body = case[1]
    method = deepcopy(body["conclusions"][1])
    body["conclusions"] = [body["conclusions"][0]] + [
        {**deepcopy(method), "conclusion_id": "M" + str(i)} for i in range(4)] + [body["conclusions"][-1]]
    checks = assess(case)
    review = review_for(checks)
    assert assess(case, review)["overall_passed"]
    review["citations"]["M3:0"] = {"supported": False, "rationale": "Controlled inapplicable conditional quote."}
    failed = assess(case, review)
    assert failed["integrity_passed"] and failed["conclusion_semantic_passed"]
    assert failed["citation_semantic_score"] == {"supported": 3, "total": 4, "empty_is_not_accuracy": False}
    assert not failed["citation_semantic_passed"] and not failed["overall_passed"]


def test_correct_numbers_do_not_prove_candidate_causality(case):
    case[1]["conclusions"].append({"conclusion_id": "C1", "kind": "candidate",
        "statement": "连接数24证明数据库连接压力。", "evidence_ids": ["alert:2"], "gaps": []})
    checks = assess(case)
    assert checks["integrity_passed"]
    review = review_for(checks)
    review["conclusions"]["C1"] = {"supported": False, "rationale": "No baseline/capacity evidence establishes pressure; handbook need not contain 24."}
    failed = assess(case, review)
    assert failed["citation_semantic_passed"] and not failed["conclusion_semantic_passed"]
    assert not failed["overall_passed"]


@pytest.mark.parametrize("mutation", ["summary", "evidence", "missing_citation", "missing_conclusion", "stale_binding", "string_boolean"])
def test_reviews_are_complete_strict_and_bound_to_exact_report_and_evidence(case, mutation):
    review = review_for(assess(case))
    if mutation == "summary":
        case[1]["summary"] = "未经依据确认故障。"
    elif mutation == "evidence":
        case[0]["event_id"] = "44444444-4444-4444-8444-444444444444"
    elif mutation == "missing_citation":
        review["citations"] = {}
    elif mutation == "missing_conclusion":
        review["conclusions"].pop("F1")
    elif mutation == "stale_binding":
        review["binding_sha256"] = "old"
    else:
        review["summary"]["supported"] = "true"
    checks = assess(case, review)
    assert not checks["review_complete"] and not checks["overall_passed"]


def test_no_citations_is_no_method_support_not_one_hundred_percent(case):
    case[0]["runbooks"] = []
    case[1]["conclusions"][1].update(citations=[], gaps=["缺少适用方法手册。"])
    checks = assess(case)
    assert checks["integrity_passed"] and not checks["method_support_complete"]
    result = assess(case, review_for(checks))
    assert result["citation_count"] == 0 and result["review_status"] == "needs_evidence"
    assert result["citation_semantic_score"]["empty_is_not_accuracy"]
    assert not result["overall_passed"]


def test_catalogue_uses_changed_observations_and_does_not_invent_missing_dependency_values():
    old = json.loads((ROOT / "reports/a7-worker-investigation/demo/no-data.json").read_text(encoding="utf-8"))
    state = old["task_api"]["result"]["graph_state"]
    state["initial_alert"]["metrics"][0]["value"] = 0.27
    catalogue = evidence_catalogue(state)
    assert catalogue["facts"][0]["value"] == 0.27
    assert all(f["metric"] not in ("dependency_latency_ms", "dependency_timeout_count") for f in catalogue["facts"])
    draft = mock_draft(catalogue)
    assert assess_report(json.dumps(draft), catalogue, RunbookRetriever.from_directory())["integrity_passed"]
    draft["facts"][0]["value"] = 0.18
    assert not assess_report(json.dumps(draft), catalogue, RunbookRetriever.from_directory())["integrity_passed"]


@pytest.fixture
def task_setup(tmp_path):
    path = tmp_path / "report.sqlite3"
    initialize_database(path)
    service = IncidentService(path)
    at = datetime(2026, 1, 1, tzinfo=UTC)
    service.process_sample(MetricSample("orders", "error_rate", 0.1, at))
    incident = service.process_sample(MetricSample("orders", "error_rate", 0.2, at + timedelta(seconds=1))).incident
    tasks = TaskService(path)
    task = tasks.enqueue(incident["id"])
    return path, tasks, task


def report_worker(tasks, response, **kwargs):
    config = ModelConfig(endpoint="https://mock.invalid/chat/completions", model="offline-mock", retries=0,
                         attempt_timeout=1, total_timeout=2, max_output_tokens_limit=OUTPUT_TOKENS)
    return Worker(tasks, graph_mode=True, report_mode=True, model_config=config,
                  model_transport=httpx.MockTransport(response), lease_seconds=45, **kwargs)


@pytest.mark.parametrize("failure,code", [("json", "invalid_report_structure"), ("fact", "invalid_report_evidence"),
    ("self_review", "invalid_report_structure"), ("length", "truncated_output"), ("http", "provider_http_503")])
def test_failed_report_keeps_raw_output_and_never_approves_or_retries(task_setup, failure, code):
    _, tasks, task = task_setup
    calls, report_raw = [], []
    def response(request):
        prompt = json.loads(request.content)["messages"][0]["content"]
        calls.append(prompt)
        body = report_mode_reply(prompt)
        if "\nDiagnosis evidence: " in prompt:
            if failure == "http":
                return httpx.Response(503, text="PRIVATE_REPORT_HTTP_ERROR")
            if failure == "fact":
                body["facts"][0]["value"] = 99
            if failure == "self_review":
                body["overall_passed"] = True
            raw = "bad JSON" if failure == "json" else ('{"facts":[' if failure == "length" else json.dumps(body))
            report_raw.append(raw)
            return httpx.Response(200, json={"choices": [{"message": {"content": raw}, "finish_reason": "length" if failure == "length" else "stop"}]})
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(body)}, "finish_reason": "stop"}]})
    worker = report_worker(tasks, response)
    assert worker.run_once()
    row = tasks.get(task["id"])
    assert row["status"] == "failed" and row["error_code"] == code
    report = row["result"]["diagnosis_report"]
    assert report["raw_output"] == (report_raw[0] if report_raw else None)
    assert row["result"]["approval_granted"] is False
    assert len(calls) == 4 and not worker.run_once()
    if failure == "length":
        assert report["finish_reason"] == "length" and report["checks"] is None
    assert "PRIVATE_REPORT_HTTP_ERROR" not in json.dumps(row)


def test_worker_produces_unreviewed_report_from_current_query_results():
    records = json.loads((ROOT / "tests/fixtures/a7_observation_records.json").read_text())
    outcomes = run_demo(records, with_report=True)
    for name, outcome in outcomes.items():
        row = outcome["task_api"]
        assert row["status"] == "succeeded"
        report = row["result"]["diagnosis_report"]
        assert report["checks"]["integrity_passed"]
        assert report["checks"]["review_status"] == "needs_review" and not report["checks"]["overall_passed"]
        assert report["model_call"]["task_id"] == row["id"]
        assert len(outcome["model_requests"]) == (5 if name == "found" else 4)
        assert outcome["model_requests"][-1]["max_tokens"] == OUTPUT_TOKENS
        assert all(i["status"] == "open" for i in outcome["incident_api"]["items"])
        assert row["result"]["approval_granted"] is False


def test_empty_runbook_retrieval_degrades_to_needs_evidence_report(task_setup, monkeypatch):
    _, tasks, task = task_setup
    monkeypatch.setattr(RunbookRetriever, "from_directory", lambda: RunbookRetriever(()))
    def response(request):
        prompt = json.loads(request.content)["messages"][0]["content"]
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(report_mode_reply(prompt))}, "finish_reason": "stop"}]})
    assert report_worker(tasks, response).run_once()
    row = tasks.get(task["id"])
    report = row["result"]["diagnosis_report"]
    assert row["status"] == "succeeded"
    assert report["checks"]["integrity_passed"]
    assert report["checks"]["review_status"] == "needs_evidence"
    assert report["checks"]["citation_count"] == 0 and not report["checks"]["overall_passed"]


def test_cancel_during_report_keeps_last_owned_snapshot(task_setup):
    _, tasks, task = task_setup
    calls = []
    def response(request):
        prompt = json.loads(request.content)["messages"][0]["content"]
        calls.append(prompt)
        body = report_mode_reply(prompt)
        if "\nDiagnosis evidence: " in prompt:
            tasks.cancel(task["id"])
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(body)}, "finish_reason": "stop"}]})
    assert report_worker(tasks, response).run_once()
    row = tasks.get(task["id"])
    assert row["status"] == "cancelled" and row["result"]["partial"]
    assert row["result"]["graph_state"]["trace"][-1]["event"] == "report_model_started"
    assert len(calls) == 4


def test_report_is_not_lost_if_final_progress_write_fails(task_setup, monkeypatch):
    _, tasks, task = task_setup
    original = tasks.save_progress
    def save(claim, result, events):
        if "diagnosis_report" in result:
            raise sqlite3.OperationalError("PRIVATE_PROGRESS_ERROR")
        return original(claim, result, events)
    monkeypatch.setattr(tasks, "save_progress", save)
    def response(request):
        prompt = json.loads(request.content)["messages"][0]["content"]
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(report_mode_reply(prompt))}, "finish_reason": "stop"}]})
    assert report_worker(tasks, response).run_once()
    row = tasks.get(task["id"])
    assert row["status"] == "failed" and row["error_code"] == "progress_persistence_failed"
    assert row["result"]["diagnosis_report"]["raw_output"]
    assert "PRIVATE_PROGRESS_ERROR" not in json.dumps(row)


@pytest.mark.parametrize("option", ["cap", "time", "without_graph"])
def test_report_budget_contract_rejects_before_claim(task_setup, option):
    _, tasks, task = task_setup
    config = ModelConfig(retries=0, total_timeout=2, max_output_tokens_limit=OUTPUT_TOKENS if option != "cap" else 1024)
    with pytest.raises(ValueError):
        Worker(tasks, graph_mode=option != "without_graph", report_mode=True, model_config=config,
               model_transport=httpx.MockTransport(lambda r: pytest.fail("No request")), lease_seconds=45,
               graph_limits=GraphLimits(timeout_seconds=15) if option == "time" else None)
    assert tasks.get(task["id"])["status"] == "queued"


def test_report_cli_remains_mock_with_invalid_live_environment(task_setup):
    path, tasks, task = task_setup
    environment = dict(os.environ, AIOPS_LLM_ENDPOINT="bad-url", AIOPS_LLM_API_KEY="SHOULD_NOT_BE_READ")
    process = subprocess.run([sys.executable, "-B", "-m", "app.worker", "--database", str(path), "--once", "--graph-report-mock"],
                             cwd=ROOT, env=environment, capture_output=True, text=True, timeout=15)
    assert process.returncode == 0, process.stderr
    row = tasks.get(task["id"])
    assert row["status"] == "succeeded" and row["result"]["diagnosis_report"]["checks"]["structure_passed"]
    assert not row["result"]["diagnosis_report"]["checks"]["overall_passed"]
    assert "SHOULD_NOT_BE_READ" not in process.stderr
