import asyncio
import json
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from pydantic import ValidationError

from app.inference.manager import InferenceManager, ModelConfig
from app.investigation.inputs import InitialAlert, build_initial_alert, initial_prompt, tool_evidence
from app.investigation.offline_examples import make_examples
from app.monitor.incidents import IncidentService
from app.monitor.simulator import MetricSample
from app.persistence.database import get_connection, initialize_database
from app.tasks.service import TaskService
from app.tools.investigation import READ_TOOLS, create_registry
from app.tools.registry import ToolContext
from app.worker import Worker


ROOT = Path(__file__).resolve().parents[1]
RECORDS = ROOT / "tests/fixtures/a7_observation_records.json"


@pytest.fixture
def records():
    return json.loads(RECORDS.read_text(encoding="utf-8"))


def alert_for(records):
    return build_initial_alert(event_id=records["event_id"], service=records["service"],
        alert_at=datetime.fromisoformat(records["alert_at"]), samples=records["alert_samples"])


@pytest.mark.parametrize("private_label", ["downstream_timeout", "database_connections", "orders_error_rate"])
def test_initial_input_is_identical_when_private_answers_change(records, private_label):
    baseline = initial_prompt(alert_for(records))
    for sample in records["alert_samples"]:
        sample.update(fixture_id=private_label, scenario_id=private_label,
                      scenario_name=private_label, reason="答案是" + private_label,
                      description="confirmed root cause: " + private_label,
                      expected_diagnosis=private_label, dependency_timeout_count=12)
    alert = alert_for(records)
    assert initial_prompt(alert) == baseline
    assert set(alert.model_dump()) == {"event_id", "service", "alert_at", "metrics"}
    assert all(set(row) == {"metric", "value", "unit", "observed_at"} for row in alert.model_dump()["metrics"])
    assert private_label not in baseline
    assert all(word not in baseline for word in ("fixture_id", "scenario_id", "root cause", "1420", "mean", "runbooks"))


@pytest.mark.parametrize("mutation", ["label_id", "extra_top_field", "future", "wrong_service", "dependency_initial", "duplicate", "boolean"])
def test_initial_contract_rejects_unsafe_or_inconsistent_input(records, mutation):
    if mutation == "label_id":
        records["event_id"] = "a7-downstream-timeout-v1"
    elif mutation == "extra_top_field":
        data = alert_for(records).model_dump()
        with pytest.raises(ValidationError):
            InitialAlert.model_validate({**data, "description": "答案是下游超时"})
        return
    elif mutation == "future":
        records["alert_samples"][0]["observed_at"] = "2026-11-30T00:00:00Z"
    elif mutation == "wrong_service":
        records["alert_samples"][0]["service"] = "payments"
    elif mutation == "dependency_initial":
        records["alert_samples"][0]["metric"] = "dependency_latency_ms"
    elif mutation == "duplicate":
        records["alert_samples"][1] = deepcopy(records["alert_samples"][0])
    else:
        records["alert_samples"][0]["value"] = True
    with pytest.raises(ValueError):
        alert_for(records)


def test_no_initial_observations_remain_absent_not_filled_from_centers(records):
    records["alert_samples"] = []
    assert alert_for(records).metrics == []
    assert "1500" not in initial_prompt(alert_for(records))


def test_found_and_no_data_are_separate_queries_with_identical_initial_input(records, monkeypatch):
    async def no_model(*args, **kwargs):
        pytest.fail("No model API call is allowed in this step")
    monkeypatch.setattr(InferenceManager, "generate", no_model)
    examples = asyncio.run(make_examples(records))
    found, empty = examples["found"], examples["no-data"]
    assert found["model_initial"] == empty["model_initial"]
    assert len(found["explicit_tool_requests"]) == 4
    assert found["after_tool_queries"][0]["availability"] == "available"
    assert [row["value"] for row in found["after_tool_queries"][0]["items"]] == [1420, 12]
    assert [row["items"][0]["mean"] for row in found["after_tool_queries"][1:]] == pytest.approx([0.01, 90, 24])
    assert all(row["items"][0]["sample_count"] == 2 for row in found["after_tool_queries"][1:])
    assert all(row["items"][0]["reference_kind"] == "historical_reference_not_verified_healthy" for row in found["after_tool_queries"][1:])
    assert all(row["availability"] == "no_data" and row["items"] == [] for row in empty["after_tool_queries"])
    assert found["model_api_calls"] == empty["model_api_calls"] == 0


