"""Mock report + fixture review + fixture approval. No real human decision or execution."""

import argparse
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from fastapi.testclient import TestClient

from app.approvals import ApprovalService, RepairDecision, RepairProposal
from app.inference.manager import ModelConfig
from app.investigation.review_demo import run_demo
from app.investigation.reviews import ReviewService
from app.main import create_app
from app.tasks.service import TaskService
from app.rag.publications import publish_knowledge


def demonstrate(database_path: Path, task_id: str) -> dict:
    publish_knowledge(database_path,operator='controlled-demo-publisher')
    service = ApprovalService(database_path)
    before = TaskService(database_path).get(task_id)
    review_id = ReviewService(database_path).list(task_id)['latest_current_review_id']
    proposal = RepairProposal(request_id=uuid4(),task_id=task_id,review_id=review_id,expected_attempt=before['attempt'],
        action='simulate_restart_service',parameters={'service':before['result']['graph_state']['initial_alert']['service']},
        reason='Controlled simulation-only request; not actual operator authorization or root-cause confirmation.')
    request = service.propose(proposal,operator='controlled-demo-fixture-not-human')
    pending = service.list(task_id)
    verdict = RepairDecision(decision_id=uuid4(),request_id=request['id'],request_sha256=request['request_sha256'],
        decision='approve',reason='Constructed approval fixture only. No repair shall be executed.')
    receipt = service.decide(verdict,operator='controlled-demo-fixture-not-human')
    assert service.decide(verdict,operator='controlled-demo-fixture-not-human') == receipt
    second = service.propose(proposal.model_copy(update={'request_id':uuid4()}),operator='controlled-demo-fixture-not-human')
    rejected = service.decide(RepairDecision(decision_id=uuid4(),request_id=second['id'],request_sha256=second['request_sha256'],
        decision='reject',reason='Constructed denial fixture.'),operator='controlled-demo-fixture-not-human')
    with TestClient(create_app(database_path,model_config=ModelConfig())) as api:
        current = api.get(f'/api/v1/tasks/{task_id}/repair-requests').json()
    later = ApprovalService(database_path,clock=lambda:datetime.now(UTC)+timedelta(minutes=16)).list(task_id)
    assert [i['effective_status'] for i in current['items']] == ['approved','rejected']
    assert [i['effective_status'] for i in later['items']] == ['expired','rejected']
    assert not current['execution_available'] and before == TaskService(database_path).get(task_id)
    return {'mode':'controlled_approval_fixture_not_human_authorization','proposal':proposal.model_dump(mode='json'),
        'pending':pending,'decision_input':verdict.model_dump(mode='json'),'decision_receipt':receipt,
        'rejected_receipt':rejected,'current_api':current,'future_clock_view':later,'original_task_unchanged':True,
        'repair_executions':0}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,default=Path('reports/a8-repair-approvals/demo'))
    args = parser.parse_args()
    if args.output.exists():parser.error('Preserve history; choose a new directory')
    data = run_demo(on_reviewed=demonstrate)
    args.output.mkdir(parents=True,exist_ok=False)
    (args.output/'approval-lifecycle.json').write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({'requests':len(data['extension']['current_api']['items']),'repair_executions':0,
                      'incident_status':data['incident_status'],'real_model_api_calls':0}))


if __name__ == '__main__':main()
