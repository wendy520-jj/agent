import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.inference.manager import ModelConfig
from app.investigation.report import digest, evidence_catalogue
from app.monitor.incidents import IncidentService
from app.monitor.simulator import MetricSample
from app.notifications import NotificationService, draft_notification, record_notification
from app.persistence.database import get_connection, initialize_database
from app.tasks.service import TaskService


ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def setup(tmp_path):
    path = tmp_path / 'notifications.sqlite3'
    initialize_database(path)
    sample = json.loads((ROOT / 'reports/a7-diagnosis-draft/demo/no-data.json').read_text(encoding='utf-8'))['task_api']['result']
    at = datetime.fromisoformat(sample['graph_state']['initial_alert']['alert_at'])
    incidents = IncidentService(path)
    for offset in (-1, 0): incidents.process_sample(MetricSample('orders','error_rate',0.18,at+timedelta(seconds=offset)))
    clock = [datetime.now(UTC)]
    tasks = TaskService(path, clock=lambda: clock[0])
    claim = tasks.claim(step_name='investigate')
    def result_for(current):
        result = deepcopy(sample)
        result.update(task_id=current.task_id, attempt=current.attempt)
        result['graph_state']['initial_alert']['event_id'] = current.incident_id
        result['diagnosis_report']['catalogue'] = evidence_catalogue(result['graph_state'])
        return result
    return path, tasks, claim, result_for, clock


def test_completed_draft_records_minimal_unreviewed_snapshot_without_changing_result(setup):
    path, tasks, claim, result_for, _ = setup
    result = result_for(claim)
    assert tasks.finish(claim, result)
    output = NotificationService(path).list(claim.task_id)
    assert len(output['items']) == 1 and output['external_delivery_performed'] is False
    item = output['items'][0]
    assert item['status'] == 'recorded' and item['channel'] == 'local_record'
    assert item['matches_current_task']
    payload = item['payload']
    assert payload['review_status'] == 'needs_review' and payload['approval_granted'] is False
    assert payload['task_result_sha256'] == digest(result)
    assert set(payload) == {'task_id','incident_id','attempt','service','subject','summary','summary_source',
                            'review_status','approval_granted','task_result_sha256','report_binding_sha256'}
    assert tasks.get(claim.task_id)['result'] == result
    with get_connection(path) as connection:
        assert connection.execute('SELECT status FROM incidents').fetchone()[0] == 'open'


def test_repeated_and_concurrent_finish_cannot_duplicate_notification(setup):
    path, tasks, claim, result_for, _ = setup
    result = result_for(claim)
    with ThreadPoolExecutor(max_workers=2) as pool:
        finished = list(pool.map(lambda _: tasks.finish(claim, result), range(2)))
    assert sorted(finished) == [False, True]
    assert not tasks.finish(claim, result)
    assert len(NotificationService(path).list(claim.task_id)['items']) == 1


def test_notification_failure_rolls_back_task_result_steps_and_lease(setup):
    path, tasks, claim, result_for, _ = setup
    before = tasks.get(claim.task_id)
    with get_connection(path) as connection:
        connection.execute("CREATE TRIGGER fail_notification BEFORE INSERT ON notification_records BEGIN SELECT RAISE(ABORT,'failure'); END")
    with pytest.raises(sqlite3.IntegrityError): tasks.finish(claim, result_for(claim))
    assert tasks.get(claim.task_id) == before
    assert NotificationService(path).list(claim.task_id)['items'] == []
    with get_connection(path) as connection: connection.execute('DROP TRIGGER fail_notification')
    assert tasks.finish(claim, result_for(claim))
    assert len(NotificationService(path).list(claim.task_id)['items']) == 1


@pytest.mark.parametrize('error', ['invalid_report_structure','truncated_output','handler_timeout'])
def test_failed_task_never_creates_draft_notification(setup, error):
    path, tasks, claim, result_for, _ = setup
    assert tasks.finish(claim, result_for(claim), error_code=error)
    assert tasks.get(claim.task_id)['status'] == 'failed'
    assert NotificationService(path).list(claim.task_id)['items'] == []