@pytest.mark.parametrize("mutation", ["label_field", "label_as_source", "label_as_id", "wrong_unit", "string_value", "cross_service", "outside_window", "duplicate", "too_many"])
def test_dependency_tool_does_not_forward_untrusted_backend_data(records, tmp_path, mutation):
    rows = deepcopy(records["dependency_observations"])
    if mutation == "label_field":
        rows[0]["diagnosis"] = "confirmed downstream_timeout"
    elif mutation == "label_as_source":
        rows[0]["source_kind"] = "downstream_timeout"
    elif mutation == "label_as_id":
        rows[0]["observation_id"] = "downstream-timeout-row"
    elif mutation == "wrong_unit":
        rows[0]["unit"] = "count"
    elif mutation == "string_value":
        rows[0]["value"] = "1420 ms"
    elif mutation == "cross_service":
        rows[0]["service"] = "payments"
    elif mutation == "outside_window":
        rows[0]["observed_at"] = "2027-01-01T00:00:00Z"
    elif mutation == "duplicate":
        rows[1] = deepcopy(rows[0])
    else:
        rows *= 2
    async def backend(_):
        return rows
    async def run():
        registry = create_registry(tmp_path / "unused.sqlite3", dependency_query=backend)
        result = await registry.execute("query_dependency_metrics", {"service": "orders",
            "start": records["alert_at"], "end": records["alert_at"], "limit": 2}, ToolContext("orders", READ_TOOLS))
        assert result.error_code == "invalid_tool_output"
        assert result.items == []
        assert "confirmed downstream_timeout" not in json.dumps(tool_evidence(result))
    asyncio.run(run())


@pytest.mark.parametrize("tool", ["query_dependency_metrics", "query_metric_baseline"])
def test_missing_data_is_empty_and_scope_permissions_apply(records, tmp_path, tool):
    path = tmp_path / "absent.sqlite3"
    async def run():
        registry = create_registry(path)
        params = {"service": "orders", **records["reference_window"]}
        if tool == "query_metric_baseline":
            params.update(metric="latency_ms", alert_at=records["alert_at"])
        result = await registry.execute(tool, params, ToolContext("orders", READ_TOOLS))
        assert tool_evidence(result)["availability"] == "no_data"
        assert result.items == []
        assert not path.exists()
        assert (await registry.execute(tool, params, ToolContext("payments", READ_TOOLS))).error_code == "service_scope_denied"
        assert (await registry.execute(tool, params, ToolContext("orders", frozenset()))).error_code == "permission_denied"
        assert (await registry.execute(tool, {**params, "scenario_id": "downstream_timeout"}, ToolContext("orders", READ_TOOLS))).error_code == "invalid_parameters"
    asyncio.run(run())


@pytest.mark.parametrize("end", ["2026-11-29T00:00:00Z", "2026-11-30T00:00:00Z"])
def test_baseline_cannot_include_alert_or_future_observations(records, tmp_path, end):
    async def run():
        result = await create_registry(tmp_path / "unused.sqlite3").execute("query_metric_baseline", {
            "service": "orders", "metric": "latency_ms", "alert_at": records["alert_at"],
            "start": records["reference_window"]["start"], "end": end}, ToolContext("orders", READ_TOOLS))
        assert result.error_code == "invalid_parameters"
    asyncio.run(run())


