import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Barrier

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.monitor.incidents import IncidentService
from app.monitor.simulator import MetricSample
from app.persistence.database import get_connection, initialize_database
from app.tasks.service import TaskService
from app.worker import RetryableTaskError, Worker


@pytest.fixture
def setup(tmp_path):
    path = tmp_path / "worker.sqlite3"
    initialize_database(path)
    incident_service = IncidentService(path)
    start = datetime(2026, 1, 1, tzinfo=UTC)
    incident_service.process_sample(MetricSample("orders", "error_rate", 0.1, start))
    incident = incident_service.process_sample(MetricSample(
        "orders", "error_rate", 0.2, start + timedelta(seconds=1)
    )).incident
    clock = [datetime.now(UTC) + timedelta(days=1)]
    tasks = TaskService(path, clock=lambda: clock[0])
    task = tasks.enqueue(incident["id"])
    return path, tasks, clock, task


def test_incident_automatically_queues_exactly_one_task(setup):
    path, tasks, _, task = setup
    assert task["status"] == "queued"
    with get_connection(path) as connection:
        assert connection.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] == 1
    assert tasks.enqueue(task["incident_id"])["id"] == task["id"]
    with pytest.raises(LookupError):
        tasks.enqueue("missing")


def test_worker_success_and_persisted_steps(setup):
    path, tasks, _, task = setup
    assert Worker(tasks).run_once()
    result = tasks.get(task["id"])
    assert result["status"] == "succeeded"
    assert result["attempt"] == 1
    assert result["result"]["kind"] == "evidence_snapshot"
    assert result["result"]["incident"]["evidence"]["observed_value"] == 0.2
    assert result["steps"][0]["status"] == "succeeded"
    assert "lease_token" not in result
    assert TaskService(path).get(task["id"])["result"] == result["result"]
    assert not Worker(tasks).run_once()
    assert tasks.enqueue(task["incident_id"])["status"] == "succeeded"


def test_transient_failure_waits_then_retries(setup):
    _, tasks, clock, task = setup

    def handler(claim):
        if claim.attempt == 1:
            raise RetryableTaskError("injected temporary failure")
        return {"ok": True}

    worker = Worker(tasks, handler)
    assert worker.run_once()
    assert tasks.get(task["id"])["status"] == "queued"
    assert not worker.run_once()
    clock[0] += timedelta(seconds=2)
    assert worker.run_once()
    result = tasks.get(task["id"])
    assert result["status"] == "succeeded"
    assert result["error_code"] is None
    assert [step["status"] for step in result["steps"]] == ["failed", "succeeded"]


def test_retry_limit_terminates(setup):
    _, tasks, clock, task = setup

    def handler(_):
        raise RetryableTaskError()

    worker = Worker(tasks, handler, retry_delay=0)
    for _ in range(3):
        assert worker.run_once()
    assert not worker.run_once()
    result = tasks.get(task["id"])
    assert (result["status"], result["attempt"]) == ("failed", 3)
    assert len(result["steps"]) == 3


@pytest.mark.parametrize("mode", ["exception", "wrong_type", "nan"])
def test_permanent_or_invalid_handler_output_fails_without_retry(setup, mode):
    _, tasks, _, task = setup

    def handler(_):
        if mode == "exception":
            raise ValueError("invalid input")
        if mode == "nan":
            return {"value": float("nan")}
        return []

    Worker(tasks, handler).run_once()
    result = tasks.get(task["id"])
    assert (result["status"], result["attempt"], result["error_code"]) == ("failed", 1, "handler_error")


def test_expired_claim_restarts_and_fences_old_worker(setup):
    path, tasks, clock, task = setup
    old_claim = tasks.claim(lease_seconds=5)
    clock[0] += timedelta(seconds=5)
    assert not tasks.finish(old_claim, result={"late": True})
    restarted = TaskService(path, clock=lambda: clock[0])
    new_claim = restarted.claim()
    assert new_claim.task_id == old_claim.task_id
    assert new_claim.attempt == 2
    assert new_claim.token != old_claim.token
    assert not tasks.finish(old_claim, result={"late": True})
    assert restarted.finish(new_claim, result={"recovered": True})
    result = tasks.get(task["id"])
    assert [step["status"] for step in result["steps"]] == ["interrupted", "succeeded"]
    assert result["result"] == {"recovered": True}


