import asyncio
import json
import os
import sqlite3
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Event

import httpx
import pytest
from fastapi.testclient import TestClient

from app.inference.manager import ModelConfig
from app.investigation.graph import GraphLimits
from app.investigation.graph_demo import mock_decision
from app.main import create_app
from app.monitor.incidents import IncidentService
from app.monitor.simulator import MetricSample
from app.persistence.database import get_connection, initialize_database
from app.tasks.service import TaskService
from app.worker import Worker


ROOT = Path(__file__).resolve().parents[1]


def local_options():
    from app.inference.local_investigation import local_investigation_config, graph_limits
    return dict(graph_mode=True, report_mode=True, local_graph=True,
                model_config=local_investigation_config(), graph_limits=graph_limits(),
                handler_budget=110, lease_seconds=135)


@pytest.mark.parametrize("change", ["endpoint", "key", "alias", "concurrency", "model-timeout",
                                   "handler", "lease", "no-opt-in"])
def test_local_graph_rejects_unsafe_config_before_claim(setup, change):
    _, tasks, _, task, _ = setup
    options = local_options()
    if change in {"endpoint", "key", "alias", "concurrency", "model-timeout"}:
        fields = options["model_config"].model_dump()
        fields.update({"endpoint": {"endpoint": "https://example.com/v1/chat/completions"},
            "key": {"api_key": "test-secret"}, "alias": {"model": "different-model"},
            "concurrency": {"concurrency": 2}, "model-timeout": {"total_timeout": 65}}[change])
        options["model_config"] = ModelConfig(**fields)
    else:
        options.update({"handler": {"handler_budget": 100}, "lease": {"lease_seconds": 120},
                        "no-opt-in": {"local_graph": False}}[change])
    with pytest.raises(ValueError):
        Worker(tasks, **options)
    assert tasks.get(task["id"])["status"] == "queued"


