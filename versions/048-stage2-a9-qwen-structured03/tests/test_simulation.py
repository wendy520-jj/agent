import json
import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Barrier
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.approvals import ApprovalConflict, ApprovalService, RepairDecision, RepairProposal, RepairRevocation
from app.inference.manager import ModelConfig
from app.investigation.report import assess_report, evidence_catalogue
from app.investigation.reviews import ReviewService, ReviewSubmission
from app.main import create_app
from app.monitor.incidents import IncidentService
from app.monitor.simulator import MetricSample
from app.persistence.database import get_connection, initialize_database
from app.rag.publications import publish_knowledge
from app.rag.retrieval import RunbookRetriever
from app.simulation import SimulationCommand, SimulationExecutor
from app.tasks.service import TaskService

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def case(tmp_path):
    path=tmp_path/'simulation.sqlite3';initialize_database(path)
    publish_knowledge(path,operator='controlled-test-publisher')
    incidents=IncidentService(path);at=datetime(2026,11,29,tzinfo=UTC)
    for offset in (-1,0):incidents.process_sample(MetricSample('orders','error_rate',0.18,at+timedelta(seconds=offset)))
    tasks=TaskService(path);claim=tasks.claim(step_name='investigate')
    result=json.loads((ROOT/'reports/a7-diagnosis-draft/demo/no-data.json').read_text(encoding='utf-8'))['task_api']['result']
    result.update(task_id=claim.task_id,attempt=claim.attempt)
    result['graph_state']['initial_alert']['event_id']=claim.incident_id
    artifact=result['diagnosis_report'];artifact['catalogue']=evidence_catalogue(result['graph_state'])
    artifact['checks']=assess_report(artifact['raw_output'],artifact['catalogue'],RunbookRetriever.from_directory())
    assert tasks.finish(claim,result)
    body=ReviewService(path).prepare(claim.task_id)['submission_template'];body['review']['reviewer']='controlled-fixture'
    for verdict in [body['review']['summary'],*body['review']['conclusions'].values(),*body['review']['citations'].values()]:
        verdict.update(supported=True,rationale='Controlled review fixture, not independent human judgment.')
    review=ReviewService(path).submit(claim.task_id,ReviewSubmission.model_validate(body),operator='controlled-fixture')
    clock=[datetime.now(UTC)];approvals=ApprovalService(path,clock=lambda:clock[0])
    proposal=RepairProposal(request_id=uuid4(),task_id=claim.task_id,review_id=review['id'],expected_attempt=claim.attempt,
        action='simulate_restart_service',parameters={'service':'orders'},reason='Controlled simulation test proposal.')
    request=approvals.propose(proposal,operator='controlled-operator')
    approval=approvals.decide(RepairDecision(decision_id=uuid4(),request_id=request['id'],request_sha256=request['request_sha256'],
        decision='approve',reason='Controlled approval fixture, not human authorization.'),operator='controlled-operator')
    command=SimulationCommand(execution_id=uuid4(),request_id=request['id'],approval_decision_id=approval['id'],request_sha256=request['request_sha256'])
    return SimpleNamespace(path=path,tasks=tasks,clock=clock,approvals=approvals,proposal=proposal,request=request,
        approval=approval,command=command,executor=SimulationExecutor(path,clock=lambda:clock[0]),review_body=body)


def counts(case):
    with get_connection(case.path) as connection:
        return tuple(connection.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0]
                     for table in ('simulated_repair_effects','simulation_executions'))


def business_snapshot(case):
    with get_connection(case.path) as connection:
        tables=[r[0] for r in connection.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")
                if r[0] not in ('simulated_repair_effects','simulation_executions')]
        return {table:[dict(r) for r in connection.execute(f'SELECT * FROM {table} ORDER BY rowid')] for table in tables}


def execute(case, command=None):
    return case.executor.execute(command or case.command,operator='controlled-operator')


def second_approval(case):
    request=case.approvals.propose(case.proposal.model_copy(update={'request_id':uuid4()}),operator='controlled-operator')
    approval=case.approvals.decide(RepairDecision(decision_id=uuid4(),request_id=request['id'],request_sha256=request['request_sha256'],
        decision='approve',reason='Another explicit controlled approval.'),operator='controlled-operator')
    return SimulationCommand(execution_id=uuid4(),request_id=request['id'],approval_decision_id=approval['id'],request_sha256=request['request_sha256'])