def test_expired_final_attempt_becomes_failed(setup):
    path, tasks, clock, task = setup
    with get_connection(path) as connection:
        connection.execute("UPDATE tasks SET max_attempts = 1 WHERE id = ?", (task["id"],))
    tasks.claim(lease_seconds=1)
    clock[0] += timedelta(seconds=1)
    assert tasks.claim() is None
    assert tasks.get(task["id"])["status"] == "failed"


def test_claim_only_one_competing_worker(setup):
    path, _, clock, _ = setup
    barrier = Barrier(2)

    def claim(_):
        barrier.wait(timeout=5)
        return TaskService(path, clock=lambda: clock[0]).claim()

    with ThreadPoolExecutor(max_workers=2) as pool:
        claims = list(pool.map(claim, range(2)))
    assert sum(item is not None for item in claims) == 1


def test_concurrent_enqueue_returns_same_task(setup):
    path, _, _, task = setup
    with ThreadPoolExecutor(max_workers=2) as pool:
        ids = list(pool.map(lambda _: TaskService(path).enqueue(task["incident_id"])["id"], range(2)))
    assert ids == [task["id"], task["id"]]


@pytest.mark.parametrize("running", [False, True])
def test_cancel_blocks_claim_or_late_completion(setup, running):
    _, tasks, _, task = setup
    claim = tasks.claim() if running else None
    assert tasks.cancel(task["id"])["status"] == "cancelled"
    assert tasks.cancel(task["id"])["status"] == "cancelled"
    assert tasks.claim() is None
    if claim:
        assert not tasks.finish(claim, result={"late": True})
        assert tasks.get(task["id"])["steps"][0]["status"] == "cancelled"


def test_no_database_write_lock_during_handler(setup):
    path, tasks, _, task = setup

    def handler(_):
        with get_connection(path) as connection:
            connection.execute("BEGIN IMMEDIATE")
            assert connection.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] == 1
        return {"read": True}

    assert Worker(tasks, handler).run_once()
    result = tasks.get(task["id"])
    assert result["status"] == "succeeded"
    assert result["result"] == {"read": True}
    assert result["steps"][0]["status"] == "succeeded"
    assert result["steps"][0]["result"] == {"read": True}


def test_actual_process_exit_after_claim_can_be_recovered(setup):
    path, tasks, clock, task = setup
    # This separate process claims and exits without completing its step.
    code = (
        "from datetime import datetime; from pathlib import Path; "
        "from app.tasks.service import TaskService; "
        f"s=TaskService(Path({str(path)!r}), clock=lambda: datetime.fromisoformat({clock[0].isoformat()!r})); "
        "print(s.claim(lease_seconds=1).task_id)"
    )
    process = subprocess.run([sys.executable, "-B", "-c", code], capture_output=True, text=True,
                             cwd=Path(__file__).resolve().parents[1], timeout=15)
    assert process.returncode == 0, process.stderr
    assert process.stdout.strip() == task["id"]
    assert tasks.get(task["id"])["status"] == "running"
    clock[0] += timedelta(seconds=2)
    assert Worker(TaskService(path, clock=lambda: clock[0])).run_once()
    assert tasks.get(task["id"])["status"] == "succeeded"
    assert tasks.get(task["id"])["attempt"] == 2


def test_worker_cli_executes_one_task(setup):
    path, tasks, _, task = setup
    process = subprocess.run(
        [sys.executable, "-B", "-m", "app.worker", "--database", str(path), "--once"],
        capture_output=True, text=True, cwd=Path(__file__).resolve().parents[1], timeout=15,
    )
    assert process.returncode == 0, process.stderr
    assert tasks.get(task["id"])["status"] == "succeeded"


def test_atomic_event_task_creation_rolls_back_on_enqueue_failure(tmp_path):
    path = tmp_path / "rollback.sqlite3"
    initialize_database(path)
    incidents = IncidentService(path)
    start = datetime(2026, 1, 1, tzinfo=UTC)
    incidents.process_sample(MetricSample("orders", "error_rate", 0.1, start))
    with get_connection(path) as connection:
        connection.execute("CREATE TRIGGER fail_task BEFORE INSERT ON tasks "
                           "BEGIN SELECT RAISE(ABORT, 'task write failed'); END")
    with pytest.raises(sqlite3.IntegrityError):
        incidents.process_sample(MetricSample("orders", "error_rate", 0.2, start + timedelta(seconds=1)))
    with get_connection(path) as connection:
        assert connection.execute("SELECT COUNT(*) FROM incidents").fetchone()[0] == 0
        assert connection.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] == 0
        assert connection.execute("SELECT abnormal_count FROM detector_states").fetchone()[0] == 1


