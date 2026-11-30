"""Run one read-only evidence task at a time: python -m app.worker --once."""

import argparse
import asyncio
import json
import logging
from math import isfinite
import time
from collections.abc import Callable
from pathlib import Path
from datetime import datetime

import httpx

from app.core.config import DATABASE_PATH
from app.persistence.database import get_connection, initialize_database
from app.tasks.service import TaskClaim, TaskService
from app.inference.manager import CompatibleProvider, InferenceError, InferenceManager, ModelConfig, ModelSummary
from app.tools.investigation import READ_TOOLS, create_registry
from app.tools.registry import ToolContext
from app.rag.retrieval import RunbookRetriever
from app.investigation.inputs import InitialAlert, build_initial_alert, summary_prompt


logger = logging.getLogger(__name__)


class RetryableTaskError(Exception):
    """A transient handler failure that is safe to retry."""


class Worker:
    def __init__(
        self, tasks: TaskService,
        handler: Callable[[TaskClaim], dict[str, object]] | None = None,
        lease_seconds: int = 30, retry_delay: int = 2,
        model_config: ModelConfig | None = None,
        model_transport: httpx.AsyncBaseTransport | None = None,
        handler_budget: float = 20,
    ) -> None:
        self.tasks = tasks
        if model_config is not None:
            if handler is not None:
                raise ValueError("Use a custom handler or the model summary, not both")
            if not isfinite(handler_budget) or handler_budget <= 4 or model_config.total_timeout > handler_budget - 4:
                raise ValueError("Reserve time for tools outside the model-call budget")
            # Reserve bounded SQLite waits, executor shutdown and result commit.
            if lease_seconds <= handler_budget + 10:
                raise ValueError("Model handler budget plus 10s margin must be below lease")
        self.model_config = model_config
        self.model_transport = model_transport
        self.handler_budget = handler_budget
        default_handler = self.summarize_evidence if model_config is not None else self.collect_evidence
        self.handler = handler if handler is not None else default_handler
        self.lease_seconds = lease_seconds
        self.retry_delay = retry_delay

    def collect_evidence(self, claim: TaskClaim) -> dict[str, object]:
        with get_connection(self.tasks.database_path) as connection:
            row = connection.execute(
                "SELECT i.id, i.service, i.status, i.first_seen_at, i.detected_at, i.last_seen_at, "
                "e.evidence_json FROM incidents i LEFT JOIN incident_evidence e ON e.incident_id = i.id "
                "WHERE i.id = ?", (claim.incident_id,),
            ).fetchone()
            samples = []
            if row is not None:
                samples = [dict(sample) for sample in connection.execute(
                    "SELECT service, metric, value, observed_at FROM metric_samples "
                    "WHERE service = ? AND observed_at = ? ORDER BY id",
                    (row["service"], row["detected_at"]),
                ).fetchall()]
        if row is None:
            raise ValueError("Incident no longer exists")
        facts = dict(row)
        raw_evidence = facts.pop("evidence_json")
        facts["evidence"] = json.loads(raw_evidence) if raw_evidence else None
        # Original alert-time rows only. The latest incident evidence may be
        # from a later update; it must not travel back into the initial alert.
        by_metric = {sample["metric"]: sample for sample in samples}
        evidence = facts["evidence"]
        if evidence and evidence["observed_at"] == facts["detected_at"]:
            by_metric.setdefault(evidence["metric"], {"service": facts["service"], "metric": evidence["metric"],
                "value": evidence["observed_value"], "observed_at": evidence["observed_at"]})
        alert = build_initial_alert(event_id=facts["id"], service=facts["service"],
                                    alert_at=datetime.fromisoformat(facts["detected_at"]), samples=by_metric.values())
        # Raw incident remains a server-side snapshot, never serialize it into
        # a model prompt. The model-facing contract is the separate projection.
        return {"kind": "evidence_snapshot", "incident": facts, "initial_alert": alert.model_dump(mode="json")}

    def summarize_evidence(self, claim: TaskClaim) -> dict[str, object]:
        return asyncio.run(self._summarize_evidence(claim))

    async def _summarize_evidence(self, claim: TaskClaim) -> dict[str, object]:
        async with asyncio.timeout(self.handler_budget):
            snapshot = await asyncio.to_thread(self.collect_evidence, claim)
            incident = snapshot["incident"]
            alert = InitialAlert.model_validate(snapshot["initial_alert"])
            context = ToolContext(incident["service"], READ_TOOLS)
            retriever = RunbookRetriever.from_directory()
            registry = create_registry(self.tasks.database_path, retriever=retriever)
            metrics = await registry.execute("query_metrics", {
                "service": incident["service"], "metric": "error_rate",
                "start": incident["first_seen_at"], "end": incident["last_seen_at"],
            }, context)
            runbooks = await registry.execute("search_runbooks", {
                "service": incident["service"], "query": "服务告警 指标 错误率 排查",
            }, context)
            # Existing Worker is a fixed-tool post-query summary, not an
            # initial Agent turn. A future graph uses initial_prompt(alert)
            # first and obtains these results only by explicit tool execution.
            prompt = summary_prompt(alert, metrics, runbooks)
            async with httpx.AsyncClient(transport=self.model_transport, trust_env=False) as client:
                manager = InferenceManager(CompatibleProvider(self.model_config, client))
                output = await manager.generate(prompt, output_model=ModelSummary, task_id=claim.task_id)
            citation_checks = retriever.check_citations(output.parsed["citations"], runbooks.items,
                                                        incident["service"])
            if any(not check["valid"] for check in citation_checks):
                raise InferenceError("invalid_citation")
            return {"kind": "model_evidence_summary", "summary": output.parsed,
                    "initial_alert": alert.model_dump(mode="json"),
                    "model_call": output.record.model_dump(),
                    "citation_checks": citation_checks,
                    "corpus_sha256": retriever.corpus_sha256,
                    "tool_calls": [metrics.model_dump(), runbooks.model_dump()]}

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
        except InferenceError as error:
            # Provider retries already occurred within the bounded manager call.
            self.tasks.finish(claim, error_code=error.code)
        except TimeoutError:
            self.tasks.finish(claim, error_code="handler_timeout")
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
    parser.add_argument("--model-summary", action="store_true", help="Call the configured model service")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    initialize_database(args.database)
    worker = Worker(TaskService(args.database),
                    model_config=ModelConfig.from_env() if args.model_summary else None,
                    lease_seconds=45 if args.model_summary else 30)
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
