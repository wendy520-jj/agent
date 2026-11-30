import json
import os
import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.inference.manager import ModelConfig
from app.investigation.report import assess_report, evidence_catalogue, report_prompt
from app.investigation.reviews import ReviewConflict, ReviewService, ReviewSubmission
from app.main import create_app
from app.monitor.incidents import IncidentService
from app.monitor.simulator import MetricSample
from app.persistence.database import get_connection, initialize_database
from app.rag.retrieval import RunbookRetriever
from app.tasks.service import TaskService


ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def setup(tmp_path):
    path = tmp_path / "review.sqlite3"
    initialize_database(path)
    incidents = IncidentService(path)
    at = datetime(2026, 1, 1, tzinfo=UTC)
    incidents.process_sample(MetricSample("orders", "error_rate", 0.2, at))
    incident = incidents.process_sample(MetricSample("orders", "error_rate", 0.2, at + timedelta(seconds=1))).incident
    tasks = TaskService(path)
    task = tasks.enqueue(incident["id"])
    claim = tasks.claim(step_name="investigate")
    # An explicitly saved Mock artifact is a fixture, not a fresh model experiment.
    result = json.loads((ROOT / "reports/a7-diagnosis-draft/demo/no-data.json").read_text(encoding="utf-8"))["task_api"]["result"]
    result.update(task_id=task["id"], attempt=claim.attempt)
    result["graph_state"]["initial_alert"]["event_id"] = incident["id"]
    artifact = result["diagnosis_report"]
    artifact["catalogue"] = evidence_catalogue(result["graph_state"])
    artifact["request_prompt"] = report_prompt(artifact["catalogue"])
    artifact["checks"] = assess_report(artifact["raw_output"], artifact["catalogue"], RunbookRetriever.from_directory())
    assert tasks.finish(claim, result)
    return path, task["id"], ReviewService(path)


def filled(service, task_id):
    body = service.prepare(task_id)["submission_template"]
    review = body["review"]
    review["reviewer"] = "controlled-test-operator"
    for verdict in [review["summary"], *review["conclusions"].values(), *review["citations"].values()]:
        verdict.update(supported=True, rationale="Controlled fixture; not an independent human judgment.")
    return ReviewSubmission.model_validate(body)


def submit(service, task_id, body):
    return service.submit(task_id, body, operator="controlled-test-operator")


def mutate_task(path, mutate):
    with get_connection(path) as connection:
        row = connection.execute("SELECT * FROM tasks").fetchone()
        result = json.loads(row["result_json"])
        mutate(result)
        connection.execute("UPDATE tasks SET result_json=?", (json.dumps(result),))


def test_prepare_never_preapproves_or_writes_and_submission_keeps_task_original(setup):
    path, task_id, service = setup
    before = TaskService(path).get(task_id)
    prepared = service.prepare(task_id)
    assert prepared["submission_template"]["review"]["summary"]["supported"] is None
    with pytest.raises(ValidationError):
        ReviewSubmission.model_validate(prepared["submission_template"])
    assert service.list(task_id)["items"] == []
    record = submit(service, task_id, filled(service, task_id))
    assert record["assessment"]["overall_passed"]
    assert TaskService(path).get(task_id) == before
    output = service.list(task_id)
    assert output["review_status"] == "passed" and output["approval_granted"] is False
    assert output["items"][0]["matches_current_task"]
    assert before["result"]["review_status"] == "needs_review"
    with get_connection(path) as connection:
        assert connection.execute("SELECT status FROM incidents").fetchone()[0] == "open"


def test_rejection_is_persisted_and_correction_is_append_only(setup):
    _, task_id, service = setup
    body = filled(service, task_id)
    citation = next(iter(body.review.citations.values()))
    citation.supported = False
    citation.rationale = "Controlled conditional citation does not support its claim."
    rejected = submit(service, task_id, body)
    assert not rejected["assessment"]["overall_passed"]
    assert rejected["assessment"]["review_status"] == "not_passed"
    accepted = submit(service, task_id, filled(service, task_id))
    output = service.list(task_id)
    assert len(output["items"]) == 2
    assert output["items"][0]["review"] == rejected["review"]
    assert output["latest_current_review_id"] == accepted["id"]