def test_local_graph_runs_through_manager_and_persists_report_with_mock(setup, monkeypatch):
    from app.inference.local_probe import BASE_URL, MODEL_ALIAS
    from app.investigation.report_mock import report_mode_reply
    _, tasks, _, task, records = setup
    monkeypatch.setenv("AIOPS_LLM_ENDPOINT", "https://unwanted.example/chat/completions")
    monkeypatch.setenv("AIOPS_LLM_API_KEY", "unwanted-secret")
    calls = []
    def reply(request):
        assert str(request.url) == BASE_URL + "/v1/chat/completions"
        assert "authorization" not in request.headers
        body = json.loads(request.content)
        assert body["model"] == MODEL_ALIAS
        calls.append(body)
        prompt = body["messages"][0]["content"]
        if "\nDiagnosis evidence: " in prompt:
            answer = report_mode_reply(prompt)
            # This positive Mock obeys the requested local generation contract;
            # separate tests replay malformed responses and require rejection.
            schema = body.get("response_format", {}).get("json_schema", {}).get("schema", {})
            slots = schema.get("properties", {}).get("conclusions", {}).get("prefixItems", [])
            if slots:
                by_kind = {c["kind"]: c for c in answer["conclusions"]}
                by_kind["candidate"] = {"conclusion_id": "C1", "kind": "candidate",
                    "statement": "可能存在依赖调用异常，仍缺调用链证据。",
                    "evidence_ids": [f["evidence_id"] for f in answer["facts"]], "citations": [], "gaps": []}
                answer["conclusions"] = [by_kind[s["properties"]["kind"].get("const", "candidate")] for s in slots]
                for conclusion, slot in zip(answer["conclusions"], slots):
                    conclusion["conclusion_id"] = conclusion["kind"]
                    allowed = slot["properties"]["gaps"]["items"].get("enum", ["尚缺调用链证据，需服务负责人核查日志"])
                    conclusion["gaps"] = [allowed[0]]
                    source_ids = slot["properties"]["citations"]["items"].get("properties", {}).get("source_id", {}).get("enum")
                    if source_ids:
                        evidence = json.loads(prompt.split("\nDiagnosis evidence: ")[1])
                        source = next(r for r in evidence["runbooks"] if r["source_id"] in source_ids)
                        conclusion["citations"] = [{"source_id": source["source_id"], "quote": source["text"]}]
                    pairs = slot["properties"]["citations"]["items"].get("anyOf", [])
                    if pairs:
                        conclusion["citations"] = [pairs[0]["const"]]
        else:
            planning = json.loads(prompt.split("\nPlanning input: ", 1)[1])
            if not planning["tool_evidence"]:
                alert = planning["alert_observations"]
                answer = {"action": "call_tool", "tool": "query_dependency_metrics", "parameters": {
                    "service": alert["service"], "start": alert["alert_at"], "end": alert["alert_at"]}}
            elif len(planning["tool_evidence"]) == 1:
                answer = {"action": "call_tool", "tool": "search_runbooks", "parameters": {"query": "错误率 延迟 排查"}}
            else:
                assert planning["remaining_tool_calls"] == 0
                answer = {"action": "finish", "notes": ["待人工复核"]}
        return httpx.Response(200, json={"model": MODEL_ALIAS, "choices": [{"message": {
            "content": json.dumps(answer)}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 20}})
    async def dependencies(query):
        return records["dependency_observations"]
    worker = Worker(tasks, **local_options(), model_transport=httpx.MockTransport(reply), dependency_query=dependencies)
    assert worker.run_once()
    task = tasks.get(task["id"])
    assert task["status"] == "succeeded"
    assert len(calls) == 4
    result = task["result"]
    assert result["execution_mode"] == "http_mock_only"
    assert result["diagnosis_report"]["checks"]["structure_passed"]
    assert result["diagnosis_report"]["generation_contract_checks"]["passed"]
    assert result["diagnosis_report"]["checks"]["overall_passed"] is False
    assert result["approval_granted"] is False
    assert len([s for s in task["steps"] if s["name"].startswith("investigation_event_")]) == len(result["graph_state"]["trace"])


@pytest.fixture
def setup(tmp_path):
    records = json.loads((ROOT / "tests/fixtures/a7_observation_records.json").read_text(encoding="utf-8"))
    path = tmp_path / "graph-worker.sqlite3"
    initialize_database(path)
    at = datetime.fromisoformat(records["alert_at"])
    incidents = IncidentService(path)
    incidents.process_sample(MetricSample("orders", "error_rate", 0.18, at - timedelta(seconds=1)))
    incident = incidents.process_sample(MetricSample("orders", "error_rate", 0.18, at)).incident
    with get_connection(path) as connection:
        connection.executemany("INSERT INTO metric_samples(service,metric,value,observed_at) VALUES (?,?,?,?)",
            [(r["service"], r["metric"], r["value"], r["observed_at"]) for r in records["alert_samples"] + records["historical_samples"]])
    clock = [datetime.now(UTC) + timedelta(days=1)]
    tasks = TaskService(path, clock=lambda: clock[0])
    task = tasks.enqueue(incident["id"])
    return path, tasks, clock, task, records


def config():
    return ModelConfig(endpoint="https://mock.invalid/chat/completions", model="offline-mock", retries=0,
                       attempt_timeout=2, total_timeout=3)


def transport_for(policy=mock_decision, requests=None):
    def response(request):
        body = json.loads(request.content)
        if requests is not None:
            requests.append(body)
        decision = policy(body["messages"][0]["content"])
        if isinstance(decision, httpx.Response):
            return decision
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(decision)}, "finish_reason": "stop"}]})
    return httpx.MockTransport(response)


def worker_for(tasks, transport=None, **kwargs):
    return Worker(tasks, graph_mode=True, model_config=config(), model_transport=transport or transport_for(),
                  lease_seconds=45, **kwargs)