def test_valid_approval_commits_one_simulated_effect_and_leaves_business_state_open(case):
    before=business_snapshot(case)
    result=execute(case)
    assert counts(case)==(1,1) and not result['replayed']
    assert result['receipt']['effect_created']==1
    assert result['effect']['result']=={'service':'orders','simulated_restart_generation':1,'simulation_only':True,
        'recovery_status':'not_verified','external_restart_performed':False}
    assert result['simulation_only'] and not result['recovery_verified']
    assert business_snapshot(case)==before
    assert before['incidents'][0]['status']=='open'


def test_same_execution_retry_returns_original_receipt_without_another_effect(case):
    first=execute(case);again=execute(case)
    assert again['replayed'] and again['receipt']==first['receipt'] and again['effect']==first['effect']
    assert counts(case)==(1,1)


@pytest.mark.parametrize('same_command',[False,True])
def test_concurrent_approvals_or_retries_for_same_incident_action_apply_only_once(case,same_command):
    other=case.command if same_command else second_approval(case)
    barrier=Barrier(2)
    def run(command):
        barrier.wait(timeout=10)
        return execute(case,command)
    with ThreadPoolExecutor(max_workers=2) as pool:results=list(pool.map(run,[case.command,other]))
    assert len({r['effect']['id'] for r in results})==1
    assert counts(case)==(1,1 if same_command else 2)
    if not same_command:assert sorted(r['receipt']['effect_created'] for r in results)==[0,1]


@pytest.mark.parametrize('state',['revoked','expired','task_changed','detector_changed','resolved','new_review','publication_aba','unpublished_files','unreadable_files'])
def test_invalid_authority_never_commits_effect_or_receipt(case,state,monkeypatch):
    if state=='revoked':
        case.approvals.revoke(RepairRevocation(revocation_id=uuid4(),request_id=case.request['id'],approval_decision_id=case.approval['id'],
            request_sha256=case.request['request_sha256'],reason='Controlled withdrawal.'),operator='controlled-operator')
    elif state=='expired':case.clock[0]=datetime.fromisoformat(case.request['expires_at'])
    elif state=='new_review':
        body=json.loads(json.dumps(case.review_body));body['review_id']=str(uuid4())
        ReviewService(case.path).submit(str(case.proposal.task_id),ReviewSubmission.model_validate(body),operator='controlled-fixture')
    elif state=='publication_aba':
        source=RunbookRetriever.from_directory()
        b=RunbookRetriever((replace(source.chunks[0],title=source.chunks[0].title+' [B]'),*source.chunks[1:]))
        publish_knowledge(case.path,operator='controlled-publisher',retriever=b)
        publish_knowledge(case.path,operator='controlled-publisher',retriever=source)
    elif state=='unpublished_files':monkeypatch.setattr(RunbookRetriever,'from_directory',lambda:RunbookRetriever(()))
    elif state=='unreadable_files':
        def invalid_files():raise ValueError('PRIVATE_FILE_ERROR')
        monkeypatch.setattr(RunbookRetriever,'from_directory',invalid_files)
    else:
        with get_connection(case.path) as connection:
            sql={'task_changed':"UPDATE tasks SET status='cancelled'",'detector_changed':'UPDATE detector_states SET recovery_count=recovery_count+1',
                 'resolved':"UPDATE incidents SET status='resolved',resolved_at='2026-11-30T00:00:00+00:00'"}[state]
            connection.execute(sql)
    before=business_snapshot(case)
    with pytest.raises(ApprovalConflict):execute(case)
    assert counts(case)==(0,0) and business_snapshot(case)==before


@pytest.mark.parametrize('state',['revoked','expired'])
def test_retry_cannot_use_committed_receipt_to_bypass_new_revocation_or_expiry(case,state):
    first=execute(case)
    if state=='revoked':
        case.approvals.revoke(RepairRevocation(revocation_id=uuid4(),request_id=case.request['id'],approval_decision_id=case.approval['id'],
            request_sha256=case.request['request_sha256'],reason='Controlled withdrawal after simulation.'),operator='controlled-operator')
    else:case.clock[0]=datetime.fromisoformat(case.request['expires_at'])
    with pytest.raises(ApprovalConflict):execute(case)
    assert counts(case)==(1,1)
    with get_connection(case.path) as connection:
        assert dict(connection.execute('SELECT * FROM simulation_executions').fetchone())==first['receipt']


