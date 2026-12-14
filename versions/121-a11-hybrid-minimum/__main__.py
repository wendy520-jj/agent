"""Offline integration demo. Run from the checkout with python -m aiops_evidence."""
import argparse
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx
from fastapi.testclient import TestClient

from app.inference.manager import ModelConfig
from app.main import create_app
from app.monitor.incidents import IncidentService
from app.monitor.simulator import MetricSample
from app.persistence.database import initialize_database
from app.tasks.service import TaskService
from aiops_evidence.worker import EvidenceWorker

BOOKS = Path(__file__).resolve().parents[1] / "reports/a11-method-evidence/runbooks"


def demo(*, hybrid=False):
    query = "orders 延迟升高 error_rate 数据库连接 排查方法"
    plans = iter([
        {"action": "call_tool", "tool": "search_runbooks", "parameters": {"query": query, "top_k": 3}},
        {"action": "call_tool", "tool": "query_dependency_metrics", "parameters": {"lookback_minutes": 5}},
        {"action": "finish"},
    ])
    if hybrid:
        query = "orders 服务排查方法"
        plans = iter([
            {"action": "call_tool", "tool": "query_metric_baseline",
             "parameters": {"metric": "error_rate", "lookback_minutes": 5}},
            {"action": "finish"},
        ])
    sent = []

    def mock(request):
        prompt = json.loads(request.content)["messages"][0]["content"]
        if "\nEvidence catalogue: " in prompt:
            sent.append(prompt)
            evidence = json.loads(prompt.split("\nEvidence catalogue: ", 1)[1])
            excerpt = next(q for q in evidence["quote_options"] if q["source_id"] == "orders-downstream#checks")
            reply = {"conclusions": [{"kind": "method", "conclusion_id": "m1",
                      "statement": "同窗核查依赖耗时和超时次数。",
                      "citations": [{k: excerpt[k] for k in ("source_id", "excerpt_id")}]}],
                     "handoff": {"role": "订单服务值班工程师", "actions": ["核查调用链和依赖服务状态。"]}}
        else:
            reply = next(plans)
        return httpx.Response(200, json={"choices": [{"finish_reason": "stop",
                             "message": {"content": json.dumps(reply, ensure_ascii=False)}}]})

    with TemporaryDirectory() as tmp:
        db = Path(tmp) / "demo.db"
        initialize_database(db)
        service = IncidentService(db)
        at = datetime(2026, 1, 1, tzinfo=UTC)
        service.process_sample(MetricSample("orders", "error_rate", .1, at))
        incident = service.process_sample(MetricSample("orders", "error_rate", .2, at + timedelta(seconds=1))).incident
        tasks = TaskService(db)
        task = tasks.enqueue(incident["id"])
        config = ModelConfig(endpoint="https://mock.invalid/chat/completions", model="offline-mock",
                             attempt_timeout=1, total_timeout=2, retries=0, max_output_tokens_limit=2048)
        worker = EvidenceWorker(tasks, model_config=config, model_transport=httpx.MockTransport(mock), runbook_dir=BOOKS, hybrid=hybrid)
        worker.run_once()
        with TestClient(create_app(db, model_config=config)) as api:
            response = api.get("/api/v1/tasks/" + task["id"])
            response.raise_for_status()
            row = response.json()
        result = row["result"]
        evidence = result["program_evidence"]
        traced = [e["request"]["parameters"]["query"] for e in result["graph_state"]["trace"]
                  if e["event"] == "tool_completed" and e["request"]["tool"] == "search_runbooks"]
        if traced != [query] or not sent or any(query in prompt for prompt in sent):
            raise RuntimeError("Trace / report isolation failed")
        actions = [{"source": e.get("source", "model"), "tool": e["request"]["tool"]}
                   for e in result["graph_state"]["trace"] if e["event"] == "tool_completed"]
        return {"actions": actions, "investigation_mode": result["investigation_mode"], "mode": "offline_http_mock", "task_status": row["status"],
                "trace_only_search": traced, "report_contains_search": False,
                "observed": evidence["facts"], "comparisons": evidence["comparison_options"],
                "query_states": evidence["query_states"], "recipient": result["handoff_summary"]["recipient"],
                "review": result["review_status"], "approved": result["approval_granted"]}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--hybrid", action="store_true")
    print(json.dumps(demo(hybrid=parser.parse_args().hybrid), ensure_ascii=False, indent=2))
