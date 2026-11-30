"""Mock report and fixture approval/withdrawal; no human authorization or execution."""

import argparse
import json
from pathlib import Path
from uuid import uuid4

from fastapi.testclient import TestClient

from app.approvals import ApprovalService, RepairProposal, RepairDecision, RepairRevocation
from app.inference.manager import ModelConfig
from app.investigation.review_demo import run_demo
from app.investigation.reviews import ReviewService
from app.main import create_app
from app.rag.publications import publish_knowledge
from app.tasks.service import TaskService


def demonstrate(database_path: Path, task_id: str) -> dict:
    publish_knowledge(database_path,operator='controlled-revocation-publisher')
    service = ApprovalService(database_path)
    original = TaskService(database_path).get(task_id)
    proposal = RepairProposal(request_id=uuid4(),task_id=task_id,
        review_id=ReviewService(database_path).list(task_id)['latest_current_review_id'],expected_attempt=original['attempt'],
        action='simulate_restart_service',parameters={'service':original['result']['graph_state']['initial_alert']['service']},
        reason='Controlled simulation proposal, not a real operator instruction.')
    request = service.propose(proposal,operator='controlled-fixture-not-human')
    verdict = RepairDecision(decision_id=uuid4(),request_id=request['id'],request_sha256=request['request_sha256'],
        decision='approve',reason='Controlled approval fixture; execution unavailable.')
    approval = service.decide(verdict,operator='controlled-fixture-not-human')
    before = service.list(task_id)
    revocation = RepairRevocation(revocation_id=uuid4(),request_id=request['id'],approval_decision_id=approval['id'],
        request_sha256=request['request_sha256'],reason='Controlled withdrawal fixture; keep original approval intact.')
    revoked = service.revoke(revocation,operator='controlled-fixture-not-human')
    assert service.revoke(revocation,operator='controlled-fixture-not-human') == revoked
    assert service.decide(verdict,operator='controlled-fixture-not-human') == approval
    after = service.list(task_id)
    second = service.propose(proposal.model_copy(update={'request_id':uuid4()}),operator='controlled-fixture-not-human')
    second_verdict = RepairDecision(decision_id=uuid4(),request_id=second['id'],request_sha256=second['request_sha256'],
        decision='approve',reason='New explicit approval fixture; does not restore the withdrawn request.')
    second_receipt = service.decide(second_verdict,operator='controlled-fixture-not-human')
    with TestClient(create_app(database_path,model_config=ModelConfig())) as api:
        final = api.get(f'/api/v1/tasks/{task_id}/repair-requests').json()
    assert [i['effective_status'] for i in final['items']] == ['revoked','approved']
    assert original == TaskService(database_path).get(task_id) and not final['execution_available']
    return {'mode':'controlled_approval_and_revocation_fixture_not_human_authorization',
        'request':request,'approval_input':verdict.model_dump(mode='json'),'approval_receipt':approval,
        'before':before,'revocation_input':revocation.model_dump(mode='json'),'revocation_receipt':revoked,
        'after_revoke':after,'new_request':second,'new_approval_input':second_verdict.model_dump(mode='json'),
        'new_approval_receipt':second_receipt,'final':final,'original_task_unchanged':True,'repair_executions':0}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,default=Path('reports/a8-approval-revocation/demo'))
    args = parser.parse_args()
    if args.output.exists():parser.error('Preserve history; choose a new output directory')
    data = run_demo(on_reviewed=demonstrate)
    args.output.mkdir(parents=True,exist_ok=False)
    (args.output/'revocation-lifecycle.json').write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({'final_statuses':[i['effective_status'] for i in data['extension']['final']['items']],
                      'repair_executions':0,'real_model_api_calls':0,'incident_status':data['incident_status']}))


if __name__ == '__main__':main()