@pytest.mark.parametrize("available", [True, False])
def test_worker_persists_graph_and_events_but_never_confirms_incident(setup, available):
    path, tasks, _, task, records = setup
    async def dependency(query):
        return records["dependency_observations"]
    requests = []
    worker = worker_for(tasks, transport_for(requests=requests), dependency_query=dependency if available else None)
    assert worker.run_once()
    result = TaskService(path).get(task["id"])
    assert result["status"] == "succeeded"
    assert result["result"]["kind"] == "graph_investigation"
    assert result["result"]["partial"] is False
    assert result["result"]["review_status"] == "needs_review"
    assert result["result"]["diagnosis_quality"] == "not_evaluated"
    assert result["result"]["approval_granted"] is False
    state = result["result"]["graph_state"]
    assert state["status"] == "needs_review" and state["model_calls"] == len(requests) == 3
    assert [r["tool"] for r in state["evidence"]] == ["query_dependency_metrics", "query_metric_baseline" if available else "search_runbooks"]
    event_steps = [s for s in result["steps"] if s["name"].startswith("investigation_event_")]
    assert [s["result"] for s in event_steps] == state["trace"]
    assert all(s["status"] == "recorded" for s in event_steps)
    assert all(t["model_call"]["task_id"] == task["id"] for t in state["trace"] if "model_call" in t)
    assert "lease_token" not in json.dumps(result)
    with get_connection(path) as connection:
        assert connection.execute("SELECT status FROM incidents WHERE id=?", (task["incident_id"],)).fetchone()[0] == "open"
    assert not worker.run_once()


def test_progress_is_queryable_while_model_waits_and_no_write_lock_is_held(setup):
    path, tasks, _, task, _ = setup
    started, release = Event(), Event()
    async def response(request):
        # A separate writer must succeed WHILE the model handler is active.
        with sqlite3.connect(path, timeout=0.1) as connection:
            connection.execute("UPDATE tasks SET updated_at=updated_at WHERE id=?", (task["id"],))
        started.set()
        await asyncio.to_thread(release.wait, 3)
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"action":"finish"}'}, "finish_reason": "stop"}]})
    worker = worker_for(tasks, httpx.MockTransport(response))
    with TestClient(create_app(path, model_config=config())) as client, ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(worker.run_once)
        try:
            assert started.wait(3)
            row = client.get("/api/v1/tasks/" + task["id"]).json()
            assert row["status"] == "running"
            assert row["result"]["partial"] is True
            assert row["result"]["graph_state"]["model_calls"] == 1
            assert any(s["name"] == "investigation_progress" for s in row["steps"])
        finally:
            release.set()
        assert future.result(timeout=5)
    assert tasks.get(task["id"])["status"] == "succeeded"


@pytest.mark.parametrize("failure,reason", [("http", "provider_http_503"), ("json", "invalid_model_output"),
                                          ("repeat", "repeated_tool_request"), ("limit", "model_budget_exhausted")])
def test_graph_failures_save_evidence_and_do_not_auto_retry(setup, failure, reason):
    _, tasks, _, task, records = setup
    requests = []
    def policy(prompt):
        if failure == "http":
            return httpx.Response(503)
        if failure == "json":
            return httpx.Response(200, json={"choices": [{"message": {"content": "bad JSON"}, "finish_reason": "stop"}]})
        return {"action": "call_tool", "tool": "query_dependency_metrics", "parameters": {
            "start": records["alert_at"], "end": records["alert_at"]}}
    worker = worker_for(tasks, transport_for(policy, requests),
        graph_limits=GraphLimits(timeout_seconds=15, max_model_calls=1 if failure == "limit" else 5))
    assert worker.run_once()
    row = tasks.get(task["id"])
    assert row["status"] == "failed" and row["error_code"] == reason and row["attempt"] == 1
    assert row["result"]["graph_state"]["stop_reason"] == reason
    assert row["result"]["approval_granted"] is False
    assert len(requests) == (2 if failure == "repeat" else 1)
    if failure in ("repeat", "limit"):
        assert row["result"]["graph_state"]["evidence"][0]["availability"] == "no_data"
    assert not worker.run_once()


def test_cancellation_rejects_next_tool_and_late_task_result(setup):
    _, tasks, _, task, records = setup
    calls, backend_calls = [], []
    def policy(prompt):
        tasks.cancel(task["id"])
        return {"action": "call_tool", "tool": "query_dependency_metrics", "parameters": {
            "start": records["alert_at"], "end": records["alert_at"]}}
    async def backend(_):
        backend_calls.append(True)
        return []
    assert worker_for(tasks, transport_for(policy, calls), dependency_query=backend).run_once()
    row = tasks.get(task["id"])
    assert row["status"] == "cancelled"
    assert row["result"]["partial"] is True  # Last owned snapshot, not a fabricated final result.
    assert len(calls) == 1 and backend_calls == []
    assert next(s for s in row["steps"] if s["name"] == "investigation_progress")["status"] == "cancelled"


