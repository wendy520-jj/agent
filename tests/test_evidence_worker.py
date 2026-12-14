import json
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from aiops_evidence.worker import EvidenceWorker
from app.inference.manager import ModelConfig
from aiops_evidence import compact_report as report
from app.monitor.incidents import IncidentService
from app.monitor.simulator import MetricSample
from app.persistence.database import initialize_database
from app.tasks.service import TaskService

ROOT = Path(__file__).resolve().parents[1]
BOOKS = ROOT / "reports/a11-method-evidence/runbooks"
QUERY = "orders 延迟升高 error_rate 数据库连接 排查方法"
NOTE = "planner-only: not a measured fact"


def test_archived_input_removes_hypothesis_without_changing_trace_or_facts():
    cat = json.loads((ROOT / "reports/a11-rule-scope/catalogue.json").read_text(encoding="utf8"))
    before = deepcopy(cat)
    assert QUERY in (ROOT / "reports/a11-rule-scope/prompt.txt").read_text(encoding="utf8")
    prompt = report.prompt(cat)
    assert cat == before and QUERY not in prompt and "query_normalization" not in prompt
    view = report.evidence_view(cat)
    assert view["facts"] == cat["facts"]
    assert view["comparison_options"] == cat["comparison_options"]
    assert view["observations_without_prior_comparison"] == ["alert:0", "alert:1", "tool:2:0", "tool:2:1"]
    assert view["quote_options"] and view["sources"]
    cat["query_states"][-1]["attempts"][0]["parameters"].update(query="poison", metric="poison")
    assert report.prompt(cat) == prompt
    assert report.binding("{}", cat) != report.binding("{}", before)


def exercise(tmp_path, *, query=QUERY, mode="valid", hybrid=False):
    db = tmp_path / "test.db"
    initialize_database(db)
    incidents = IncidentService(db)
    at = datetime(2026, 1, 1, tzinfo=UTC)
    incidents.process_sample(MetricSample("orders", "error_rate", .1, at))
    event = incidents.process_sample(MetricSample("orders", "error_rate", .2, at + timedelta(seconds=1))).incident
    tasks = TaskService(db)
    task = tasks.enqueue(event["id"])
    reports = []
    plans = [
        {"action": "call_tool", "tool": "search_runbooks", "parameters": {"query": query, "top_k": 3}, "notes": [NOTE]},
        {"action": "call_tool", "tool": "query_dependency_metrics", "parameters": {"lookback_minutes": 5}},
        {"action": "finish", "notes": [NOTE]},
    ]
    if mode == "bad_args":
        plans[1] = {"action": "call_tool", "tool": "query_metrics",
                    "parameters": {"metric": NOTE, "start": "invalid", "end": "invalid"}}
    if mode == "planner_failure":
        plans[1] = {"action": "unknown"}
    if hybrid:
        query = "orders 服务排查方法"
        baseline = {"action": "call_tool", "tool": "query_metric_baseline",
                    "parameters": {"metric": "error_rate", "lookback_minutes": 5}}
        if mode == "repeat":
            plans = [plans[1]]
        elif mode == "over":
            plans = [baseline, plans[1]]
        elif mode == "finish":
            plans = [plans[-1]]
        else:
            plans = [baseline, plans[-1]]
    plans = iter(plans)

    async def dependencies(args):
        if mode == "tool_error":
            raise RuntimeError("private backend failure")
        if mode in {"partial", "found"}:
            return [{"service": args.service, "metric": "dependency_latency_ms", "unit": "ms",
                     "source_kind": "simulated_observation", "value": value,
                     "observation_id": f"00000000-0000-0000-0000-{i:012d}",
                     "observed_at": args.end - timedelta(seconds=10 * i)}
                    for i, value in enumerate([201., 108.] if mode == "found" else [201.])]
        return []

    def mock(req):
        prompt = json.loads(req.content)["messages"][0]["content"]
        if "\nEvidence catalogue: " not in prompt:
            if hybrid:
                payload = json.loads(prompt.split("Planning input: ")[1])
                assert payload["remaining_tool_calls"] == 3 - len(payload["tool_evidence"])
                assert [x["tool"] for x in payload["tool_evidence"][:2]] == [
                    "query_dependency_metrics", "search_runbooks"]
            reply = next(plans)
        else:
            reports.append(prompt)
            if mode == "http":
                return httpx.Response(503, text="private server error")
            view = json.JSONDecoder().raw_decode(prompt.split("\nEvidence catalogue: ", 1)[1])[0]
            source = next(q for q in view["quote_options"] if q["source_id"] == "orders-downstream#checks")
            reply = {"conclusions": [{"kind": "method", "conclusion_id": "m", "statement": "同窗核对依赖耗时。",
                      "citations": [{k: source[k] for k in ("source_id", "excerpt_id")}]}],
                     "handoff": {"role": "订单服务值班工程师", "actions": ["补查调用链"]}}
            if mode == "invalid" or (mode == "revision" and len(reports) == 1):
                reply = {}
        return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {"content": json.dumps(reply)}}]})

    config = ModelConfig(endpoint="https://mock.invalid/chat/completions", model="offline-mock",
                         attempt_timeout=1, total_timeout=2, retries=0, max_output_tokens_limit=2048)
    worker = EvidenceWorker(tasks, model_config=config, model_transport=httpx.MockTransport(mock),
                            runbook_dir=BOOKS, dependency_query=dependencies, hybrid=hybrid)
    assert worker.run_once() and not worker.run_once()
    row = TaskService(db).get(task["id"])
    result = row["result"]
    assert not result["approval_granted"] and result["review_status"] == "needs_review"
    assert result["handoff_summary"]["required"] and "diagnosis_report" not in result
    events = [s["result"] for s in row["steps"] if s["name"].startswith("investigation_event_")]
    assert events == result["graph_state"]["trace"]
    assert query in json.dumps(events, ensure_ascii=False)
    assert all(query not in text and NOTE not in text for text in reports)
    return row, reports