@pytest.mark.parametrize('kind', ['evidence_snapshot','model_evidence_summary','graph_without_report'])
def test_other_worker_modes_do_not_create_notifications(setup, kind):
    path, tasks, claim, result_for, _ = setup
    result = result_for(claim)
    if kind == 'graph_without_report': result.pop('diagnosis_report')
    else: result = {'kind':kind}
    assert tasks.finish(claim, result)
    assert tasks.get(claim.task_id)['status'] == 'succeeded'
    assert NotificationService(path).list(claim.task_id)['items'] == []


def test_cancelled_claim_cannot_record_notification(setup):
    path, tasks, claim, result_for, _ = setup
    tasks.cancel(claim.task_id)
    assert not tasks.finish(claim, result_for(claim))
    assert NotificationService(path).list(claim.task_id)['items'] == []


def test_expired_attempt_does_not_notify_and_new_owner_records_own_attempt(setup):
    path, tasks, old, result_for, clock = setup
    clock[0] += timedelta(seconds=31)
    assert not tasks.finish(old, result_for(old))
    current = tasks.claim(step_name='investigate')
    assert current.attempt == 2 and current.task_id == old.task_id
    assert tasks.finish(current, result_for(current))
    assert not tasks.finish(old, result_for(old))
    records = NotificationService(path).list(old.task_id)['items']
    assert len(records) == 1 and records[0]['attempt'] == 2


@pytest.mark.parametrize('mutation', ['task','attempt','partial','event','catalogue','schema','checks'])
def test_inconsistent_notification_payload_rejected_before_completing_task(setup, mutation):
    path, tasks, claim, result_for, _ = setup
    result = result_for(claim)
    if mutation == 'task': result['task_id'] = 'wrong'
    elif mutation == 'attempt': result['attempt'] += 1
    elif mutation == 'partial': result['partial'] = True
    elif mutation == 'event': result['graph_state']['initial_alert']['event_id'] = '11111111-1111-4111-8111-111111111111'
    elif mutation == 'catalogue': result['diagnosis_report']['catalogue']['facts'][0]['value'] = 999
    elif mutation == 'schema': result['diagnosis_report']['raw_output'] = 'bad'
    else: result['diagnosis_report']['checks']['parsed']['summary'] = 'not the actual draft'
    with pytest.raises(ValueError): tasks.finish(claim,result)
    assert tasks.get(claim.task_id)['status'] == 'running'
    assert NotificationService(path).list(claim.task_id)['items'] == []


def test_notification_never_inherits_alleged_approval_or_review_success(setup):
    _, _, claim, result_for, _ = setup
    result = result_for(claim)
    result.update(approval_granted=True,review_status='passed')
    result['diagnosis_report']['checks'].update(overall_passed=True,review_status='passed')
    payload = draft_notification(result,task_id=claim.task_id,incident_id=claim.incident_id,attempt=claim.attempt)
    assert payload['approval_granted'] is False and payload['review_status'] == 'needs_review'


def test_notification_rows_are_append_only_and_conflicting_payload_rolls_back(setup):
    path, tasks, claim, result_for, _ = setup
    result = result_for(claim)
    tasks.finish(claim,result)
    original = NotificationService(path).list(claim.task_id)['items'][0]
    for sql in ('DELETE FROM notification_records',"UPDATE notification_records SET status='recorded'"):
        with pytest.raises(sqlite3.IntegrityError):
            with get_connection(path) as connection: connection.execute(sql)
    payload = deepcopy(original['payload'])
    with get_connection(path) as connection:
        assert record_notification(connection,payload,original['created_at']) == original['id']
    payload['summary'] = 'conflicting'
    with pytest.raises(ValueError):
        with get_connection(path) as connection: record_notification(connection,payload,original['created_at'])
    assert NotificationService(path).list(claim.task_id)['items'][0] == original