def test_cancellation_during_tool_blocks_next_model_call(setup):
    _, tasks, _, task, records = setup
    calls, backend_calls = [], []
    def policy(prompt):
        return {"action": "call_tool", "tool": "query_dependency_metrics", "parameters": {
            "start": records["alert_at"], "end": records["alert_at"]}}
    async def backend(_):
        backend_calls.append(True)
        tasks.cancel(task["id"])
        return []
    assert worker_for(tasks, transport_for(policy, calls), dependency_query=backend).run_once()
    row = tasks.get(task["id"])
    assert row["status"] == "cancelled" and row["result"]["partial"] is True
    assert row["result"]["graph_state"]["tool_calls"] == 1
    assert len(calls) == 1 and backend_calls == [True]


def test_expired_worker_cannot_overwrite_new_attempt_or_run_another_tool(setup):
    path, tasks, clock, task, records = setup
    newer, calls = [], []
    def policy(prompt):
        clock[0] += timedelta(seconds=46)
        newer.append(TaskService(path, clock=lambda: clock[0]).claim(45, step_name="investigate"))
        return {"action": "call_tool", "tool": "query_dependency_metrics", "parameters": {
            "start": records["alert_at"], "end": records["alert_at"]}}
    assert worker_for(tasks, transport_for(policy, calls)).run_once()
    row = tasks.get(task["id"])
    assert row["status"] == "running" and row["attempt"] == 2
    assert row["result"] is None
    old = next(s for s in row["steps"] if s["attempt"] == 1 and s["name"] == "investigation_progress")
    assert old["status"] == "interrupted" and old["result"]["partial"] is True
    assert len(calls) == 1 and newer[0].attempt == 2


def test_progress_is_idempotent_append_only_and_fenced(setup):
    _, tasks, _, task, _ = setup
    claim = tasks.claim(45, step_name="investigate")
    result, events = {"partial": True}, [{"event": "model_started"}]
    assert tasks.save_progress(claim, result, events)
    assert tasks.save_progress(claim, result, events)
    before = tasks.get(task["id"])
    assert len([s for s in before["steps"] if s["name"].startswith("investigation_event_")]) == 1
    with pytest.raises(ValueError, match="cannot be rewritten"):
        tasks.save_progress(claim, {"rewritten": True}, [{"event": "wrong"}])
    with pytest.raises(ValueError, match="cannot be rewritten"):
        tasks.save_progress(claim, {"older_snapshot": True}, [])
    assert tasks.get(task["id"]) == before
    tasks.cancel(task["id"])
    assert not tasks.save_progress(claim, {"late": True}, events)
    assert tasks.get(task["id"])["result"] == result


def test_progress_write_failure_stops_before_model_call(setup, monkeypatch):
    _, tasks, _, task, _ = setup
    def broken(*args):
        raise sqlite3.OperationalError("PRIVATE_SQLITE_DETAIL")
    monkeypatch.setattr(tasks, "save_progress", broken)
    calls = []
    assert worker_for(tasks, transport_for(requests=calls)).run_once()
    row = tasks.get(task["id"])
    assert row["status"] == "failed" and row["error_code"] == "progress_persistence_failed"
    assert calls == []
    assert "PRIVATE_SQLITE_DETAIL" not in json.dumps(row)


def test_progress_transaction_rolls_back_on_insert_failure(setup):
    path, tasks, _, task, _ = setup
    claim = tasks.claim(45, step_name="investigate")
    with get_connection(path) as connection:
        connection.execute("CREATE TRIGGER fail_progress BEFORE INSERT ON task_steps WHEN NEW.name GLOB 'investigation_event_*' "
                           "BEGIN SELECT RAISE(ABORT,'injected'); END")
    before = tasks.get(task["id"])
    with pytest.raises(sqlite3.IntegrityError):
        tasks.save_progress(claim, {"partial": True}, [{"event": "started"}])
    assert tasks.get(task["id"]) == before


