import json
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from app.core.config import DATABASE_PATH
from app.persistence.database import get_connection
from app.notifications import draft_notification, record_notification


def utc_now() -> datetime:
    return datetime.now(UTC)


def enqueue_investigation(connection: sqlite3.Connection, incident_id: str, now: str) -> str:
    """Use the caller's transaction so event and task commit together."""
    existing = connection.execute(
        "SELECT id FROM tasks WHERE incident_id = ?", (incident_id,)
    ).fetchone()
    if existing:
        return existing["id"]
    incident = connection.execute("SELECT id FROM incidents WHERE id = ?", (incident_id,)).fetchone()
    if incident is None:
        raise LookupError("Incident not found")
    task_id = str(uuid4())
    connection.execute(
        "INSERT INTO tasks(id, incident_id, status, created_at, updated_at, available_at) "
        "VALUES (?, ?, 'queued', ?, ?, ?)", (task_id, incident_id, now, now, now),
    )
    return task_id


@dataclass(frozen=True, slots=True)
class TaskClaim:
    task_id: str
    incident_id: str
    attempt: int
    token: str


class TaskService:
    def __init__(self, database_path: Path = DATABASE_PATH, clock: Callable[[], datetime] = utc_now):
        self.database_path = database_path
        self.clock = clock

    def _now(self) -> datetime:
        now = self.clock()
        if now.utcoffset() is None:
            raise ValueError("Clock must return timezone-aware time")
        return now.astimezone(UTC)

    def enqueue(self, incident_id: str) -> dict[str, object]:
        with get_connection(self.database_path) as connection:
            connection.execute("BEGIN IMMEDIATE")
            task_id = enqueue_investigation(connection, incident_id, self._now().isoformat())
        return self.get(task_id)

    def get(self, task_id: str) -> dict[str, object]:
        with get_connection(self.database_path) as connection:
            connection.execute("BEGIN")
            row = connection.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
            if row is None:
                raise LookupError("Task not found")
            steps = connection.execute(
                "SELECT attempt, name, status, started_at, finished_at, result_json, error_code "
                "FROM task_steps WHERE task_id = ? ORDER BY attempt, id", (task_id,),
            ).fetchall()
        task = dict(row)
        # Lease tokens are internal fencing credentials, not API response data.
        task.pop("lease_token")
        raw_result = task.pop("result_json")
        task["result"] = json.loads(raw_result) if raw_result else None
        task["steps"] = []
        for step_row in steps:
            step = dict(step_row)
            raw_result = step.pop("result_json")
            step["result"] = json.loads(raw_result) if raw_result else None
            task["steps"].append(step)
        return task

    def detail(self, task_id: str, *, include_draft: bool = False) -> dict:
        """Public read view; internal get() retains original audit/approval input."""
        from app.tasks.view import task_view
        from math import isfinite
        task = self.get(task_id)
        rule = None
        if (task.get("result") or {}).get("investigation_mode") == "local_hybrid":
            with get_connection(self.database_path) as connection:
                connection.execute("BEGIN")
                current = connection.execute("SELECT result_json FROM tasks WHERE id=?", (task_id,)).fetchone()
                row = connection.execute("SELECT d.* FROM detector_states d JOIN incidents i "
                    "ON i.fingerprint=d.fingerprint AND i.service=d.service "
                    "WHERE i.id=?", (task["incident_id"],)).fetchone()
                if (row is not None and json.loads(current["result_json"] or "null") == task["result"]
                        and task["result"]["graph_state"]["initial_alert"]["event_id"] == task["incident_id"]):
                    config = json.loads(row["rule_json"])
                    threshold = config.get("threshold")
                    if type(threshold) in (int, float) and isfinite(threshold):
                        rule = {"metric": row["metric"], "rule_id": row["rule_id"],
                            "threshold": threshold, "observed_at": row["last_observed_at"],
                            "service": row["service"], "source": "sqlite:detector_states/current_persisted_rule",
                            "scope": "current rule matched to service/metric/rule and observation time"}
        return task_view(task, rule=rule, include_draft=include_draft)

    def claim(self, lease_seconds: int = 30, *, step_name: str = "collect_evidence") -> TaskClaim | None:
        if type(lease_seconds) is not int or lease_seconds < 1:
            raise ValueError("Lease duration must be a positive integer")
        if step_name not in ("collect_evidence", "investigate"):
            raise ValueError("Unsupported worker step")
        with get_connection(self.database_path) as connection:
            connection.execute("BEGIN IMMEDIATE")
            now = self._now()
            stamp = now.isoformat()
            expired = connection.execute(
                "SELECT id, attempt, max_attempts FROM tasks WHERE status = 'running' "
                "AND lease_expires_at <= ?", (stamp,),
            ).fetchall()
            for row in expired:
                status = "queued" if row["attempt"] < row["max_attempts"] else "failed"
                connection.execute(
                    "UPDATE tasks SET status = ?, updated_at = ?, available_at = ?, "
                    "lease_token = NULL, lease_expires_at = NULL, error_code = 'lease_expired' "
                    "WHERE id = ?", (status, stamp, stamp, row["id"]),
                )
                connection.execute(
                    "UPDATE task_steps SET status = 'interrupted', finished_at = ?, "
                    "error_code = 'lease_expired' WHERE task_id = ? AND status = 'running'",
                    (stamp, row["id"]),
                )
            # Imported queued rows that have exhausted retries must terminate.
            connection.execute(
                "UPDATE tasks SET status = 'failed', error_code = 'attempts_exhausted', updated_at = ? "
                "WHERE status = 'queued' AND attempt >= max_attempts", (stamp,),
            )
            row = connection.execute(
                "SELECT * FROM tasks WHERE status = 'queued' AND "
                "(available_at IS NULL OR available_at <= ?) ORDER BY created_at, id LIMIT 1", (stamp,),
            ).fetchone()
            if row is None:
                return None
            token = str(uuid4())
            attempt = row["attempt"] + 1
            connection.execute(
                "UPDATE tasks SET status = 'running', attempt = ?, updated_at = ?, lease_token = ?, "
                "lease_expires_at = ?, result_json = NULL WHERE id = ?",
                (attempt, stamp, token, (now + timedelta(seconds=lease_seconds)).isoformat(), row["id"]),
            )
            connection.execute(
                "INSERT INTO task_steps(task_id, attempt, name, status, started_at) "
                "VALUES (?, ?, ?, 'running', ?)", (row["id"], attempt, step_name, stamp),
            )
            return TaskClaim(row["id"], row["incident_id"], attempt, token)

    def save_progress(self, claim: TaskClaim, result: dict, events: list[dict]) -> bool:
        """Short fenced transaction; persisted trace entries are append-only.

        The progress snapshot survives in task_steps when a lease expires. A
        later claim clears only tasks.result_json for the new attempt.
        """
        if len(events) > 64 or any(not isinstance(event, dict) for event in events):
            raise ValueError("Invalid investigation trace")
        result_json = json.dumps(result, ensure_ascii=False, allow_nan=False, sort_keys=True)
        event_json = [json.dumps(event, ensure_ascii=False, allow_nan=False, sort_keys=True) for event in events]
        with get_connection(self.database_path) as connection:
            connection.execute("BEGIN IMMEDIATE")
            stamp = self._now().isoformat()
            owned = connection.execute(
                "SELECT id FROM tasks WHERE id=? AND status='running' AND lease_token=? "
                "AND attempt=? AND lease_expires_at>?", (claim.task_id, claim.token, claim.attempt, stamp),
            ).fetchone()
            if owned is None:
                return False
            existing = connection.execute(
                "SELECT name,result_json FROM task_steps WHERE task_id=? AND attempt=? "
                "AND name GLOB 'investigation_event_*' ORDER BY name", (claim.task_id, claim.attempt),
            ).fetchall()
            if len(existing) > len(events) or any(
                row["name"] != f"investigation_event_{index:03d}" or row["result_json"] != event_json[index]
                for index, row in enumerate(existing)
            ):
                raise ValueError("Persisted investigation events cannot be rewritten")
            for index in range(len(existing), len(events)):
                connection.execute(
                    "INSERT INTO task_steps(task_id,attempt,name,status,started_at,finished_at,result_json) "
                    "VALUES (?,?,?,'recorded',?,?,?)",
                    (claim.task_id, claim.attempt, f"investigation_event_{index:03d}", stamp, stamp, event_json[index]),
                )
            connection.execute(
                "INSERT INTO task_steps(task_id,attempt,name,status,started_at,result_json) "
                "VALUES (?,?,'investigation_progress','running',?,?) "
                "ON CONFLICT(task_id,attempt,name) DO UPDATE SET result_json=excluded.result_json",
                (claim.task_id, claim.attempt, stamp, result_json),
            )
            connection.execute("UPDATE tasks SET updated_at=?, result_json=? WHERE id=?",
                               (stamp, result_json, claim.task_id))
            return True

    def finish(
        self, claim: TaskClaim, result: dict[str, object] | None = None,
        error_code: str | None = None, retryable: bool = False, retry_delay: int = 2,
    ) -> bool:
        if type(retry_delay) is not int or retry_delay < 0:
            raise ValueError("Retry delay must be a nonnegative integer")
        result_json = json.dumps(result, ensure_ascii=False, allow_nan=False) if result is not None else None
        notification = draft_notification(result, task_id=claim.task_id, incident_id=claim.incident_id,
                                          attempt=claim.attempt) if error_code is None else None
        with get_connection(self.database_path) as connection:
            connection.execute("BEGIN IMMEDIATE")
            now = self._now()
            stamp = now.isoformat()
            row = connection.execute(
                "SELECT * FROM tasks WHERE id = ? AND status = 'running' AND lease_token = ? "
                "AND attempt = ? AND lease_expires_at > ?",
                (claim.task_id, claim.token, claim.attempt, stamp),
            ).fetchone()
            if row is None:
                return False
            if row['incident_id'] != claim.incident_id:
                return False
            status = "succeeded"
            if error_code is not None:
                status = "queued" if retryable and row["attempt"] < row["max_attempts"] else "failed"
            connection.execute(
                "UPDATE tasks SET status = ?, updated_at = ?, available_at = ?, result_json = ?, "
                "error_code = ?, lease_token = NULL, lease_expires_at = NULL WHERE id = ?",
                (status, stamp, (now + timedelta(seconds=retry_delay)).isoformat(), result_json,
                 error_code, claim.task_id),
            )
            connection.execute(
                "UPDATE task_steps SET status = ?, finished_at = ?, result_json = ?, error_code = ? "
                "WHERE task_id = ? AND attempt = ? AND status = 'running'",
                ("succeeded" if error_code is None else "failed", stamp, result_json, error_code,
                 claim.task_id, claim.attempt),
            )
            if notification is not None:
                record_notification(connection, notification, stamp)
            return True

    def cancel(self, task_id: str) -> dict[str, object]:
        with get_connection(self.database_path) as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute("SELECT status FROM tasks WHERE id = ?", (task_id,)).fetchone()
            if row is None:
                raise LookupError("Task not found")
            if row["status"] in ("succeeded", "failed"):
                raise ValueError("A completed task cannot be cancelled")
            stamp = self._now().isoformat()
            connection.execute(
                "UPDATE tasks SET status = 'cancelled', updated_at = ?, lease_token = NULL, "
                "lease_expires_at = NULL WHERE id = ?", (stamp, task_id),
            )
            connection.execute(
                "UPDATE task_steps SET status = 'cancelled', finished_at = ? "
                "WHERE task_id = ? AND status = 'running'", (stamp, task_id),
            )
        return self.get(task_id)