def test_api_collect_detect_query_and_cancel(tmp_path):
    path = tmp_path / "api.sqlite3"
    with TestClient(create_app(path)) as client:
        assert client.post("/api/v1/detections/run").json()["items"] == []
        for _ in range(2):
            assert client.get("/api/v1/metrics/simulated", params={
                "scenario_id": "orders_error_rate"
            }).status_code == 200
        response = client.post("/api/v1/detections/run")
        assert response.status_code == 200
        rows = response.json()["items"]
        assert [row["action"] for row in rows] == ["none", "created"]
        task_id, incident_id = rows[-1]["task_id"], rows[-1]["incident_id"]
        assert client.get("/api/v1/tasks/" + task_id).json()["status"] == "queued"
        assert len(client.get("/api/v1/incidents").json()["items"]) == 1
        repeated = client.post("/api/v1/incidents/" + incident_id + "/tasks")
        assert repeated.status_code == 202
        assert repeated.json()["id"] == task_id
        assert not any(row["accepted"] for row in client.post("/api/v1/detections/run").json()["items"])
        Worker(TaskService(path)).run_once()
        assert client.get("/api/v1/tasks/" + task_id).json()["status"] == "succeeded"
        assert client.post("/api/v1/tasks/" + task_id + "/cancel").status_code == 409
        assert client.get("/api/v1/tasks/missing").status_code == 404
        assert client.post("/api/v1/tasks/missing/cancel").status_code == 404
        assert client.post("/api/v1/incidents/missing/tasks").status_code == 404
        assert client.post("/api/v1/detections/run?limit=0").status_code == 422
        assert client.post("/api/v1/detections/run?service=").status_code == 422


def test_upgrade_old_task_rows_and_repeated_initialization(tmp_path):
    path = tmp_path / "legacy.sqlite3"
    # Original tables as used before A4; no lease columns or steps table.
    with get_connection(path) as connection:
        connection.executescript("""
        CREATE TABLE incidents (
            id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, service TEXT NOT NULL,
            status TEXT NOT NULL, severity TEXT NOT NULL, first_seen_at TEXT NOT NULL,
            detected_at TEXT NOT NULL, last_seen_at TEXT NOT NULL, resolved_at TEXT,
            occurrence_count INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL);
        CREATE TABLE tasks (
            id TEXT PRIMARY KEY, incident_id TEXT NOT NULL REFERENCES incidents(id),
            status TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
            attempt INTEGER NOT NULL DEFAULT 0, result_json TEXT, error_code TEXT);
        """)
        stamp = datetime.now(UTC).isoformat()
        connection.execute("INSERT INTO incidents VALUES ('legacy', 'old', 'orders', 'resolved', "
                           "'warning', ?, ?, ?, ?, 1, ?)", [stamp] * 5)
        connection.execute("INSERT INTO tasks VALUES ('legacy-task', 'legacy', 'running', ?, ?, 1, NULL, NULL)",
                           (stamp, stamp))
    initialize_database(path)
    initialize_database(path)
    tasks = TaskService(path)
    assert tasks.get("legacy-task")["status"] == "queued"
    assert tasks.get("legacy-task")["max_attempts"] == 3
    assert Worker(tasks).run_once()
    assert tasks.get("legacy-task")["attempt"] == 2


def test_duplicate_legacy_tasks_fail_upgrade_atomically(tmp_path):
    path = tmp_path / "duplicate.sqlite3"
    initialize_database(path)
    with get_connection(path) as connection:
        stamp = datetime.now(UTC).isoformat()
        connection.execute("DROP INDEX uq_tasks_incident")
        connection.execute("INSERT INTO incidents VALUES ('old', 'x', 'orders', 'resolved', "
                           "'warning', ?, ?, ?, ?, 1, ?)", [stamp] * 5)
        for task_id in ("one", "two"):
            connection.execute("INSERT INTO tasks(id, incident_id, status, created_at, updated_at) "
                               "VALUES (?, 'old', 'succeeded', ?, ?)", (task_id, stamp, stamp))
    with pytest.raises(sqlite3.IntegrityError):
        initialize_database(path)
    with get_connection(path) as connection:
        assert connection.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] == 2
