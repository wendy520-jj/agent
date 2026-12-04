"""One neutral alert through a local model, real Worker/LangGraph and read tools.

No environment configuration, model download, remote fallback or task retry.
The observation fixture is synthetic; the LLM decisions are not mocked.
"""

import argparse
import json
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

import httpx

from app.inference.local_probe import BASE_URL, MODEL_ALIAS, QWEN15_ALIAS, DEEPSEEK_ALIAS, LOCAL_MODEL_ALIASES, LocalRuntime
from app.inference.manager import ModelConfig
from app.investigation.graph import GraphLimits
from app.investigation.inputs import build_initial_alert
from app.monitor.incidents import IncidentService
from app.monitor.simulator import MetricSample
from app.persistence.database import get_connection, initialize_database
from app.tasks.service import TaskService
from app.worker import Worker


CONTEXT_TOKENS = 8192
GRAPH_SECONDS = 60
HANDLER_SECONDS = 110
LEASE_SECONDS = 135


def local_investigation_config(*, model: str = MODEL_ALIAS) -> ModelConfig:
    if model not in LOCAL_MODEL_ALIASES:
        raise ValueError("Unknown local model profile")
    return ModelConfig(endpoint=BASE_URL + "/v1/chat/completions", model=model,
                       attempt_timeout=40, total_timeout=45, retries=0, concurrency=1,
                       max_output_tokens_limit=2048, json_output=True,
                       input_usd_per_million=0, output_usd_per_million=0)


def graph_limits() -> GraphLimits:
    return GraphLimits(max_model_calls=3, max_tool_calls=2, timeout_seconds=GRAPH_SECONDS)


