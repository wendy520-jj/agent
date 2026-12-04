"""Run a real LangGraph with HTTP Mock decisions and real read-only tools only."""

import argparse
import asyncio
import json
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx

from app.inference.manager import CompatibleProvider, InferenceManager, ModelConfig
from app.investigation.graph import InvestigationGraph
from app.investigation.inputs import build_initial_alert
from app.persistence.database import get_connection, initialize_database
from app.tools.investigation import create_registry


def mock_decision(prompt: str) -> dict:
    """Controlled routing policy, NOT an experiment in LLM diagnosis quality."""
    alert = json.loads(prompt.rsplit("Initial alert: ", 1)[1])
    results = []
    if "Tool results: " in prompt:
        results = json.loads(prompt.split("Tool results: ", 1)[1].split("\n", 1)[0])
    if not results:
        return {"action": "call_tool", "tool": "query_dependency_metrics", "parameters": {
            "service": alert["service"], "start": alert["alert_at"], "end": alert["alert_at"]}}
    if len(results) == 1:
        if results[0]["availability"] == "no_data":
            return {"action": "call_tool", "tool": "search_runbooks", "parameters": {
                "service": alert["service"], "query": "服务告警 错误率 延迟 排查"}}
        at = datetime.fromisoformat(alert["alert_at"])
        return {"action": "call_tool", "tool": "query_metric_baseline", "parameters": {
            "service": alert["service"], "metric": "latency_ms",
            "start": (at - timedelta(minutes=10)).isoformat(), "end": (at - timedelta(seconds=1)).isoformat()}}
    return {"action": "finish", "notes": ["已记录实际查询结果；无数据保持未知，结论待人工复核。"]}


async def run_demo(records: dict) -> tuple[dict, str]:
    alert = build_initial_alert(event_id=records["event_id"], service=records["service"],
        alert_at=datetime.fromisoformat(records["alert_at"]), samples=records["alert_samples"])
    outcomes, diagram = {}, ""
    with TemporaryDirectory(prefix="aiops-graph-") as temporary:
        for name, available in (("found", True), ("no-data", False)):
            path = Path(temporary) / (name + ".sqlite3")
            initialize_database(path)
            if available:
                with get_connection(path) as connection:
                    connection.executemany(
                        "INSERT INTO metric_samples(service,metric,value,observed_at) VALUES (?,?,?,?)",
                        [(r["service"], r["metric"], r["value"], r["observed_at"]) for r in records["historical_samples"]])

            async def dependency_source(query):
                return [r for r in records["dependency_observations"] if r["service"] == query.service
                        and query.start <= datetime.fromisoformat(r["observed_at"]) <= query.end][:query.limit]

            registry = create_registry(path, dependency_query=dependency_source if available else None)
            requests = []
            def response(request):
                body = json.loads(request.content)
                requests.append(body)  # Body only, no Authorization or cookies.
                decision = mock_decision(body["messages"][0]["content"])
                return httpx.Response(200, json={"model": "offline-mock", "choices": [{"message": {
                    "content": json.dumps(decision, ensure_ascii=False)}, "finish_reason": "stop"}]})

            # Configuration never reads real credentials or endpoint variables.
            config = ModelConfig(endpoint="https://mock.invalid/chat/completions", model="offline-mock",
                                 retries=0, attempt_timeout=1, total_timeout=2)
            async with httpx.AsyncClient(transport=httpx.MockTransport(response), trust_env=False) as client:
                graph = InvestigationGraph(InferenceManager(CompatibleProvider(config, client)), registry)
                state = await graph.run(alert)
                diagram = graph.compiled.get_graph().draw_mermaid()
            outcomes[name] = {"mode": "offline_http_mock_with_actual_langgraph", "real_model_api_calls": 0,
                "token_and_cost_measurement": "not_measured_mock_responses_omit_usage",
                "decision_policy": "Controlled mock reads only the current prompt and visible tool results",
                "model_requests": requests, "state": state,
                "diagnosis_quality": "not_evaluated", "worker_integration": False, "checkpointing": False}
    return outcomes, diagram


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--records", type=Path, default=Path("tests/fixtures/a7_observation_records.json"))
    parser.add_argument("--output", type=Path, default=Path("reports/a7-minimal-langgraph/demo"))
    args = parser.parse_args()
    if args.output.exists():
        parser.error("Output already exists; choose a new review directory")
    records = json.loads(args.records.read_text(encoding="utf-8"))
    outcomes, diagram = asyncio.run(run_demo(records))
    args.output.mkdir(parents=True, exist_ok=False)
    for name, result in outcomes.items():
        (args.output / (name + ".json")).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    (args.output / "graph.mmd").write_text(diagram, encoding="utf-8")
    print(json.dumps({name: {"status": r["state"]["status"], "stop_reason": r["state"]["stop_reason"],
        "model_calls": r["state"]["model_calls"], "tool_calls": r["state"]["tool_calls"],
        "tools": [e["tool"] for e in r["state"]["evidence"]]} for name, r in outcomes.items()}, ensure_ascii=False))


if __name__ == "__main__":
    main()