@pytest.mark.parametrize('state',['pending','rejected','wrong_hash','another_approval'])
def test_command_must_bind_an_actual_approval_for_its_exact_request(case,state):
    command=case.command
    if state=='wrong_hash':command=command.model_copy(update={'request_sha256':'0'*64})
    else:
        request=case.approvals.propose(case.proposal.model_copy(update={'request_id':uuid4()}),operator='controlled-operator')
        approval_id=case.approval['id'] if state=='another_approval' else uuid4()
        if state=='rejected':
            approval_id=case.approvals.decide(RepairDecision(decision_id=uuid4(),request_id=request['id'],request_sha256=request['request_sha256'],
                decision='reject',reason='Controlled denial.'),operator='controlled-operator')['id']
        command=SimulationCommand(execution_id=uuid4(),request_id=request['id'],approval_decision_id=approval_id,request_sha256=request['request_sha256'])
    with pytest.raises(ApprovalConflict):execute(case,command)
    assert counts(case)==(0,0)


def test_execution_id_cannot_be_reused_for_another_approval_or_operator(case):
    execute(case)
    other=second_approval(case).model_copy(update={'execution_id':case.command.execution_id})
    with pytest.raises(ApprovalConflict):execute(case,other)
    with pytest.raises(ApprovalConflict):case.executor.execute(case.command,operator='another-operator')
    assert counts(case)==(1,1)


@pytest.mark.parametrize('phase',['effect','receipt'])
def test_write_failure_rolls_back_effect_and_receipt_and_retry_can_succeed(case,phase):
    before=business_snapshot(case)
    table='simulated_repair_effects' if phase=='effect' else 'simulation_executions'
    with get_connection(case.path) as connection:
        prefix="SELECT CASE WHEN (SELECT COUNT(*) FROM simulated_repair_effects) != 1 THEN RAISE(ABORT,'missing effect') END;" if phase=='receipt' else ''
        connection.execute(f"CREATE TRIGGER fail_simulation BEFORE INSERT ON {table} BEGIN {prefix} SELECT RAISE(ABORT,'controlled write failure'); END")
    with pytest.raises(sqlite3.IntegrityError,match='controlled write failure'):execute(case)
    assert counts(case)==(0,0) and business_snapshot(case)==before
    with get_connection(case.path) as connection:connection.execute('DROP TRIGGER fail_simulation')
    assert execute(case)['receipt']['effect_created']==1 and counts(case)==(1,1)


def test_db_guards_and_writes_use_one_writer_transaction_after_readonly_file_preflight(case,monkeypatch):
    from app import simulation
    original=simulation.get_connection;statements=[];connections=[]
    @contextmanager
    def traced(path):
        with original(path) as connection:
            connections.append(connection)
            connection.set_trace_callback(statements.append)
            yield connection
    monkeypatch.setattr(simulation,'get_connection',traced)
    from_directory=RunbookRetriever.from_directory;preflight_calls=[]
    def preflight():
        with sqlite3.connect(case.path,timeout=0) as other:
            other.execute('BEGIN IMMEDIATE');other.rollback()  # no writer lock held during file I/O
        preflight_calls.append(True)
        return from_directory()
    monkeypatch.setattr(RunbookRetriever,'from_directory',preflight)
    assess=simulation.assess_report
    def guarded(*args,**kwargs):
        with sqlite3.connect(case.path,timeout=0) as other:
            with pytest.raises(sqlite3.OperationalError,match='locked'):other.execute('BEGIN IMMEDIATE')
        return assess(*args,**kwargs)
    monkeypatch.setattr(simulation,'assess_report',guarded)
    execute(case)
    assert len(preflight_calls)==1 and len(connections)==1
    assert statements[0]=='BEGIN IMMEDIATE' and statements[-1]=='COMMIT'
    first_insert=next(i for i,s in enumerate(statements) if s.startswith('INSERT'))
    for table in ('repair_requests','repair_decisions','repair_revocations','knowledge_releases','tasks','incidents','diagnosis_reviews','detector_states'):
        assert any(table in s and s.startswith('SELECT') for s in statements[1:first_insert])


def test_deduped_effect_is_retained_when_first_approval_is_revoked_and_new_approval_used(case):
    first=execute(case)
    case.approvals.revoke(RepairRevocation(revocation_id=uuid4(),request_id=case.request['id'],approval_decision_id=case.approval['id'],
        request_sha256=case.request['request_sha256'],reason='Withdraw the original authority.'),operator='controlled-operator')
    second=execute(case,second_approval(case))
    assert second['effect']==first['effect'] and second['receipt']['effect_created']==0
    assert counts(case)==(1,2)