def test_identical_retry_is_idempotent_and_conflicting_review_id_rejected(setup):
    _, task_id, service = setup
    body = filled(service, task_id)
    first = submit(service, task_id, body)
    assert submit(service, task_id, body) == first
    changed = body.model_copy(deep=True)
    changed.review.summary.supported = False
    with pytest.raises(ReviewConflict):
        submit(service, task_id, changed)
    with pytest.raises(ReviewConflict):
        submit(service, "another-task", body)
    assert len(service.list(task_id)["items"]) == 1


def test_two_concurrent_submissions_with_same_id_create_one_record(setup):
    _, task_id, service = setup
    body = filled(service, task_id)
    with ThreadPoolExecutor(max_workers=2) as pool:
        records = list(pool.map(lambda _: submit(service, task_id, body), range(2)))
    assert records[0] == records[1]
    assert len(service.list(task_id)["items"]) == 1


@pytest.mark.parametrize("failure", ["attempt", "binding", "coverage", "operator"])
def test_stale_or_incomplete_or_wrong_operator_review_never_inserts(setup, failure):
    _, task_id, service = setup
    body = filled(service, task_id)
    if failure == "attempt":
        body.expected_attempt += 1
    elif failure == "binding":
        body.review.binding_sha256 = "old"
    elif failure == "coverage":
        body.review.citations = {}
    else:
        body.review.reviewer = "not-the-operator"
    with pytest.raises(ReviewConflict):
        submit(service, task_id, body)
    assert service.list(task_id)["items"] == []


@pytest.mark.parametrize("mutation", ["task_id", "incident", "value", "catalogue", "partial", "error", "kind", "raw"])
def test_task_and_evidence_are_revalidated_not_saved_score_trusted(setup, mutation):
    path, task_id, service = setup
    body = filled(service, task_id)
    def change(result):
        if mutation == "task_id": result["task_id"] = "another"
        elif mutation == "incident": result["graph_state"]["initial_alert"]["event_id"] = str(uuid4())
        elif mutation == "value": result["graph_state"]["initial_alert"]["metrics"][0]["value"] = 999
        elif mutation == "catalogue": result["diagnosis_report"]["catalogue"]["facts"][0]["value"] = 999
        elif mutation == "partial": result["partial"] = True
        elif mutation == "error": result["diagnosis_report"]["error_code"] = "truncated_output"
        elif mutation == "kind": result["kind"] = "evidence_snapshot"
        else: result["diagnosis_report"]["raw_output"] = "not JSON"
    mutate_task(path, change)
    with pytest.raises(ReviewConflict): submit(service, task_id, body)
    assert service.list(task_id)["items"] == []


@pytest.mark.parametrize("status", ["running", "queued", "cancelled", "failed"])
def test_only_succeeded_tasks_are_eligible(setup, status):
    path, task_id, service = setup
    with get_connection(path) as connection: connection.execute("UPDATE tasks SET status=?", (status,))
    with pytest.raises(ReviewConflict): service.prepare(task_id)


def test_runbook_change_blocks_new_submission_but_preserves_historical_review(setup, monkeypatch):
    _, task_id, service = setup
    body = filled(service, task_id)
    first = submit(service, task_id, body)
    monkeypatch.setattr(RunbookRetriever, "from_directory", lambda: RunbookRetriever(()))
    new = body.model_copy(update={"review_id": uuid4()})
    with pytest.raises(ReviewConflict): submit(service, task_id, new)
    assert submit(service, task_id, body) == first  # replay original receipt, not re-grade
    assert service.list(task_id)["scope"] == "saved_report_and_evidence_snapshot"