class LocalRecordingTransport(httpx.AsyncHTTPTransport):
    """Capture bodies only; fixed destination and four total generation requests."""

    def __init__(self, output: Path, *, inner: httpx.AsyncBaseTransport | None = None, model: str = MODEL_ALIAS):
        if model not in LOCAL_MODEL_ALIASES:
            raise ValueError("Unknown local model profile")
        self.model = model
        super().__init__(retries=0, trust_env=False)
        self.output, self.inner, self.calls = output, inner, []
        self._save()

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if (str(request.url) != BASE_URL + "/v1/chat/completions" or request.method != "POST"
                or "authorization" in request.headers or len(self.calls) >= 4):
            raise httpx.TransportError("Local request boundary rejected")
        body = json.loads(await request.aread())
        if body.get("model") != self.model or body.get("stream") or not 1 <= body.get("max_tokens", 0) <= 2048:
            raise httpx.TransportError("Local model request rejected")
        call = {"index": len(self.calls) + 1, "request": body, "http_status": None,
                "raw_response": None, "error_type": None, "latency_ms": None}
        self.calls.append(call)
        start = perf_counter()
        self._save()
        try:
            response = await (self.inner.handle_async_request(request) if self.inner else
                              super().handle_async_request(request))
            call["http_status"] = response.status_code
            await response.aread()
            call["raw_response"] = response.text
            return response
        except BaseException as error:
            call["error_type"] = type(error).__name__
            raise
        finally:
            call["latency_ms"] = (perf_counter() - start) * 1000
            self._save()

    def _save(self):
        self.output.write_text(json.dumps(self.calls, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    async def aclose(self):
        if self.inner:
            await self.inner.aclose()
        await super().aclose()


async def dependency_records(records: dict, query) -> list[dict]:
    """Synthetic read adapter: failure and absence are actual distinct outcomes."""
    if records.get("dependency_mode") == "failure":
        raise RuntimeError("Synthetic observation source unavailable")
    return [r for r in records["dependency_observations"] if r["service"] == query.service
            and query.start <= datetime.fromisoformat(r["observed_at"]) <= query.end][:query.limit]


def run_local_investigation(output: Path, records: dict, *, model: str = MODEL_ALIAS, hybrid: bool = False) -> dict:
    output.mkdir(parents=True, exist_ok=False)
    config, limits = local_investigation_config(model=model), graph_limits()
    budgets = {"model_attempt_seconds": config.attempt_timeout, "model_total_seconds": config.total_timeout,
        "graph_seconds": GRAPH_SECONDS, "report_seconds": config.total_timeout,
        "handler_seconds": HANDLER_SECONDS, "lease_seconds": LEASE_SECONDS,
        "graph_report_handler_reserve_seconds": HANDLER_SECONDS - GRAPH_SECONDS - config.total_timeout,
        "lease_handler_reserve_seconds": LEASE_SECONDS - HANDLER_SECONDS,
        "context_tokens": CONTEXT_TOKENS, "planning_output_tokens": 512, "report_output_tokens": 2048,
        "runtime": LocalRuntime(context=CONTEXT_TOKENS).model_dump(),
        "max_planning_calls": limits.max_model_calls, "max_tool_calls": limits.max_tool_calls,
        "max_total_generation_calls": 4, "retries": 0,
        "graph_deadline_includes_model_and_tools": True, "lease_renewal": False}
    budgets["history_query_contract"] = {"model_parameters": ["metric", "lookback_minutes"],
        "lookback_minutes_choices": [5, 10, 30], "server_end_offset_microseconds": -1,
        "server_limit": 100, "original_baseline_validation_preserved": True}
    (output / "budgets.json").write_text(json.dumps(budgets, indent=2) + "\n", encoding="utf-8")
    (output / "config.json").write_text(json.dumps(config.model_dump(mode="json", exclude={"api_key"}), indent=2) + "\n", encoding="utf-8")
    transport = LocalRecordingTransport(output / "model-calls.json", model=model)
    with TemporaryDirectory(prefix="aiops-local-graph-") as temp:
        path = Path(temp) / "one-investigation.sqlite3"
        initialize_database(path)
        at, service = datetime.fromisoformat(records["alert_at"]), records["service"]
        value = next(r["value"] for r in records["alert_samples"] if r["metric"] == "error_rate")
        incidents = IncidentService(path)
        incidents.process_sample(MetricSample(service, "error_rate", value, at - timedelta(seconds=1)))
        incident = incidents.process_sample(MetricSample(service, "error_rate", value, at)).incident
        with get_connection(path) as connection:
            connection.executemany("INSERT INTO metric_samples(service,metric,value,observed_at) VALUES (?,?,?,?)",
                [(r["service"], r["metric"], r["value"], r["observed_at"])
                 for r in records["alert_samples"] + records["historical_samples"]])
        alert = build_initial_alert(event_id=incident["id"], service=service, alert_at=at, samples=records["alert_samples"])
        (output / "initial-alert.json").write_text(alert.model_dump_json(indent=2) + "\n", encoding="utf-8")

        async def dependency(query):
            return await dependency_records(records, query)

        tasks = TaskService(path)
        task = tasks.enqueue(incident["id"])
        worker = Worker(tasks, graph_mode=True, report_mode=True, local_graph=True, local_hybrid=hybrid,
                        model_config=config, model_transport=transport, graph_limits=limits,
                        handler_budget=HANDLER_SECONDS, lease_seconds=LEASE_SECONDS, dependency_query=dependency)
        start = perf_counter()
        claimed = worker.run_once()
        task = tasks.get(task["id"])
        result = task["result"] or {}
        state = result.get("graph_state", {})
        report = result.get("diagnosis_report")
        if hybrid:
            from app.investigation.hybrid import handoff
            (output / "handoff.json").write_text(json.dumps(result.get("handoff_summary") or handoff(state, report),
                ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        with get_connection(path) as connection:
            incident_status = connection.execute("SELECT status FROM incidents WHERE id=?", (incident["id"],)).fetchone()[0]
        outcome = {"mode": "real_local_cpu_model_with_synthetic_observations", "claimed": claimed,
            "task": task, "elapsed_s": perf_counter() - start, "incident_status": incident_status,
            "remote_model_calls": 0, "local_generation_calls": len(transport.calls), "provider_fee_usd": 0,
            "business_diagnosis_passed": False, "manual_review_status": "pending",
            "diagnosis_generated": bool(report and report.get("raw_output") is not None),
            "temporary_database_removed_after_export": True}
        for name, value in [("outcome.json", outcome), ("trace.json", state.get("trace", [])),
                            ("diagnosis.json", report or {"raw_output": None, "not_generated_reason": task["error_code"]})]:
            (output / name).write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        if report and report.get("raw_output") is not None:
            (output / "diagnosis-raw.txt").write_text(report["raw_output"], encoding="utf-8")
        if hybrid:
            from app.tasks.view import task_view
            (output / "user-view.json").write_text(json.dumps(task_view(task), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return outcome


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--records", type=Path, default=Path(__file__).resolve().parents[2] / "tests/fixtures/a7_observation_records.json")
    parser.add_argument("--profile", choices=["qwen", "qwen15", "deepseek"], default="qwen")
    parser.add_argument("--hybrid", action="store_true")
    args = parser.parse_args()
    outcome = run_local_investigation(args.output, json.loads(args.records.read_text(encoding="utf-8")),
        model={"deepseek": DEEPSEEK_ALIAS, "qwen15": QWEN15_ALIAS, "qwen": MODEL_ALIAS}[args.profile], hybrid=args.hybrid)
    if args.hybrid:
        from app.tasks.view import task_view
        print(json.dumps(task_view(outcome["task"]), ensure_ascii=False, indent=2))
        return 0 if outcome["task"]["status"] == "succeeded" else 2
    print(json.dumps({"task_status": outcome["task"]["status"], "error_code": outcome["task"]["error_code"],
        "local_generation_calls": outcome["local_generation_calls"], "diagnosis_generated": outcome["diagnosis_generated"],
        "business_diagnosis_passed": False, "remote_model_calls": 0}))
    return 0 if outcome["task"]["status"] == "succeeded" else 2


if __name__ == "__main__":
    raise SystemExit(main())