def test_notification_read_api_and_service_bounds(setup):
    from app.main import create_app
    path,tasks,claim,result_for,_ = setup
    tasks.finish(claim,result_for(claim))
    with TestClient(create_app(path,model_config=ModelConfig())) as api:
        route = f'/api/v1/tasks/{claim.task_id}/notifications'
        assert len(api.get(route).json()['items']) == 1
        assert api.get(route+'?limit=0').status_code == 422
        assert api.get(route+'?limit=101').status_code == 422
        assert api.get('/api/v1/tasks/missing/notifications').status_code == 404
        assert api.post(route,json={}).status_code == 405
    for limit in (0,101,True):
        with pytest.raises(ValueError): NotificationService(path).list(claim.task_id,limit)


def test_upgrade_is_additive_idempotent_and_does_not_backfill_old_task(setup):
    path,tasks,claim,result_for,_ = setup
    tasks.finish(claim,result_for(claim))
    before = tasks.get(claim.task_id)
    with get_connection(path) as connection: connection.execute('DROP TABLE notification_records')
    initialize_database(path)
    initialize_database(path)
    assert tasks.get(claim.task_id) == before
    assert NotificationService(path).list(claim.task_id)['items'] == []


def test_late_upgrade_failure_rolls_back_notification_ddl(setup,monkeypatch):
    path,tasks,claim,_,_ = setup
    before = tasks.get(claim.task_id)
    with get_connection(path) as connection: connection.execute('DROP TABLE notification_records')
    from app.persistence import database
    monkeypatch.setattr(database,'TASK_COLUMNS',{**database.TASK_COLUMNS,'invalid_column':'NOT VALID SQL !'})
    with pytest.raises(sqlite3.DatabaseError): initialize_database(path)
    assert tasks.get(claim.task_id) == before
    with get_connection(path) as connection:
        assert connection.execute("SELECT name FROM sqlite_master WHERE name='notification_records'").fetchone() is None


def test_restoring_backup_retains_pre_notification_schema_and_task(setup,tmp_path):
    path,tasks,claim,_,_ = setup
    before = tasks.get(claim.task_id)
    with get_connection(path) as connection: connection.execute('DROP TABLE notification_records')
    backup = tmp_path/'pre-notifications.sqlite3'
    with sqlite3.connect(path) as source,sqlite3.connect(backup) as target: source.backup(target)
    initialize_database(path)
    with sqlite3.connect(backup) as source,sqlite3.connect(path) as target: source.backup(target)
    assert tasks.get(claim.task_id) == before
    with get_connection(path) as connection:
        assert connection.execute("SELECT name FROM sqlite_master WHERE name='notification_records'").fetchone() is None


def test_history_matches_current_snapshot_and_survives_new_service(setup):
    path,tasks,claim,result_for,_ = setup
    tasks.finish(claim,result_for(claim))
    before = NotificationService(path).list(claim.task_id)
    assert NotificationService(path).list(claim.task_id) == before
    with get_connection(path) as connection:
        result = tasks.get(claim.task_id)['result']
        result['partial'] = True
        connection.execute('UPDATE tasks SET result_json=? WHERE id=?',(json.dumps(result),claim.task_id))
    after = NotificationService(path).list(claim.task_id)
    assert not after['items'][0]['matches_current_task']
    assert after['items'][0]['payload'] == before['items'][0]['payload']


def test_actual_mock_worker_records_notification_before_review_and_never_updates_it():
    from app.investigation.review_demo import run_demo
    data = run_demo()
    assert len(data['notification_before_review']['items']) == 1
    assert data['notification_before_review'] == data['notifications_api']
    record = data['notifications_api']['items'][0]
    assert record['status'] == 'recorded' and record['matches_current_task']
    assert record['payload']['review_status'] == 'needs_review'
    assert data['history_api']['review_status'] == 'passed'  # controlled review fixture only
    assert record['created_at'] <= data['first_receipt']['created_at']
    assert not record['payload']['approval_granted']
    assert data['original_task_unchanged'] and data['incident_status'] == 'open'
