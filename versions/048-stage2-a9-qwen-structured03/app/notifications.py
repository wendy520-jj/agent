"""Local notification records only: no dispatcher, delivery or repair approval."""

import json
import sqlite3
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

from app.investigation.report import DiagnosisDraft, digest, evidence_catalogue
from app.persistence.database import get_connection


def draft_notification(result: dict | None, *, task_id: str, incident_id: str, attempt: int) -> dict | None:
    """Pure preparation before entering the task's completion transaction.

    Only the Worker-produced, completed structured-report path emits a record.
    This is not another semantic scorer: every notification remains unreviewed.
    """
    if not result or result.get('kind') != 'graph_investigation' or 'diagnosis_report' not in result:
        return None
    artifact = result['diagnosis_report']
    if (result.get('task_id') != task_id or result.get('attempt') != attempt or result.get('partial') is not False
            or result['graph_state']['status'] != 'needs_review' or artifact.get('error_code')
            or artifact.get('finish_reason') != 'stop'):
        raise ValueError('Notification requires the completed current report')
    draft = DiagnosisDraft.model_validate_json(artifact['raw_output'])
    catalogue = evidence_catalogue(result['graph_state'])
    if catalogue['event_id'] != incident_id or catalogue != artifact['catalogue']:
        raise ValueError('Notification report and event evidence differ')
    # The producer already checked integrity. Do not propagate any alleged
    # semantic verdict or approval from the model/handler into this message.
    checks = artifact.get('checks') or {}
    if (checks.get('structure_passed') is not True or checks.get('integrity_passed') is not True
            or checks.get('parsed') != draft.model_dump()):
        raise ValueError('Notification requires a structurally verified draft')
    return {'task_id': task_id, 'incident_id': incident_id, 'attempt': attempt, 'service': catalogue['service'],
            'subject': '调查报告草稿已生成（待复核）', 'summary': draft.summary,
            'summary_source': 'model_draft_untrusted_text', 'review_status': 'needs_review',
            'approval_granted': False, 'task_result_sha256': digest(result),
            'report_binding_sha256': digest({'draft': draft.model_dump(), 'catalogue': catalogue})}


def record_notification(connection: sqlite3.Connection, payload: dict, stamp: str) -> str:
    """Caller must hold the same transaction that completes the owned task."""
    notification_id = str(uuid5(NAMESPACE_URL, f"aiops://notification/{payload['task_id']}/{payload['attempt']}/diagnosis_draft"))
    payload_hash = digest(payload)
    old = connection.execute('SELECT payload_sha256 FROM notification_records WHERE id = ?', (notification_id,)).fetchone()
    if old is not None:
        if old['payload_sha256'] != payload_hash:
            raise ValueError('Notification deduplication key conflicts with different content')
        return notification_id
    connection.execute(
        "INSERT INTO notification_records(id,task_id,incident_id,attempt,kind,channel,status,created_at,payload_sha256,payload_json) "
        "VALUES (?,?,?,?, 'diagnosis_draft','local_record','recorded',?,?,?)",
        (notification_id, payload['task_id'], payload['incident_id'], payload['attempt'], stamp,
         payload_hash, json.dumps(payload, ensure_ascii=False, allow_nan=False)))
    return notification_id


class NotificationService:
    def __init__(self, database_path: Path):
        self.database_path = database_path

    def list(self, task_id: str, limit: int = 50) -> dict:
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError('limit must be between 1 and 100')
        with get_connection(self.database_path) as connection:
            connection.execute('BEGIN')
            task = connection.execute('SELECT status,attempt,result_json FROM tasks WHERE id = ?', (task_id,)).fetchone()
            if task is None:
                raise LookupError('Task not found')
            result_hash = digest(json.loads(task['result_json'])) if task['result_json'] else None
            rows = connection.execute('SELECT * FROM notification_records WHERE task_id = ? ORDER BY rowid DESC LIMIT ?',
                                      (task_id, limit)).fetchall()
        items = []
        for row in rows:
            item = dict(row)
            item['payload'] = json.loads(item.pop('payload_json'))
            item['matches_current_task'] = (task['status'] == 'succeeded' and task['attempt'] == row['attempt']
                                            and item['payload']['task_result_sha256'] == result_hash)
            items.append(item)
        return {'task_id': task_id, 'items': items, 'channel': 'local_record', 'external_delivery_performed': False,
                'notice': 'Recorded draft snapshot; not proof of delivery, current review status or repair approval.'}
