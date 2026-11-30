"""Incident -> queued task -> graph Worker -> persisted task API, offline only."""

import argparse
import json
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx
from fastapi.testclient import TestClient

from app.inference.manager import ModelConfig
from app.investigation.graph_demo import mock_decision
from app.main import create_app
from app.monitor.incidents import IncidentService
from app.monitor.simulator import MetricSample
from app.persistence.database import get_connection, initialize_database
from app.tasks.service import TaskService
from app.worker import Worker
from app.investigation.report_mock import report_mode_reply
from app.investigation.report import OUTPUT_TOKENS


def run_demo(records: dict, *, with_report: bool = False) -> dict:
    outcomes = {}
    at = datetime.fromisoformat(records["alert_at"])
    with TemporaryDirectory(prefix="aiops-worker-graph-") as temporary:
        for name, available in (("found", True), ("no-data", False)):
            path = Path(temporary) / (name + ".sqlite3")
            initialize_database(path)
            service = IncidentService(path)
            service.process_sample(MetricSample(records["service"], "error_rate", records["alert_samples"][0]["value"], at - timedelta(seconds=1)))
            incident = service.process_sample(MetricSample(records["service"], "error_rate", records["alert_samples"][0]["value"], at)).incident
            with get_connection(path) as connection:
                rows = records["alert_samples"] + (records["historical_samples"] if available else [])
                connection.executemany("INSERT INTO metric_samples(service,metric,value,observed_at) VALUES (?,?,?,?)",
                    [(r["service"], r["metric"], r["value"], r["observed_at"]) for r in rows])
            tasks = TaskService(path)
            task = tasks.enqueue(incident["id"])
            requests, progress_seen_during_model = [], []
            def response(request):
                body = json.loads(request.content)
                requests.append(body)
                current = tasks.get(task["id"])
                progress_seen_during_model.append({"status": current["status"], "attempt": current["attempt"],
                    "partial": current["result"]["partial"], "persisted_model_starts": current["result"]["graph_state"]["model_calls"],
                    "persisted_event_count": len([s for s in current["steps"] if s["name"].startswith("investigation_event_")])})
                prompt = body["messages"][0]["content"]
                decision = report_mode_reply(prompt) if with_report else mock_decision(prompt)
                return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(decision)}, "finish_reason": "stop"}]})
            async def dependency(query):
                return [r for r in records["dependency_observations"] if r["service"] == query.service
                        and query.start <= datetime.fromisoformat(r["observed_at"]) <= query.end][:query.limit]
            config = ModelConfig(endpoint="https://mock.invalid/chat/completions", model="offline-mock", retries=0,
                                 attempt_timeout=1, total_timeout=2,
                                 max_output_tokens_limit=OUTPUT_TOKENS if with_report else 1024)
            worker = Worker(tasks, graph_mode=True, model_config=config, model_transport=httpx.MockTransport(response),
                            dependency_query=dependency if available else None, lease_seconds=45, report_mode=with_report)
            assert worker.run_once()
            with TestClient(create_app(path, model_config=config)) as api:
                task_response = api.get("/api/v1/tasks/" + task["id"])
                incident_response = api.get("/api/v1/incidents?service=" + records["service"])
            assert task_response.status_code == incident_response.status_code == 200
            outcomes[name] = {"mode": "offline_mock_worker_with_actual_sqlite_and_task_api",
                "real_model_api_calls": 0, "token_cost": "not_measured_mock_responses_omit_usage",
                "model_requests": requests, "progress_seen_during_model": progress_seen_during_model,
                "task_api": task_response.json(), "incident_api": incident_response.json(),
                "limits": {"graph_seconds": worker.graph_limits.timeout_seconds,
                           "handler_seconds": worker.handler_budget, "lease_seconds": worker.lease_seconds},
                "graph_resume_supported": False, "recovery_mode": "whole_task_retry_after_lease_expiry"}
    return outcomes


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--records", type=Path, default=Path("tests/fixtures/a7_observation_records.json"))
    parser.add_argument("--output", type=Path, default=Path("reports/a7-worker-investigation/demo"))
    parser.add_argument("--with-report", action="store_true", help="Enable the additional offline diagnosis-draft phase")
    args = parser.parse_args()
    if args.output.exists():
        parser.error("Output exists; preserve history and choose another directory")
    outcomes = run_demo(json.loads(args.records.read_text(encoding="utf-8")), with_report=args.with_report)
    args.output.mkdir(parents=True, exist_ok=False)
    for name, data in outcomes.items():
        (args.output / (name + ".json")).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({name: {"task_status": d["task_api"]["status"],
        "graph_status": d["task_api"]["result"]["graph_state"]["status"],
        "persisted_steps": len(d["task_api"]["steps"]), "mock_requests": len(d["model_requests"])}
        for name, d in outcomes.items()}, ensure_ascii=False))


if __name__ == "__main__":
    main()
