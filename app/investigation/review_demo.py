"""Temporary DB demonstration; all model decisions AND review judgments are fixtures."""

import argparse
import json
from copy import deepcopy
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import httpx
from fastapi.testclient import TestClient

from app.inference.manager import ModelConfig
from app.investigation.report import OUTPUT_TOKENS
from app.investigation.report_mock import report_mode_reply
from app.investigation.reviews import ReviewService, ReviewSubmission
from app.main import create_app
from app.monitor.incidents import IncidentService
from app.monitor.simulator import MetricSample
from app.persistence.database import get_connection, initialize_database
from app.tasks.service import TaskService
from app.worker import Worker
from app.notifications import NotificationService


def run_demo(*, on_reviewed=None) -> dict:
    records = json.loads(Path('tests/fixtures/a7_observation_records.json').read_text(encoding='utf-8'))
    with TemporaryDirectory(prefix='aiops-review-demo-') as temporary:
        path = Path(temporary) / 'demo.sqlite3'
        initialize_database(path)
        at = datetime.fromisoformat(records['alert_at'])
        incidents = IncidentService(path)
        for offset in (-1, 0):
            incidents.process_sample(MetricSample(records['service'], 'error_rate', records['alert_samples'][0]['value'], at + timedelta(seconds=offset)))
        with get_connection(path) as connection:
            connection.executemany('INSERT INTO metric_samples(service,metric,value,observed_at) VALUES (?,?,?,?)',
                [(r['service'], r['metric'], r['value'], r['observed_at']) for r in records['alert_samples']])
            task_id = connection.execute('SELECT id FROM tasks').fetchone()[0]
        requests = []
        def response(request):
            body = json.loads(request.content)
            requests.append(body)
            content = report_mode_reply(body['messages'][0]['content'])
            return httpx.Response(200, json={'choices': [{'message': {'content': json.dumps(content)}, 'finish_reason': 'stop'}]})
        config = ModelConfig(endpoint='https://mock.invalid/chat/completions', model='offline-mock', retries=0,
                             attempt_timeout=1, total_timeout=2, max_output_tokens_limit=OUTPUT_TOKENS)
        tasks = TaskService(path)
        assert Worker(tasks, graph_mode=True, report_mode=True, model_config=config,
                      model_transport=httpx.MockTransport(response), lease_seconds=45).run_once()
        before = tasks.get(task_id)
        notification_before_review = NotificationService(path).list(task_id)
        service = ReviewService(path)
        prepared = service.prepare(task_id)
        body = deepcopy(prepared['submission_template'])
        body['review']['reviewer'] = 'controlled-demo-fixture-not-human'
        for verdict in [body['review']['summary'], *body['review']['conclusions'].values(), *body['review']['citations'].values()]:
            verdict.update(supported=True, rationale='Constructed test judgment, not a human assessment of model quality.')
        first_citation = next(iter(body['review']['citations'].values()))
        first_citation.update(supported=False, rationale='Deliberately rejected citation to exercise persistence of a failed judgment.')
        submission = ReviewSubmission.model_validate(body)
        first = service.submit(task_id, submission, operator=body['review']['reviewer'])
        replay = service.submit(task_id, submission, operator=body['review']['reviewer'])
        assert replay == first
        body['review_id'] = str(uuid4())
        first_citation['supported'] = True
        first_citation['rationale'] = 'Constructed supported judgment for append-only revision test, not an actual correction.'
        second = service.submit(task_id, ReviewSubmission.model_validate(body), operator=body['review']['reviewer'])
        with TestClient(create_app(path, model_config=config)) as api:
            history = api.get(f'/api/v1/tasks/{task_id}/reviews').json()
            final = api.get(f'/api/v1/tasks/{task_id}').json()
            notifications = api.get(f'/api/v1/tasks/{task_id}/notifications').json()
        assert before == final and len(history['items']) == 2 and not history['approval_granted']
        assert not first['assessment']['overall_passed'] and second['assessment']['overall_passed']
        data = {'mode': 'controlled_mock_and_review_fixture_not_human_assessment', 'real_model_api_calls': 0,
                'model_requests': requests, 'prepare': prepared, 'first_receipt': first, 'repeat_receipt': replay,
                'second_receipt': second, 'history_api': history, 'task_api': final,
                'notification_before_review': notification_before_review, 'notifications_api': notifications,
                'original_task_unchanged': before == final,
                'incident_status': incidents.list_incidents(records['service'])[0]['status']}
        if on_reviewed is not None:
            data['extension'] = on_reviewed(path, task_id)
        return data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=Path('reports/a7-review-records/demo'))
    args = parser.parse_args()
    if args.output.exists(): parser.error('Choose a new output directory; history must not be overwritten')
    data = run_demo()
    args.output.mkdir(parents=True, exist_ok=False)
    (args.output / 'review-lifecycle.json').write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({'reviews': len(data['history_api']['items']), 'original_task_unchanged': data['original_task_unchanged'],
                      'repair_approved': data['history_api']['approval_granted'], 'incident_status': data['incident_status']}))


if __name__ == '__main__': main()