def test_simulation_rows_are_immutable(case):
    execute(case)
    for table in ('simulated_repair_effects','simulation_executions'):
        for sql in (f'DELETE FROM {table}',f'UPDATE {table} SET created_at=created_at'):
            with pytest.raises(sqlite3.IntegrityError):
                with get_connection(case.path) as connection:connection.execute(sql)


def test_cli_executes_only_simulation_and_http_and_agent_tools_cannot_execute(case,tmp_path):
    payload=tmp_path/'command.json';payload.write_text(case.command.model_dump_json(),encoding='utf-8')
    process=subprocess.run([sys.executable,'-X','utf8','-B','-m','app.simulation','--database',str(case.path),
        'execute','--file',str(payload),'--operator','controlled-operator'],cwd=ROOT,capture_output=True,text=True,encoding='utf-8',timeout=15)
    assert process.returncode==0,process.stderr
    assert json.loads(process.stdout)['effect']['result']['external_restart_performed'] is False
    with TestClient(create_app(case.path,model_config=ModelConfig())) as api:
        assert api.post('/api/v1/simulation/execute',json={}).status_code==404
        for tool in ('simulate_restart_service','execute_repair'):
            assert api.post(f'/api/v1/services/orders/tools/{tool}',json={'parameters':{'service':'orders'}}).status_code==404
        view=api.get(f'/api/v1/tasks/{case.proposal.task_id}/repair-requests').json()
        assert view['execution_availability_scope']=='http_endpoint' and not view['execution_available']
    data=case.command.model_dump(mode='json');data['shell']='must be refused'
    with pytest.raises(ValidationError):SimulationCommand.model_validate(data)


def test_additive_upgrade_and_failed_ddl_preserve_business_data(case,monkeypatch):
    before=business_snapshot(case)
    with get_connection(case.path) as connection:
        connection.execute('DROP TABLE simulation_executions');connection.execute('DROP TABLE simulated_repair_effects')
    from app.persistence import database
    original=database.TASK_COLUMNS
    monkeypatch.setattr(database,'TASK_COLUMNS',{**original,'invalid_column':'NOT VALID SQL !'})
    with pytest.raises(sqlite3.DatabaseError):initialize_database(case.path)
    with get_connection(case.path) as connection:
        assert connection.execute("SELECT name FROM sqlite_master WHERE name IN ('simulation_executions','simulated_repair_effects')").fetchall()==[]
    assert business_snapshot(case)==before
    monkeypatch.setattr(database,'TASK_COLUMNS',original)
    initialize_database(case.path);initialize_database(case.path)
    assert business_snapshot(case)==before and counts(case)==(0,0)


def test_existing_effect_does_not_allow_a_revoked_second_approval_to_execute(case):
    first=execute(case);other=second_approval(case)
    case.approvals.revoke(RepairRevocation(revocation_id=uuid4(),request_id=other.request_id,approval_decision_id=other.approval_decision_id,
        request_sha256=other.request_sha256,reason='Controlled denial of second authority.'),operator='controlled-operator')
    with pytest.raises(ApprovalConflict):execute(case,other)
    assert counts(case)==(1,1)
    with get_connection(case.path) as connection:
        assert connection.execute('SELECT id FROM simulated_repair_effects').fetchone()[0]==first['effect']['id']


def test_legacy_request_without_publication_binding_cannot_execute(case):
    with get_connection(case.path) as connection:connection.execute('ALTER TABLE repair_requests DROP COLUMN knowledge_version')
    initialize_database(case.path)
    with pytest.raises(ApprovalConflict,match='unbound'):execute(case)
    assert counts(case)==(0,0)


def test_actual_worker_and_local_cli_simulation_lifecycle():
    from app.simulation_demo import demonstrate
    from app.investigation.review_demo import run_demo
    data=run_demo(on_reviewed=demonstrate)
    replay=data['extension']
    assert data['real_model_api_calls']==0 and len(replay['effects'])==1 and len(replay['receipts'])==2
    assert [c['exit_code'] for c in replay['cli_calls']]==[0,0,0,2]
    assert replay['retry_result']['replayed'] and replay['second_approval_result']['receipt']['effect_created']==0
    assert replay['incident']['status']=='open' and not replay['recovery_verified']
    assert replay['original_task_unchanged'] and replay['external_restarts']==0
