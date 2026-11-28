"""Run one read-only evidence task at a time: python -m app.worker --once."""

import argparse
import json
import logging
import time
from collections.abc import Callable
from pathlib import Path

from app.core.config import DATABASE_PATH
from app.persistence.database import get_connection, initialize_database
from app.tasks.service import TaskClaim, TaskService


logger = logging.getLogger(__name__)


class RetryableTaskError(Exception):
    """A transient handler failure that is safe to retry."""


class Worker:
    def __init__(
        self, tasks: TaskService,
        handler: Callable[[TaskClaim], dict[str, object]] | None = None,
        lease_seconds: int = 30, retry_delay: int = 2,
    ) -> None:
        self.tasks = tasks
        self.handler = handler if handler is not None else self.collect_evidence
        self.lease_seconds = lease_seconds
        self.retry_delay = retry_delay

    def collect_evidence(self, claim: TaskClaim) -> dict[str, object]:
        with get_connection(self.tasks.database_path) as connection:
            row = connection.execute(
                "SELECT i.id, i.service, i.status, i.first_seen_at, i.detected_at, i.last_seen_at, "
                "e.evidence_json FROM incidents i LEFT JOIN incident_evidence e ON e.incident_id = i.id "
                "WHERE i.id = ?", (claim.incident_id,),
            ).fetchone()
        if row is None:
            raise ValueError("Incident no longer exists")
        facts = dict(row)
        raw_evidence = facts.pop("evidence_json")
        facts["evidence"] = json.loads(raw_evidence) if raw_evidence else None
        return {"kind": "evidence_snapshot", "incident": facts}

    def run_once(self) -> bool:
        claim = self.tasks.claim(self.lease_seconds)
        if claim is None:
            return False
        try:
            result = self.handler(claim)
            # Treat malformed handler output as a task failure, not a crashed Worker.
            if not isinstance(result, dict):
                raise ValueError("Handler must return a dictionary")
            json.dumps(result, allow_nan=False)
        except RetryableTaskError:
            logger.warning("Transient failure for task %s attempt %s", claim.task_id, claim.attempt)
            self.tasks.finish(claim, error_code="transient_error", retryable=True,
                              retry_delay=self.retry_delay)
        except Exception:
            logger.exception("Task %s attempt %s failed", claim.task_id, claim.attempt)
            self.tasks.finish(claim, error_code="handler_error")
        else:
            if not self.tasks.finish(claim, result=result):
                logger.warning("Discarded stale result for task %s", claim.task_id)
        return True


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, default=DATABASE_PATH)
    parser.add_argument("--once", action="store_true", help="Execute at most one ready task")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    initialize_database(args.database)
    worker = Worker(TaskService(args.database))
    if args.once:
        worker.run_once()
        return
    try:
        while True:
            if not worker.run_once():
                time.sleep(1)
    except KeyboardInterrupt:
        logger.info("Worker stopped")


if __name__ == "__main__":
    main()
