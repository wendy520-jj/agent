"""Run one read-only evidence task at a time: python -m app.worker --once."""

import argparse
import asyncio
import json
import logging
from math import isfinite
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from datetime import datetime

import httpx

from app.core.config import DATABASE_PATH
from app.persistence.database import get_connection, initialize_database
from app.tasks.service import TaskClaim, TaskService
from app.inference.manager import CompatibleProvider, InferenceError, InferenceManager, ModelConfig, ModelSummary
from app.inference.local_probe import MODEL_ALIAS, QWEN_STRUCTURED_ALIASES, LOCAL_MODEL_ALIASES, LocalProbeProvider, require_local
from app.tools.investigation import READ_TOOLS, DependencyQuery, create_registry
from app.tools.registry import ToolContext
from app.rag.retrieval import RunbookRetriever
from app.investigation.inputs import InitialAlert, build_initial_alert, summary_prompt
from app.investigation.graph import GraphLimits, InvestigationGraph
from app.investigation.report import OUTPUT_TOKENS, generate_report


logger = logging.getLogger(__name__)


class RetryableTaskError(Exception):
    """A transient handler failure that is safe to retry."""


class InvestigationTaskError(Exception):
    def __init__(self, result: dict):
        self.result = result
        self.code = result["graph_state"]["stop_reason"] or "investigation_incomplete"
        super().__init__(self.code)


