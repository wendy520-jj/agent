"""Append-only local operator review; never a model tool or repair approval."""

import argparse
import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.investigation.report import ReportReview, assess_report, digest, evidence_catalogue
from app.persistence.database import get_connection
from app.rag.retrieval import RunbookRetriever
from app.tasks.service import TaskService


class ReviewConflict(ValueError):
    """The submitted review does not describe the current eligible draft."""


class ReviewSubmission(BaseModel):
    model_config = ConfigDict(extra="forbid")
    review_id: UUID
    expected_attempt: int = Field(strict=True, ge=1)
    review: ReportReview


class ReviewService:
    def __init__(self, database_path: Path):
        self.database_path = database_path

    def _draft(self, task_id: str) -> tuple[dict, dict, RunbookRetriever]:
        task = TaskService(self.database_path).get(task_id)
        result = task["result"]
        if (task["status"] != "succeeded" or not result or result.get("partial") is not False
                or result.get("kind") != "graph_investigation" or result.get("attempt") != task["attempt"]
                or result.get("task_id") != task_id):
            raise ReviewConflict("A completed current investigation draft is required")
        artifact = result.get("diagnosis_report")
        if not artifact or artifact.get("error_code") or artifact.get("finish_reason") != "stop":
            raise ReviewConflict("No completed diagnosis draft")
        try:
            catalogue = evidence_catalogue(result["graph_state"])
            if catalogue["event_id"] != task["incident_id"]:
                raise ReviewConflict("Report targets a different incident")
            if catalogue != artifact["catalogue"]:
                raise ReviewConflict("Stored report catalogue differs from actual investigation")
            retriever = RunbookRetriever.from_directory()
            checks = assess_report(artifact["raw_output"], catalogue, retriever)
        except (KeyError, TypeError, ValueError) as error:
            raise ReviewConflict("Report evidence cannot be verified") from error
        if not checks.get("integrity_passed"):
            raise ReviewConflict("Report integrity or current runbook snapshot is invalid")
        return task, checks, retriever

    def prepare(self, task_id: str) -> dict:
        task, checks, _ = self._draft(task_id)
        def blank():
            return {"supported": None, "rationale": ""}
        return {"task_id": task_id, "attempt": task["attempt"],
            "task_result_sha256": digest(task["result"]),
            "artifact": task["result"]["diagnosis_report"],
            "submission_template": {"review_id": str(uuid4()), "expected_attempt": task["attempt"],
                "review": {"binding_sha256": checks["review_binding_sha256"], "reviewer": "",
                    "summary": blank(),
                    "conclusions": {c["conclusion_id"]: blank() for c in checks["conclusion_checks"]},
                    "citations": {c["citation_id"]: blank() for c in checks["citation_checks"]}}},
            "notice": "Fill every verdict independently; null is deliberately invalid. Review is not repair approval."}

    @staticmethod
    def _record(row: sqlite3.Row) -> dict:
        data = dict(row)
        data["review"] = json.loads(data.pop("review_json"))
        data["assessment"] = json.loads(data.pop("assessment_json"))
        return data

    def submit(self, task_id: str, submission: ReviewSubmission, *, operator: str) -> dict:
        # Identity is the trusted local CLI operator, not the LLM or HTTP body.
        # OS account/file permissions are the trust boundary of this prototype.
        if not operator.strip() or operator != submission.review.reviewer:
            raise ReviewConflict("CLI operator must match the declared reviewer")
        body = submission.model_dump(mode="json")
        submission_hash = digest({"task_id": task_id, "submission": body, "operator": operator})
        review_id = str(submission.review_id)
        def existing(connection):
            row = connection.execute("SELECT * FROM diagnosis_reviews WHERE id = ?", (review_id,)).fetchone()
            if row is not None and row["submission_sha256"] != submission_hash:
                raise ReviewConflict("review_id already used for a different submission")
            return row
        with get_connection(self.database_path) as connection:
            row = existing(connection)
        if row is not None:
            return self._record(row)
        # Recompute all checks outside the SQLite write transaction.
        task, _, retriever = self._draft(task_id)
        if submission.expected_attempt != task["attempt"]:
            raise ReviewConflict("Review targets a stale task attempt")
        artifact = task["result"]["diagnosis_report"]
        checks = assess_report(artifact["raw_output"], artifact["catalogue"], retriever, body["review"])
        if not checks["review_complete"]:
            raise ReviewConflict("Review binding or per-item coverage is incomplete")
        result_hash = digest(task["result"])
        stamp = datetime.now(UTC).isoformat()
        with get_connection(self.database_path) as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = existing(connection)
            if row is not None:
                return self._record(row)
            current = connection.execute("SELECT status, attempt, result_json FROM tasks WHERE id = ?", (task_id,)).fetchone()
            if (current is None or current["status"] != "succeeded" or current["attempt"] != submission.expected_attempt
                    or not current["result_json"] or digest(json.loads(current["result_json"])) != result_hash):
                raise ReviewConflict("Task changed during review; submit nothing")
            connection.execute(
                "INSERT INTO diagnosis_reviews(id,task_id,attempt,report_binding_sha256,task_result_sha256,"
                "submission_sha256,reviewer,created_at,review_json,assessment_json) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (review_id, task_id, task["attempt"], checks["review_binding_sha256"], result_hash,
                 submission_hash, operator, stamp, json.dumps(body["review"], ensure_ascii=False),
                 json.dumps(checks, ensure_ascii=False)))
            row = connection.execute("SELECT * FROM diagnosis_reviews WHERE id = ?", (review_id,)).fetchone()
        return self._record(row)

    def list(self, task_id: str) -> dict:
        # Read the task and all reviews in one snapshot; never change task.result.
        with get_connection(self.database_path) as connection:
            connection.execute("BEGIN")
            task = connection.execute("SELECT status,attempt,result_json FROM tasks WHERE id = ?", (task_id,)).fetchone()
            if task is None:
                raise LookupError("Task not found")
            result_hash = digest(json.loads(task["result_json"])) if task["result_json"] else None
            rows = connection.execute("SELECT * FROM diagnosis_reviews WHERE task_id = ? ORDER BY rowid", (task_id,)).fetchall()
        records = []
        for row in rows:
            record = self._record(row)
            record["matches_current_task"] = (task["status"] == "succeeded" and row["attempt"] == task["attempt"]
                                              and row["task_result_sha256"] == result_hash)
            records.append(record)
        current = [r for r in records if r["matches_current_task"]]
        latest = current[-1] if current else None
        return {"task_id": task_id, "items": records, "latest_current_review_id": latest["id"] if latest else None,
                "review_status": latest["assessment"]["review_status"] if latest else "not_reviewed",
                "scope": "saved_report_and_evidence_snapshot", "approval_granted": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, required=True)
    parser.add_argument("--task-id", required=True)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("prepare")
    commands.add_parser("list")
    submit = commands.add_parser("submit")
    submit.add_argument("--file", type=Path, required=True)
    submit.add_argument("--reviewer", required=True)
    args = parser.parse_args()
    if not args.database.is_file():
        parser.exit(2, "Database must already exist; initialize/upgrade separately after backup.\n")
    service = ReviewService(args.database)
    try:
        if args.command == "prepare":
            result = service.prepare(args.task_id)
        elif args.command == "list":
            result = service.list(args.task_id)
        else:
            if args.file.stat().st_size > 65536:
                raise ValueError("Review file exceeds 64 KiB")
            payload = ReviewSubmission.model_validate_json(args.file.read_text(encoding="utf-8-sig"))
            result = service.submit(args.task_id, payload, operator=args.reviewer)
    except (OSError, LookupError, ValueError, sqlite3.DatabaseError, ValidationError):
        parser.exit(2, "Review rejected: check task, schema, binding, reviewer and database upgrade; no provider was called.\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