@pytest.mark.parametrize("mode", ["valid", "revision", "tool_error"])
def test_worker_persists_separate_program_and_unreviewed_model_outputs(tmp_path, mode):
    row, sent = exercise(tmp_path, mode=mode)
    assert row["status"] == "succeeded", row["error_code"]
    result = row["result"]
    assert len(sent) == (2 if mode == "revision" else 1)
    assert result["call_budget"]["calls"] == 3 + len(sent)
    assert not result["compact_draft"]["accepted"]
    attempts = result["compact_draft"]["attempts"]
    assert [a["request_prompt"] for a in attempts] == sent
    assert attempts[-1]["assessment"]["axes"]["complete_report_contract"] == "pending_review"
    view = result["program_evidence"]
    states = {s["tool"]: s for s in view["query_states"]}
    assert not states["query_metrics"]["queried"]
    assert states["query_dependency_metrics"]["attempts"][0]["availability"] == (
        "unavailable" if mode == "tool_error" else "no_data")
    assert view["observations_without_prior_comparison"] == ["alert:0"]
    assert not view["comparison_options"]
    assert NOTE not in sent[0] and "private backend failure" not in sent[0]


@pytest.mark.parametrize("mode,query,count,code", [
    ("invalid", QUERY, 2, "invalid_compact_draft"),
    ("http", QUERY, 1, "provider_http_503"),
    ("valid", "ZXY987", 0, "missing_method_evidence"),
])
def test_failures_stop_with_evidence_and_no_approval(tmp_path, mode, query, count, code):
    row, sent = exercise(tmp_path, mode=mode, query=query)
    assert row["status"] == "failed" and row["error_code"] == code
    assert row["result"]["program_evidence"]["facts"]
    assert len(sent) == len(row["result"]["compact_draft"]["attempts"]) == count


@pytest.mark.parametrize("mode", ["partial", "found"])
def test_only_distinct_times_support_relative_comparison(tmp_path, mode):
    row, sent = exercise(tmp_path, mode=mode)
    view = row["result"]["program_evidence"]
    assert len(sent) == 1
    assert "alert:0" in view["observations_without_prior_comparison"]
    if mode == "partial":
        assert view["comparison_options"] == []
        assert "tool:1:0" in view["observations_without_prior_comparison"]
    else:
        comparison, = view["comparison_options"]
        assert comparison["relation"] == "higher"
        assert comparison["metric"] == "dependency_latency_ms"
        assert not comparison["proves_sustained_trend"]
        assert not comparison["proves_health_or_root_cause"]


def test_invalid_parameter_values_stay_in_trace_only(tmp_path):
    row, sent = exercise(tmp_path, mode="bad_args")
    assert len(sent) == 1
    view = row["result"]["program_evidence"]
    metrics = next(q for q in view["query_states"] if q["tool"] == "query_metrics")
    attempt, = metrics["attempts"]
    assert attempt["error_code"] == "invalid_parameters" and not attempt["parameters"]


def test_planner_failure_keeps_original_facts(tmp_path):
    row, sent = exercise(tmp_path, mode="planner_failure")
    assert not sent and row["status"] == "failed"
    assert row["result"]["program_evidence"]["facts"][0]["value"] == .2
    assert row["result"]["call_budget"]["calls"] == 2


def test_task_api_demo():
    from aiops_evidence.__main__ import demo
    view = demo()
    assert view["trace_only_search"] == [QUERY] and not view["report_contains_search"]
    assert view["task_status"] == "succeeded" and view["review"] == "needs_review"
    assert not view["approved"]


@pytest.mark.parametrize("mode,availability,items", [
    ("found", "available", 2), ("valid", "no_data", 0),
    ("partial", "available", 1), ("tool_error", "unavailable", 0),
])
def test_hybrid_worker_minimum_evidence(tmp_path, mode, availability, items):
    row, reports = exercise(tmp_path, mode=mode, hybrid=True)
    assert row["status"] == "succeeded" and len(reports) == 1
    result = row["result"]
    assert result["investigation_mode"] == "compact_hybrid"
    graph = result["graph_state"]
    assert graph["tool_calls"] == 3
    completed = [e for e in graph["trace"] if e["event"] == "tool_completed"]
    assert [e.get("source", "model") for e in completed] == [
        "program:orders_minimum_v1", "program:orders_minimum_v1", "model"]
    assert completed[0]["request"]["parameters"]["service"] == "orders"
    assert completed[-1]["request"]["tool"] == "query_metric_baseline"
    dep = graph["evidence"][0]
    assert dep["availability"] == availability and len(dep["items"]) == items
    assert not result["compact_draft"]["accepted"]


@pytest.mark.parametrize("mode,code,count", [
    ("repeat", "repeated_tool_request", 2), ("over", "tool_budget_exhausted", 3),
    ("finish", None, 2),
])
def test_hybrid_keeps_original_limits(tmp_path, mode, code, count):
    row, reports = exercise(tmp_path, mode=mode, hybrid=True)
    assert row["result"]["graph_state"]["tool_calls"] == count
    assert row["status"] == ("failed" if code else "succeeded")
    assert row["error_code"] == code
    assert len(reports) == (0 if code else 1)
