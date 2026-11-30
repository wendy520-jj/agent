"""Run actual local simulation CLI against a temporary, fixture-approved incident."""

import argparse
import json
import subprocess
import sys
from pathlib import Path
from uuid import uuid4

from app.approvals import ApprovalService, RepairProposal, RepairDecision, RepairRevocation
from app.investigation.review_demo import run_demo
from app.investigation.reviews import ReviewService
from app.persistence.database import get_connection
from app.rag.publications import publish_knowledge
from app.simulation import SimulationCommand
from app.tasks.service import TaskService


def demonstrate(database_path: Path, task_id: str) -> dict:
    publish_knowledge(database_path,operator='controlled-simulation-publisher')
    before = TaskService(database_path).get(task_id)
    service = ApprovalService(database_path)
    proposal = RepairProposal(request_id=uuid4(),task_id=task_id,
        review_id=ReviewService(database_path).list(task_id)['latest_current_review_id'],expected_attempt=before['attempt'],
        action='simulate_restart_service',parameters={'service':before['result']['graph_state']['initial_alert']['service']},
        reason='Controlled SQLite-only simulation fixture; no real operator authorization.')
    def approve(item):
        request = service.propose(item,operator='controlled-fixture-not-human')
        verdict = RepairDecision(decision_id=uuid4(),request_id=request['id'],request_sha256=request['request_sha256'],
            decision='approve',reason='Controlled approval for database simulation only.')
        approved = service.decide(verdict,operator='controlled-fixture-not-human')
        command = SimulationCommand(execution_id=uuid4(),request_id=request['id'],approval_decision_id=approved['id'],request_sha256=request['request_sha256'])
        return request,approved,command
    first,approval,one = approve(proposal)
    second,_,two = approve(proposal.model_copy(update={'request_id':uuid4()}))
    calls = []
    def cli(command, expected_code=0):
        path = database_path.parent/(str(command.execution_id)+'.json')
        if not path.exists():path.write_text(command.model_dump_json(),encoding='utf-8')
        result = subprocess.run([sys.executable,'-X','utf8','-B','-m','app.simulation','--database',str(database_path),
            'execute','--file',str(path),'--operator','controlled-fixture-not-human'],
            cwd=Path(__file__).resolve().parents[1],capture_output=True,text=True,encoding='utf-8',timeout=20)
        calls.append({'input':command.model_dump(mode='json'),'exit_code':result.returncode,
                      'stdout':result.stdout,'stderr':result.stderr})
        assert result.returncode==expected_code,result.stderr
        return json.loads(result.stdout) if result.returncode==0 else None
    initial = cli(one)
    replay = cli(one)
    reused = cli(two)
    assert replay['replayed'] and replay['receipt']==initial['receipt']
    assert reused['effect']['id']==initial['effect']['id'] and reused['receipt']['effect_created']==0
    revocation = service.revoke(RepairRevocation(revocation_id=uuid4(),request_id=first['id'],approval_decision_id=approval['id'],
        request_sha256=first['request_sha256'],reason='Controlled withdrawal after the simulated effect.'),operator='controlled-fixture-not-human')
    cli(one,expected_code=2)
    with get_connection(database_path) as connection:
        effects = [dict(r) for r in connection.execute('SELECT * FROM simulated_repair_effects')]
        receipts = [dict(r) for r in connection.execute('SELECT * FROM simulation_executions')]
        incident = dict(connection.execute('SELECT * FROM incidents WHERE id=?',(first['incident_id'],)).fetchone())
    assert len(effects)==1 and len(receipts)==2 and incident['status']=='open'
    assert before==TaskService(database_path).get(task_id)
    return {'mode':'controlled_mock_and_approval_fixture_with_actual_local_simulation_cli',
        'first_request':first,'second_request':second,'cli_calls':calls,'first_result':initial,'retry_result':replay,
        'second_approval_result':reused,'revocation':revocation,'effects':effects,'receipts':receipts,'incident':incident,
        'original_task_unchanged':True,'external_restarts':0,'recovery_verified':False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,default=Path('reports/a8-simulation-executor/demo'))
    args = parser.parse_args()
    if args.output.exists():parser.error('Preserve history; choose a new output directory')
    data = run_demo(on_reviewed=demonstrate)
    args.output.mkdir(parents=True,exist_ok=False)
    (args.output/'simulation-lifecycle.json').write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({'effects':len(data['extension']['effects']),'receipts':len(data['extension']['receipts']),
        'incident_status':data['extension']['incident']['status'],'recovery_verified':False,'real_model_api_calls':0}))


if __name__ == '__main__':main()