def test_task_change_between_evaluation_and_insert_rolls_back(setup, monkeypatch):
    path, task_id, service = setup
    body = filled(service, task_id)
    original = service._draft
    def raced(key):
        prepared = original(key)
        with get_connection(path) as connection: connection.execute("UPDATE tasks SET status='cancelled'")
        return prepared
    monkeypatch.setattr(service, "_draft", raced)
    with pytest.raises(ReviewConflict): submit(service, task_id, body)
    assert service.list(task_id)["items"] == []


def test_database_failure_rolls_back_without_changing_task(setup):
    path, task_id, service = setup
    body = filled(service, task_id)
    before = TaskService(path).get(task_id)
    with get_connection(path) as connection:
        connection.execute("CREATE TRIGGER reject_review BEFORE INSERT ON diagnosis_reviews BEGIN SELECT RAISE(ABORT,'failed'); END")
    with pytest.raises(sqlite3.IntegrityError): submit(service, task_id, body)
    assert service.list(task_id)["items"] == [] and TaskService(path).get(task_id) == before


def test_database_rejects_update_delete_and_orphan(setup):
    path, task_id, service = setup
    record = submit(service, task_id, filled(service, task_id))
    for sql in ("UPDATE diagnosis_reviews SET reviewer='overwrite'", "DELETE FROM diagnosis_reviews"):
        with pytest.raises(sqlite3.IntegrityError):
            with get_connection(path) as connection: connection.execute(sql)
    with pytest.raises(sqlite3.IntegrityError):
        with get_connection(path) as connection:
            connection.execute("INSERT INTO diagnosis_reviews SELECT ?, 'missing',attempt,report_binding_sha256,task_result_sha256,submission_sha256,reviewer,created_at,review_json,assessment_json FROM diagnosis_reviews", (str(uuid4()),))
    assert service.list(task_id)["items"][0]["id"] == record["id"]


def test_history_is_not_current_after_task_snapshot_changes(setup):
    path, task_id, service = setup
    submit(service, task_id, filled(service, task_id))
    mutate_task(path, lambda r: r.update(partial=True))
    output = service.list(task_id)
    assert len(output["items"]) == 1 and not output["items"][0]["matches_current_task"]
    assert output["review_status"] == "not_reviewed" and output["latest_current_review_id"] is None


def test_api_only_exposes_read_only_history(setup):
    path, task_id, service = setup
    submit(service, task_id, filled(service, task_id))
    with TestClient(create_app(path, model_config=ModelConfig())) as api:
        response = api.get(f"/api/v1/tasks/{task_id}/reviews")
        assert response.status_code == 200 and len(response.json()["items"]) == 1
        assert response.json()["approval_granted"] is False
        assert api.get('/api/v1/tasks/missing/reviews').status_code == 404
        assert api.post(f"/api/v1/tasks/{task_id}/reviews", json={}).status_code == 405


def test_cli_prepare_submit_list_without_provider_and_without_leaking_errors(setup, tmp_path):
    path, task_id, service = setup
    command = [sys.executable, '-X', 'utf8', '-B', '-m', 'app.investigation.reviews', '--database', str(path), '--task-id', task_id]
    env = dict(os.environ, AIOPS_LLM_ENDPOINT='invalid-url', AIOPS_LLM_API_KEY='DO_NOT_READ_THIS_TEST_VALUE')
    def run(*args): return subprocess.run(command + list(args), cwd=ROOT, env=env, capture_output=True, text=True, encoding='utf-8', timeout=15)
    prepared = run('prepare')
    assert prepared.returncode == 0 and json.loads(prepared.stdout)['submission_template']['review']['summary']['supported'] is None
    payload = tmp_path / 'submission.json'
    payload.write_text(filled(service, task_id).model_dump_json(), encoding='utf-8')
    result = run('submit', '--file', str(payload), '--reviewer', 'controlled-test-operator')
    assert result.returncode == 0 and json.loads(result.stdout)['assessment']['overall_passed']
    assert len(json.loads(run('list').stdout)['items']) == 1
    payload.write_text('{"Authorization": "PRIVATE_BAD_INPUT"}', encoding='utf-8')
    bad = run('submit', '--file', str(payload), '--reviewer', 'controlled-test-operator')
    assert bad.returncode == 2 and 'PRIVATE_BAD_INPUT' not in bad.stderr