def test_graph_deadline_is_a_failed_task_with_saved_started_count(setup):
    _, tasks, _, task, _ = setup
    async def response(request):
        await asyncio.sleep(1)
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"action":"finish"}'}}]})
    assert worker_for(tasks, httpx.MockTransport(response), graph_limits=GraphLimits(timeout_seconds=0.2)).run_once()
    row = tasks.get(task["id"])
    assert row["status"] == "failed" and row["error_code"] == "total_timeout"
    assert row["result"]["graph_state"]["model_calls"] == 1
    assert row["result"]["graph_state"]["trace"][-1]["event"] == "graph_deadline"


@pytest.mark.parametrize("changes", [
    {"model_transport": None}, {"model_config": ModelConfig(retries=1)},
    {"graph_limits": GraphLimits(timeout_seconds=20)}, {"lease_seconds": 30},
])
def test_mock_only_and_lease_budget_contracts_are_checked_before_claim(setup, changes):
    _, tasks, _, task, _ = setup
    options = dict(graph_mode=True, model_config=config(), model_transport=transport_for(), lease_seconds=45)
    options.update(changes)
    with pytest.raises(ValueError):
        Worker(tasks, **options)
    assert tasks.get(task["id"])["status"] == "queued"


def test_worker_graph_cli_is_offline_even_with_invalid_real_environment(setup):
    path, tasks, _, task, _ = setup
    environment = dict(os.environ, AIOPS_LLM_ENDPOINT="not-a-valid-url", AIOPS_LLM_API_KEY="SHOULD_NOT_BE_READ")
    process = subprocess.run([sys.executable, "-B", "-m", "app.worker", "--database", str(path), "--once", "--graph-mock"],
        cwd=ROOT, env=environment, capture_output=True, text=True, timeout=15)
    assert process.returncode == 0, process.stderr
    row = tasks.get(task["id"])
    assert row["status"] == "succeeded" and row["result"]["graph_state"]["status"] == "needs_review"
    assert "SHOULD_NOT_BE_READ" not in process.stderr


def test_real_process_interruption_preserves_snapshot_and_retries_whole_task(setup):
    path, tasks, clock, task, _ = setup
    code = r'''
import asyncio,sys
from pathlib import Path
from datetime import datetime
import httpx
from app.tasks.service import TaskService
from app.worker import Worker
from app.inference.manager import ModelConfig
async def response(request):
    Path(sys.argv[3]).write_text('mock_started',encoding='utf-8')
    await asyncio.sleep(60)
    return httpx.Response(200,json={})
tasks=TaskService(Path(sys.argv[1]),clock=lambda:datetime.fromisoformat(sys.argv[2]))
config=ModelConfig(retries=0,attempt_timeout=12,total_timeout=12)
Worker(tasks,graph_mode=True,model_config=config,model_transport=httpx.MockTransport(response),lease_seconds=45).run_once()
'''
    marker = path.parent / "mock-started.txt"
    child = subprocess.Popen([sys.executable, "-B", "-c", code, str(path), clock[0].isoformat(), str(marker)], cwd=ROOT,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            row = tasks.get(task["id"])
            if row["result"] and row["result"].get("partial") and marker.exists():
                break
            if child.poll() is not None:
                pytest.fail(child.communicate()[1])
            time.sleep(0.05)
        else:
            pytest.fail("Child failed to commit initial investigation snapshot")
        child.terminate()
        child.communicate(timeout=5)
    finally:
        if child.poll() is None:
            child.terminate(); child.communicate(timeout=5)
    assert tasks.get(task["id"])["result"]["graph_state"]["model_calls"] == 1
    clock[0] += timedelta(seconds=46)
    requests = []
    assert worker_for(tasks, transport_for(lambda prompt: {"action": "finish"}, requests)).run_once()
    row = TaskService(path).get(task["id"])
    assert row["status"] == "succeeded" and row["attempt"] == 2
    assert row["result"]["attempt"] == 2 and row["result"]["partial"] is False
    assert row["result"]["graph_state"]["model_calls"] == 1
    old = next(s for s in row["steps"] if s["attempt"] == 1 and s["name"] == "investigation_progress")
    assert old["status"] == "interrupted" and old["result"]["partial"] is True
    assert len(requests) == 1 and "Tool results: " not in requests[0]["messages"][0]["content"]