def test_baseline_reads_only_matching_historical_rows_without_using_fault_labels(records, tmp_path):
    path = tmp_path / "reference.sqlite3"
    initialize_database(path)
    with get_connection(path) as connection:
        connection.executemany(
            "INSERT INTO metric_samples(service,metric,value,observed_at,scenario_id) VALUES (?,?,?,?,?)", [
                ("orders", "latency_ms", 88, "2026-11-28T23:55:00+00:00", "downstream_timeout"),
                ("orders", "latency_ms", 92, "2026-11-28T23:56:00+00:00", "database_connections"),
                ("payments", "latency_ms", 9000, "2026-11-28T23:56:00+00:00", None),
                ("orders", "error_rate", 0.9, "2026-11-28T23:56:00+00:00", None),
                ("orders", "latency_ms", 9000, records["alert_at"], None),
            ])
    async def run():
        registry = create_registry(path)
        params = {"service": "orders", "metric": "latency_ms", "alert_at": records["alert_at"], **records["reference_window"]}
        result = await registry.execute("query_metric_baseline", params, ToolContext("orders", READ_TOOLS))
        assert result.status == "success"
        assert result.items[0]["sample_count"] == 2
        assert result.items[0]["mean"] == 90
        assert "scenario_id" not in result.model_dump_json()
        with get_connection(path) as connection:
            connection.execute("UPDATE metric_samples SET scenario_id='orders_error_rate'")
        second = await registry.execute("query_metric_baseline", params, ToolContext("orders", READ_TOOLS))
        assert result.items == second.items
    asyncio.run(run())


def test_explicit_zero_observation_is_available_not_missing(records, tmp_path):
    row = deepcopy(records["dependency_observations"][1])
    row["value"] = 0
    async def backend(_):
        return [row]
    async def run():
        registry = create_registry(tmp_path / "unused.sqlite3", dependency_query=backend)
        result = await registry.execute("query_dependency_metrics", {"service": "orders",
            "start": records["alert_at"], "end": records["alert_at"]}, ToolContext("orders", READ_TOOLS))
        assert tool_evidence(result)["availability"] == "available"
        assert result.items[0]["value"] == 0
    asyncio.run(run())


def test_worker_uses_original_alert_and_drops_raw_reason_from_model_prompt(tmp_path):
    path = tmp_path / "worker.sqlite3"
    initialize_database(path)
    start = datetime(2026, 1, 1, tzinfo=UTC)
    service = IncidentService(path)
    service.process_sample(MetricSample("orders", "error_rate", 0.1, start, "orders_error_rate"))
    incident = service.process_sample(MetricSample("orders", "error_rate", 0.2, start + timedelta(seconds=1), "orders_error_rate")).incident
    # Actual alert-time row; later evidence contains a poisoned diagnostic note.
    with get_connection(path) as connection:
        connection.execute("INSERT INTO metric_samples(service,metric,value,observed_at,scenario_id) VALUES ('orders','error_rate',0.2,?,'orders_error_rate')",
                           ((start + timedelta(seconds=1)).isoformat(),))
    service.process_sample(MetricSample("orders", "error_rate", 0.3, start + timedelta(seconds=2), "orders_error_rate"))
    with get_connection(path) as connection:
        row = connection.execute("SELECT evidence_json FROM incident_evidence WHERE incident_id=?", (incident["id"],)).fetchone()
        data = json.loads(row["evidence_json"])
        data.update(reason="PRIVATE_EXPECTED_CAUSE", scenario_id="orders_error_rate", description="PRIVATE_EXPECTED_CAUSE")
        connection.execute("UPDATE incident_evidence SET evidence_json=? WHERE incident_id=?", (json.dumps(data), incident["id"]))
    captured = []
    def mock_response(request):
        prompt = json.loads(request.content)["messages"][0]["content"]
        captured.append(prompt)
        evidence = json.loads(prompt.split("Evidence: ", 1)[1])
        assert "incident" not in evidence
        assert evidence["initial_alert"]["metrics"][0]["value"] == 0.2
        assert evidence["initial_alert"]["alert_at"] == (start + timedelta(seconds=1)).isoformat().replace("+00:00", "Z")
        assert "PRIVATE_EXPECTED_CAUSE" not in prompt and "scenario_id" not in prompt
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps({
            "observations": ["待调查"], "missing_evidence": ["根因未确定"], "citations": []})}}]})
    tasks = TaskService(path)
    task = tasks.enqueue(incident["id"])
    worker = Worker(tasks, model_config=ModelConfig(), lease_seconds=45, model_transport=httpx.MockTransport(mock_response))
    assert worker.run_once()
    assert tasks.get(task["id"])["status"] == "succeeded"
    assert len(captured) == 1