def test_additive_upgrade_preserves_old_rows_and_is_repeatable(setup):
    path, task_id, _ = setup
    before = TaskService(path).get(task_id)
    with get_connection(path) as connection:
        connection.execute('DROP TABLE diagnosis_reviews')
    initialize_database(path)
    initialize_database(path)
    assert TaskService(path).get(task_id) == before
    assert ReviewService(path).list(task_id)['items'] == []


def test_failed_upgrade_rolls_back_new_review_table(setup):
    path, _, _ = setup
    with get_connection(path) as connection:
        connection.execute('DROP TABLE diagnosis_reviews')
        connection.execute('ALTER TABLE tasks DROP COLUMN available_at')
    # Force a late migration failure after CREATE TABLE/TRIGGER statements.
    from app.persistence import database
    original = database.TASK_COLUMNS
    database.TASK_COLUMNS = {**original, 'invalid_column': 'NOT VALID SQL !'}
    try:
        with pytest.raises(sqlite3.DatabaseError): initialize_database(path)
    finally:
        database.TASK_COLUMNS = original
    with get_connection(path) as connection:
        assert connection.execute("SELECT name FROM sqlite_master WHERE name='diagnosis_reviews'").fetchone() is None
        assert 'available_at' not in {r['name'] for r in connection.execute('PRAGMA table_info(tasks)')}
    initialize_database(path)
    with get_connection(path) as connection:
        assert connection.execute("SELECT COUNT(*) FROM diagnosis_reviews").fetchone()[0] == 0


def test_assessment_runs_without_holding_database_write_lock(setup, monkeypatch):
    path, task_id, service = setup
    body = filled(service, task_id)
    from app.investigation import reviews
    original = reviews.assess_report
    writes = []
    def checked(*args, **kwargs):
        with get_connection(path) as connection:
            connection.execute("INSERT INTO metric_samples(service,metric,value,observed_at) VALUES ('test','cpu_percent',1,'2026-01-01T00:00:00+00:00')")
        writes.append(True)
        return original(*args, **kwargs)
    monkeypatch.setattr(reviews, 'assess_report', checked)
    record = submit(service, task_id, body)
    assert record['assessment']['overall_passed'] and len(writes) == 2


def test_backup_restore_after_upgrade_preserves_legacy_data(setup, tmp_path):
    path, task_id, _ = setup
    before = TaskService(path).get(task_id)
    with get_connection(path) as connection: connection.execute('DROP TABLE diagnosis_reviews')
    backup = tmp_path / 'pre-review.sqlite3'
    with sqlite3.connect(path) as source, sqlite3.connect(backup) as target: source.backup(target)
    initialize_database(path)
    service = ReviewService(path)
    submit(service, task_id, filled(service, task_id))
    with sqlite3.connect(backup) as source, sqlite3.connect(path) as target: source.backup(target)
    assert TaskService(path).get(task_id) == before
    with get_connection(path) as connection:
        assert connection.execute("SELECT name FROM sqlite_master WHERE name='diagnosis_reviews'").fetchone() is None


def test_demo_preserves_unfilled_template_and_fixture_review_history():
    from app.investigation.review_demo import run_demo
    data = run_demo()
    assert data['prepare']['submission_template']['review']['summary']['supported'] is None
    assert data['first_receipt']['id'] != data['second_receipt']['id']
    assert data['first_receipt'] == data['repeat_receipt']
    assert not data['first_receipt']['assessment']['overall_passed']
    assert data['second_receipt']['assessment']['overall_passed']
    assert data['original_task_unchanged'] and data['incident_status'] == 'open'
    assert not data['history_api']['approval_granted']