class Worker:
    def __init__(
        self, tasks: TaskService,
        handler: Callable[[TaskClaim], dict[str, object]] | None = None,
        lease_seconds: int = 30, retry_delay: int = 2,
        model_config: ModelConfig | None = None,
        model_transport: httpx.AsyncBaseTransport | None = None,
        handler_budget: float = 20,
        graph_mode: bool = False,
        graph_limits: GraphLimits | None = None,
        dependency_query: Callable[[DependencyQuery], Awaitable[list[dict[str, object]]]] | None = None,
        report_mode: bool = False,
        local_graph: bool = False,
        local_hybrid: bool = False,
    ) -> None:
        if local_hybrid and not local_graph:
            raise ValueError("Hybrid investigation is local-only")
        self.local_hybrid = local_hybrid
        self.tasks = tasks
        if report_mode and not graph_mode:
            raise ValueError("Report mode requires graph_mode")
        if local_graph and not graph_mode:
            raise ValueError("Local graph requires graph_mode")
        if graph_mode:
            if local_graph:
                if model_config is None:
                    raise ValueError("Local graph requires explicit configuration")
                require_local(model_config)
                if model_config.model not in LOCAL_MODEL_ALIASES or model_config.concurrency != 1:
                    raise ValueError("Local graph requires the fixed model alias and concurrency=1")
                if model_transport is not None and not isinstance(model_transport, (httpx.AsyncHTTPTransport, httpx.MockTransport)):
                    raise ValueError("Local graph requires a local HTTP or offline Mock transport")
            elif model_config is None or not isinstance(model_transport, httpx.MockTransport):
                raise ValueError("This integration step requires a model config and HTTP Mock transport")
            if model_config.retries != 0:
                raise ValueError("Graph mode requires retries=0")
            graph_limits = graph_limits or GraphLimits(timeout_seconds=12 if report_mode else 15)
            if local_graph and (model_config.attempt_timeout > model_config.total_timeout
                                or model_config.total_timeout > graph_limits.timeout_seconds):
                raise ValueError("Local model attempt/total budget must fit the graph deadline")
            if graph_limits.timeout_seconds > handler_budget - 4:
                raise ValueError("Reserve time for initial snapshot and progress outside the graph budget")
            if report_mode and (model_config.max_output_tokens_limit < OUTPUT_TOKENS
                                or graph_limits.timeout_seconds + model_config.total_timeout > handler_budget - 4):
                raise ValueError("Report output cap and combined graph/report budgets must fit the handler")
        elif graph_limits is not None or dependency_query is not None:
            raise ValueError("Graph options require graph_mode")
        if model_config is not None:
            if handler is not None:
                raise ValueError("Use a custom handler or a model-backed mode, not both")
            if not isfinite(handler_budget) or handler_budget <= 4 or model_config.total_timeout > handler_budget - 4:
                raise ValueError("Reserve time for tools outside the model-call budget")
            # Reserve bounded SQLite waits, executor shutdown and result commit.
            if lease_seconds <= handler_budget + 10:
                raise ValueError("Model handler budget plus 10s margin must be below lease")
        self.model_config = model_config
        self.model_transport = model_transport
        self.handler_budget = handler_budget
        self.graph_mode, self.graph_limits = graph_mode, graph_limits
        self.dependency_query = dependency_query
        self.report_mode = report_mode
        self.local_graph = local_graph
        default_handler = self.investigate if graph_mode else (
            self.summarize_evidence if model_config is not None else self.collect_evidence)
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

    def _investigation_result(self, claim: TaskClaim, state: dict, *, partial: bool) -> dict:
        result = {"kind": "graph_investigation", "task_id": claim.task_id, "attempt": claim.attempt,
                "partial": partial, "graph_state": state, "review_status": "needs_review",
                "diagnosis_quality": "not_evaluated", "approval_granted": False,
                "execution_mode": "local_cpu_model" if self.local_graph and not isinstance(
                    self.model_transport, httpx.MockTransport) else "http_mock_only"}
        if self.local_hybrid:
            from app.investigation.hybrid import handoff
            result["investigation_mode"] = "local_hybrid"
            result["handoff_summary"] = handoff(state, None)
        return result

    def investigate(self, claim: TaskClaim) -> dict:
        return asyncio.run(self._investigate(claim))

    async def _investigate(self, claim: TaskClaim) -> dict:
        async with asyncio.timeout(self.handler_budget):
            snapshot = await asyncio.to_thread(self.collect_evidence, claim)
            alert = InitialAlert.model_validate(snapshot["initial_alert"])
            retriever = RunbookRetriever.from_directory()
            registry = create_registry(self.tasks.database_path, dependency_query=self.dependency_query, retriever=retriever)

            async def checkpoint(state):
                result = self._investigation_result(claim, state, partial=True)
                return await asyncio.to_thread(self.tasks.save_progress, claim, result, state["trace"])

            async with httpx.AsyncClient(transport=self.model_transport, trust_env=False) as client:
                provider = LocalProbeProvider if self.local_graph else CompatibleProvider
                manager = InferenceManager(provider(self.model_config, client))
                graph = InvestigationGraph(manager, registry, limits=self.graph_limits, history_lookback=self.local_graph, hybrid=self.local_hybrid)
                graph.structured_planning = self.local_graph and self.model_config.model in QWEN_STRUCTURED_ALIASES
                state = await graph.run(alert, task_id=claim.task_id, checkpoint=checkpoint)
                result = self._investigation_result(claim, state, partial=False)
                if state["status"] != "needs_review":
                    raise InvestigationTaskError(result)
                if self.report_mode:
                    # A separate bounded model phase; record its started event
                    # and verify ownership before any report request.
                    state["trace"].append({"phase": "diagnosis_report", "event": "report_model_started"})
                    try:
                        owned = await checkpoint(state)
                    except Exception:
                        state.update(status="failed", stop_reason="progress_persistence_failed")
                        raise InvestigationTaskError(result)
                    if not owned:
                        state.update(status="failed", stop_reason="task_ownership_lost")
                        raise InvestigationTaskError(result)
                    report = await generate_report(manager, state, retriever, claim.task_id, require_health_support=self.local_hybrid)
                    result["diagnosis_report"] = report
                    if self.local_hybrid:
                        from app.investigation.hybrid import handoff
                        result["handoff_summary"] = handoff(state, report)
                    state["trace"].append({"phase": "diagnosis_report", "event": "report_model_completed",
                        "model_call": report["model_call"], "error_code": report["error_code"]})
                    if report["error_code"]:
                        state.update(status="failed", stop_reason=report["error_code"])
                    # Persist the completed report while still owned. finish()
                    # performs the fence check again for the terminal update.
                    partial = {**result, "partial": True}
                    try:
                        owned = await asyncio.to_thread(self.tasks.save_progress, claim, partial, state["trace"])
                    except Exception:
                        state.update(status="failed", stop_reason="progress_persistence_failed")
                        raise InvestigationTaskError(result)
                    if not owned:
                        state.update(status="failed", stop_reason="task_ownership_lost")
                        raise InvestigationTaskError(result)
                    if report["error_code"]:
                        raise InvestigationTaskError(result)
            return result

    def run_once(self) -> bool:
        claim = self.tasks.claim(self.lease_seconds, step_name="investigate" if self.graph_mode else "collect_evidence")
        if claim is None:
            return False
        try:
            result = self.handler(claim)
            # Treat malformed handler output as a task failure, not a crashed Worker.
            if not isinstance(result, dict):
                raise ValueError("Handler must return a dictionary")
            json.dumps(result, allow_nan=False)
        except InvestigationTaskError as error:
            # No automatic graph retry for model/tool errors or exhausted
            # budgets. Persist partial evidence; stale/cancelled owners cannot
            # overwrite another attempt because finish uses the same fence.
            if not self.tasks.finish(claim, result=error.result, error_code=error.code):
                logger.warning("Discarded stale investigation for task %s", claim.task_id)
        except RetryableTaskError:
            logger.warning("Transient failure for task %s attempt %s", claim.task_id, claim.attempt)
            self.tasks.finish(claim, error_code="transient_error", retryable=True,
                              retry_delay=self.retry_delay)
        except InferenceError as error:
            # Provider retries already occurred within the bounded manager call.
            self.tasks.finish(claim, error_code=error.code)
        except TimeoutError:
            # Graph checkpoints remain in task_steps if the outer deadline
            # wins. Preserve its last partial result instead of clearing it.
            partial = None
            if self.graph_mode:
                current = self.tasks.get(claim.task_id)
                if current["attempt"] == claim.attempt:
                    partial = current["result"]
            self.tasks.finish(claim, result=partial, error_code="handler_timeout")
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
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--model-summary", action="store_true", help="Call the configured model service")
    mode.add_argument("--graph-mock", action="store_true", help="Run the graph with offline Mock decisions only")
    mode.add_argument("--graph-report-mock", action="store_true", help="Run the graph and evidence-bound report with offline Mock only")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    initialize_database(args.database)
    config, transport = None, None
    if args.graph_mock or args.graph_report_mock:
        from app.investigation.graph_demo import mock_decision
        from app.investigation.report_mock import report_mode_reply
        config = ModelConfig(endpoint="https://mock.invalid/chat/completions", model="offline-mock",
                             retries=0, attempt_timeout=1, total_timeout=2,
                             max_output_tokens_limit=OUTPUT_TOKENS if args.graph_report_mock else 1024)
        def response(request):
            body = json.loads(request.content)
            prompt = body["messages"][0]["content"]
            decision = report_mode_reply(prompt) if args.graph_report_mock else mock_decision(prompt)
            return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(decision)}, "finish_reason": "stop"}]})
        transport = httpx.MockTransport(response)
    elif args.model_summary:
        config = ModelConfig.from_env()
    worker = Worker(TaskService(args.database), model_config=config, model_transport=transport,
                    graph_mode=args.graph_mock or args.graph_report_mock, report_mode=args.graph_report_mock,
                    lease_seconds=45 if config is not None else 30)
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
