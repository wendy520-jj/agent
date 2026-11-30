import json
import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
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
from app.rag.retrieval import RunbookRetriever
from app.tasks.service import TaskService
from app.rag.publications import publish_knowledge, current_publication

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def setup(tmp_path):
    path = tmp_path/'approval.sqlite3'; initialize_database(path)
    publish_knowledge(path,operator='controlled-test-publisher')
    incidents = IncidentService(path)
    at = datetime(2026,11,29,tzinfo=UTC)
    for offset in (-1,0): incidents.process_sample(MetricSample('orders','error_rate',0.18,at+timedelta(seconds=offset)))
    tasks = TaskService(path); claim = tasks.claim(step_name='investigate')
    result = json.loads((ROOT/'reports/a7-diagnosis-draft/demo/no-data.json').read_text(encoding='utf-8'))['task_api']['result']
    result.update(task_id=claim.task_id,attempt=claim.attempt)
    result['graph_state']['initial_alert']['event_id'] = claim.incident_id
    artifact = result['diagnosis_report']; artifact['catalogue'] = evidence_catalogue(result['graph_state'])
    artifact['checks'] = assess_report(artifact['raw_output'],artifact['catalogue'],RunbookRetriever.from_directory())
    assert tasks.finish(claim,result)
    review_service = ReviewService(path)
    body = review_service.prepare(claim.task_id)['submission_template']
    body['review']['reviewer'] = 'controlled-test-fixture'
    for verdict in [body['review']['summary'],*body['review']['conclusions'].values(),*body['review']['citations'].values()]:
        verdict.update(supported=True,rationale='Controlled fixture; not independent human judgment.')
    review = review_service.submit(claim.task_id,ReviewSubmission.model_validate(body),operator='controlled-test-fixture')
    clock = [datetime.now(UTC)]
    service = ApprovalService(path,clock=lambda:clock[0])
    proposal = RepairProposal(request_id=uuid4(),task_id=claim.task_id,review_id=review['id'],expected_attempt=claim.attempt,
                              action='simulate_restart_service',parameters={'service':'orders'},reason='Controlled simulation request, not a diagnosed root cause.')
    return path,service,proposal,clock,body


def propose(setup):
    return setup[1].propose(setup[2],operator='local-test-operator')


def decision(request, value='approve'):
    return RepairDecision(decision_id=uuid4(),request_id=request['id'],request_sha256=request['request_sha256'],
                          decision=value,reason='Controlled local decision; no execution.')


def test_proposal_pending_and_separate_approval_never_executes_or_changes_task(setup):
    path,service,proposal,_,_ = setup
    original = TaskService(path).get(str(proposal.task_id))
    request = propose(setup)
    assert service.list(str(proposal.task_id))['items'][0]['effective_status']=='pending'
    record = service.decide(decision(request),operator='local-test-operator')
    assert record['decision']=='approve'
    view = service.list(str(proposal.task_id))
    assert view['items'][0]['effective_status']=='approved'
    assert view['simulation_only'] and not view['execution_available']
    assert TaskService(path).get(str(proposal.task_id))==original
    with get_connection(path) as connection: assert connection.execute('SELECT status FROM incidents').fetchone()[0]=='open'


def test_request_and_decision_idempotency_do_not_extend_expiry(setup):
    _,service,proposal,clock,_ = setup
    request = propose(setup)
    verdict = decision(request)
    receipt = service.decide(verdict,operator='local-test-operator')
    clock[0] += timedelta(hours=1)
    assert propose(setup)==request
    assert service.decide(verdict,operator='local-test-operator')==receipt
    assert service.list(str(proposal.task_id))['items'][0]['effective_status']=='expired'


def test_same_id_different_content_or_actor_is_conflict(setup):
    _,service,proposal,_,_ = setup
    request = propose(setup)
    for changed in (proposal.model_copy(update={'reason':'different'}),proposal.model_copy(update={'task_id':uuid4()})):
        with pytest.raises(ApprovalConflict): service.propose(changed,operator='local-test-operator')
    with pytest.raises(ApprovalConflict): service.propose(proposal,operator='other-actor')
    verdict = decision(request); service.decide(verdict,operator='local-test-operator')
    with pytest.raises(ApprovalConflict): service.decide(verdict.model_copy(update={'decision':'reject'}),operator='local-test-operator')


def test_concurrent_same_proposal_creates_one_and_terminal_decision_cannot_flip(setup):
    _,service,proposal,_,_ = setup
    with ThreadPoolExecutor(max_workers=2) as pool: receipts=list(pool.map(lambda _:propose(setup),range(2)))
    assert receipts[0]==receipts[1]
    def attempt(value):
        try: return service.decide(decision(receipts[0],value),operator='local-test-operator')['decision']
        except ApprovalConflict: return 'conflict'
    with ThreadPoolExecutor(max_workers=2) as pool: outcomes=list(pool.map(attempt,['approve','reject']))
    assert outcomes.count('conflict')==1
    assert len(service.list(str(proposal.task_id))['items'])==1


@pytest.mark.parametrize('mutation',['attempt','review','service'])
def test_proposal_must_match_latest_review_attempt_and_service(setup,mutation):
    _,service,proposal,_,_ = setup
    data=proposal.model_dump(mode='json')
    if mutation=='attempt': data['expected_attempt']+=1
    elif mutation=='review': data['review_id']=str(uuid4())
    else:data['parameters']['service']='payments'
    with pytest.raises(ApprovalConflict): service.propose(RepairProposal.model_validate(data),operator='local-test-operator')
    assert service.list(str(proposal.task_id))['items']==[]


@pytest.mark.parametrize('mutation',['shell','host','action','approval_flag','string_attempt'])
def test_only_typed_simulation_action_is_accepted(setup,mutation):
    data=setup[2].model_dump(mode='json')
    if mutation in ('shell','host'): data['parameters'][mutation]='untrusted'
    elif mutation=='action':data['action']='restart_real_database'
    elif mutation=='approval_flag':data['approved']=True
    else:data['expected_attempt']='1'
    with pytest.raises(ValidationError):RepairProposal.model_validate(data)


def test_latest_failed_review_blocks_using_an_older_passed_review(setup):
    path,service,proposal,_,body=setup
    body=deepcopy(body);body['review_id']=str(uuid4());body['review']['summary']['supported']=False
    ReviewService(path).submit(str(proposal.task_id),ReviewSubmission.model_validate(body),operator='controlled-test-fixture')
    with pytest.raises(ApprovalConflict):propose(setup)
    assert service.list(str(proposal.task_id))['items']==[]


@pytest.mark.parametrize('change',['task','incident','detector','evidence','review','runbook'])
def test_context_changes_make_pending_and_approved_requests_stale(setup,change,monkeypatch):
    path,service,proposal,_,body=setup
    request=propose(setup);service.decide(decision(request),operator='local-test-operator')
    if change=='runbook':monkeypatch.setattr(RunbookRetriever,'from_directory',lambda:RunbookRetriever(()))
    elif change=='review':
        body=deepcopy(body);body['review_id']=str(uuid4())
        ReviewService(path).submit(str(proposal.task_id),ReviewSubmission.model_validate(body),operator='controlled-test-fixture')
    else:
        with get_connection(path) as connection:
            sql={'task':"UPDATE tasks SET status='cancelled'",'incident':"UPDATE incidents SET resolved_at='2026-11-30T00:00:00+00:00'",
                 'detector':"UPDATE detector_states SET recovery_count=recovery_count+1",'evidence':"UPDATE incident_evidence SET evidence_json='{}'"}[change]
            connection.execute(sql)
    item=service.list(str(proposal.task_id))['items'][0]
    assert item['effective_status']=='stale' and item['decision_record']['decision']=='approve'
    assert not item['execution_available']


def test_approval_rejects_wrong_plan_hash_expiry_and_changed_context(setup):
    _,service,proposal,clock,_=setup
    request=propose(setup)
    with pytest.raises(ApprovalConflict):service.decide(decision(request).model_copy(update={'request_sha256':'0'*64}),operator='local-test-operator')
    clock[0]=datetime.fromisoformat(request['expires_at'])
    with pytest.raises(ApprovalConflict):service.decide(decision(request),operator='local-test-operator')
    # Rejection can be recorded even for an expired request; it cannot enable execution.
    service.decide(decision(request,'reject'),operator='local-test-operator')
    assert service.list(str(proposal.task_id))['items'][0]['effective_status']=='rejected'


def test_new_review_before_decision_prevents_old_request_approval(setup):
    path,service,proposal,_,body=setup
    request=propose(setup);body=deepcopy(body);body['review_id']=str(uuid4())
    ReviewService(path).submit(str(proposal.task_id),ReviewSubmission.model_validate(body),operator='controlled-test-fixture')
    with pytest.raises(ApprovalConflict):service.decide(decision(request),operator='local-test-operator')


def test_prepare_and_decision_races_are_rechecked_inside_transaction(setup,monkeypatch):
    path,service,proposal,_,_=setup
    original=service._context
    def raced(*args):
        value=original(*args)
        with get_connection(path) as connection:connection.execute('UPDATE detector_states SET recovery_count=recovery_count+1')
        return value
    monkeypatch.setattr(service,'_context',raced)
    with pytest.raises(ApprovalConflict):propose(setup)
    monkeypatch.setattr(service,'_context',original)
    request=propose(setup)
    monkeypatch.setattr(service,'_context',raced)
    with pytest.raises(ApprovalConflict):service.decide(decision(request),operator='local-test-operator')
    assert service.list(str(proposal.task_id))['items'][0]['decision_record'] is None


def test_failed_decision_write_rolls_back_and_all_rows_are_immutable(setup):
    path,service,proposal,_,_=setup
    request=propose(setup)
    with get_connection(path) as connection:connection.execute("CREATE TRIGGER fail_decision BEFORE INSERT ON repair_decisions BEGIN SELECT RAISE(ABORT,'fail'); END")
    with pytest.raises(sqlite3.IntegrityError):service.decide(decision(request),operator='local-test-operator')
    assert service.list(str(proposal.task_id))['items'][0]['effective_status']=='pending'
    with get_connection(path) as connection:connection.execute('DROP TRIGGER fail_decision')
    service.decide(decision(request),operator='local-test-operator')
    for table in ('repair_requests','repair_decisions'):
        for sql in (f'DELETE FROM {table}',f'UPDATE {table} SET reason=reason'):
            with pytest.raises(sqlite3.IntegrityError):
                with get_connection(path) as connection:connection.execute(sql)


def test_api_is_read_only_and_cli_does_not_execute(setup,tmp_path):
    path,service,proposal,_,_=setup
    payload=tmp_path/'proposal.json';payload.write_text(proposal.model_dump_json(),encoding='utf-8')
    command=[sys.executable,'-X','utf8','-B','-m','app.approvals','--database',str(path)]
    result=subprocess.run(command+['propose','--file',str(payload),'--operator','local-test-operator'],cwd=ROOT,capture_output=True,text=True,encoding='utf-8',timeout=15)
    assert result.returncode==0,result.stderr
    request=json.loads(result.stdout);payload.write_text(decision(request).model_dump_json(),encoding='utf-8')
    result=subprocess.run(command+['decide','--file',str(payload),'--operator','local-test-operator'],cwd=ROOT,capture_output=True,text=True,encoding='utf-8',timeout=15)
    assert result.returncode==0 and json.loads(result.stdout)['decision']=='approve'
    with TestClient(create_app(path,model_config=ModelConfig())) as api:
        route=f'/api/v1/tasks/{proposal.task_id}/repair-requests'
        assert api.get(route).json()['execution_available'] is False
        assert api.post(route,json={}).status_code==405
        assert api.get('/api/v1/tasks/missing/repair-requests').status_code==404


def test_additive_upgrade_late_failure_and_backup_restore(setup,tmp_path,monkeypatch):
    path,service,proposal,_,_=setup
    task_before=TaskService(path).get(str(proposal.task_id))
    with get_connection(path) as connection:
        connection.execute('DROP TABLE repair_decisions');connection.execute('DROP TABLE repair_requests')
    backup=tmp_path/'pre-approvals.sqlite3'
    with sqlite3.connect(path) as source,sqlite3.connect(backup) as target:source.backup(target)
    from app.persistence import database
    old=database.TASK_COLUMNS
    monkeypatch.setattr(database,'TASK_COLUMNS',{**old,'invalid_column':'NOT VALID SQL !'})
    with pytest.raises(sqlite3.DatabaseError):initialize_database(path)
    with get_connection(path) as connection:assert connection.execute("SELECT name FROM sqlite_master WHERE name='repair_requests'").fetchone() is None
    monkeypatch.setattr(database,'TASK_COLUMNS',old)
    initialize_database(path);initialize_database(path)
    assert service.list(str(proposal.task_id))['items']==[]
    propose(setup)
    with sqlite3.connect(backup) as source,sqlite3.connect(path) as target:source.backup(target)
    assert TaskService(path).get(str(proposal.task_id))==task_before
    with get_connection(path) as connection:assert connection.execute("SELECT name FROM sqlite_master WHERE name='repair_requests'").fetchone() is None


def test_failed_proposal_insert_leaves_no_partial_record(setup):
    path,service,proposal,_,_=setup
    with get_connection(path) as connection:
        connection.execute("CREATE TRIGGER fail_request BEFORE INSERT ON repair_requests BEGIN SELECT RAISE(ABORT,'failed'); END")
    with pytest.raises(sqlite3.IntegrityError):propose(setup)
    assert service.list(str(proposal.task_id))['items']==[]


def test_agent_tool_registry_cannot_propose_approve_or_execute_repair(setup):
    path,service,proposal,_,_=setup
    with TestClient(create_app(path,model_config=ModelConfig())) as api:
        for tool in ('simulate_restart_service','approve_repair','propose_repair'):
            response=api.post(f'/api/v1/services/orders/tools/{tool}',json={'parameters':{'service':'orders'}})
            assert response.status_code==404
    assert service.list(str(proposal.task_id))['items']==[]


def test_actual_mock_worker_approval_demo_keeps_everything_simulated():
    from app.approval_demo import demonstrate
    from app.investigation.review_demo import run_demo
    data=run_demo(on_reviewed=demonstrate)
    assert data['real_model_api_calls']==0 and data['incident_status']=='open'
    extension=data['extension']
    assert extension['pending']['items'][0]['effective_status']=='pending'
    assert [x['effective_status'] for x in extension['current_api']['items']]==['approved','rejected']
    assert [x['effective_status'] for x in extension['future_clock_view']['items']]==['expired','rejected']
    assert extension['repair_executions']==0 and extension['original_task_unchanged']


def publication_b(source):
    """A real changed snapshot, without editing the project's runbook files."""
    return RunbookRetriever((replace(source.chunks[0],title=source.chunks[0].title+' [test B]'),*source.chunks[1:]))


def test_knowledge_publication_after_validation_before_insert_rejects_approval(setup,monkeypatch):
    path,service,proposal,_,_=setup
    request=propose(setup)
    original=service._context
    published=[]
    def race(*args):
        checked=original(*args)
        published.append(publish_knowledge(path,operator='controlled-racing-publisher',
                                           retriever=publication_b(RunbookRetriever.from_directory())))
        return checked
    monkeypatch.setattr(service,'_context',race)
    with pytest.raises(ApprovalConflict,match='published after validation'):
        service.decide(decision(request),operator='local-test-operator')
    with get_connection(path) as connection:
        assert connection.execute('SELECT COUNT(*) FROM repair_decisions').fetchone()[0]==0
        assert current_publication(connection)['version']==published[0]['version']>request['knowledge_version']
    assert service.list(str(proposal.task_id))['items'][0]['effective_status']=='stale'


@pytest.mark.parametrize('already_approved',[False,True])
def test_publication_a_b_a_keeps_old_request_stale_and_new_request_approvable(setup,already_approved):
    path,service,proposal,_,_=setup
    old=propose(setup)
    old_receipt=service.decide(decision(old),operator='local-test-operator') if already_approved else None
    source=RunbookRetriever.from_directory()
    b=publish_knowledge(path,operator='controlled-publisher',retriever=publication_b(source))
    a_again=publish_knowledge(path,operator='controlled-publisher',retriever=source)
    assert old['knowledge_version']<b['version']<a_again['version']
    assert old['corpus_sha256']==a_again['corpus_sha256']!=b['corpus_sha256']
    item=service.list(str(proposal.task_id))['items'][0]
    assert item['effective_status']=='stale' and not item['knowledge_version_valid']
    if old_receipt: assert item['decision_record']==old_receipt
    else:
        with pytest.raises(ApprovalConflict):service.decide(decision(old),operator='local-test-operator')
    new=service.propose(proposal.model_copy(update={'request_id':uuid4()}),operator='local-test-operator')
    assert new['knowledge_version']==a_again['version']
    service.decide(decision(new),operator='local-test-operator')
    items=service.list(str(proposal.task_id))['items']
    assert [i['effective_status'] for i in items]==['stale','approved']
    assert items[0]['knowledge_version']==old['knowledge_version']


def test_publication_race_also_prevents_stale_proposal_insert(setup,monkeypatch):
    path,service,proposal,_,_=setup
    original=service._context
    def race(*args):
        checked=original(*args)
        publish_knowledge(path,operator='controlled-racing-publisher')  # even the same bytes are a new release
        return checked
    monkeypatch.setattr(service,'_context',race)
    with pytest.raises(ApprovalConflict):propose(setup)
    assert service.list(str(proposal.task_id))['items']==[]


def test_publication_versions_are_committed_monotonic_and_append_only(setup):
    path,_,_,_,_=setup
    with get_connection(path) as connection: first=current_publication(connection)['version']
    with ThreadPoolExecutor(max_workers=2) as pool:
        publications=list(pool.map(lambda _:publish_knowledge(path,operator='controlled-publisher'),range(2)))
    assert sorted(p['version'] for p in publications)==[first+1,first+2]
    with get_connection(path) as connection:assert current_publication(connection)['version']==first+2
    for sql in ('DELETE FROM knowledge_releases','UPDATE knowledge_releases SET published_by=published_by'):
        with pytest.raises(sqlite3.IntegrityError):
            with get_connection(path) as connection:connection.execute(sql)


def test_upgrade_preserves_legacy_approved_request_but_null_version_is_invalid(setup):
    path,service,proposal,_,_=setup
    request=propose(setup);verdict=decision(request)
    receipt=service.decide(verdict,operator='local-test-operator')
    # Reproduce the 903a99b table shape, preserving all original request/decision fields.
    with get_connection(path) as connection:
        connection.execute('ALTER TABLE repair_requests DROP COLUMN knowledge_version')
        connection.execute('DROP TABLE knowledge_releases')
        before=dict(connection.execute('SELECT * FROM repair_requests').fetchone())
    initialize_database(path);initialize_database(path)
    publish_knowledge(path,operator='controlled-after-upgrade')
    with get_connection(path) as connection:
        after=dict(connection.execute('SELECT * FROM repair_requests').fetchone())
    assert after.pop('knowledge_version') is None and after==before
    item=service.list(str(proposal.task_id))['items'][0]
    assert item['effective_status']=='stale' and not item['knowledge_version_valid']
    assert item['decision_record']==receipt
    assert service.decide(verdict,operator='local-test-operator')==receipt  # historical receipt only
    with pytest.raises(ApprovalConflict,match='Legacy request'):
        service.decide(decision(request),operator='local-test-operator')


def test_failed_upgrade_rolls_back_publication_table_and_version_column(setup,monkeypatch):
    path,_,_,_,_=setup
    with get_connection(path) as connection:
        connection.execute('ALTER TABLE repair_requests DROP COLUMN knowledge_version')
        connection.execute('DROP TABLE knowledge_releases')
    from app.persistence import database
    original=database.REPAIR_REQUEST_COLUMNS
    monkeypatch.setattr(database,'REPAIR_REQUEST_COLUMNS',{**original,'invalid_column':'NOT VALID SQL !'})
    with pytest.raises(sqlite3.DatabaseError):initialize_database(path)
    with get_connection(path) as connection:
        assert connection.execute("SELECT name FROM sqlite_master WHERE name='knowledge_releases'").fetchone() is None
        assert 'knowledge_version' not in {r['name'] for r in connection.execute('PRAGMA table_info(repair_requests)')}
    monkeypatch.setattr(database,'REPAIR_REQUEST_COLUMNS',original)
    initialize_database(path)


def test_full_publication_replay_with_actual_mock_worker_and_saved_ledger():
    from app.knowledge_release_demo import demonstrate
    from app.investigation.review_demo import run_demo
    from app.rag.retrieval import RunbookChunk
    data=run_demo(on_reviewed=demonstrate)
    replay=data['extension']
    assert data['real_model_api_calls']==0 and data['incident_status']=='open'
    assert replay['decision_count_after_race']==0
    assert replay['rejection']['code']=='knowledge_published_after_validation'
    ledger=replay['publication_history']
    assert [r['version'] for r in ledger]==[1,2,3]
    assert ledger[0]['corpus_sha256']==ledger[2]['corpus_sha256']!=ledger[1]['corpus_sha256']
    for release in ledger:
        assert RunbookRetriever(tuple(RunbookChunk(**c) for c in release['chunks'])).corpus_sha256==release['corpus_sha256']
    assert [r['effective_status'] for r in replay['final']['items']]==['stale','approved']
    assert len(replay['decisions'])==1 and replay['decisions'][0]['request_id']==replay['new_request']['id']
    assert replay['new_request']['knowledge_version']==3
    assert replay['original_task_unchanged'] and replay['repair_executions']==0


def withdrawal(request, approval):
    return RepairRevocation(revocation_id=uuid4(),request_id=request['id'],approval_decision_id=approval['id'],
                            request_sha256=request['request_sha256'],reason='Controlled withdrawal fixture; no execution.')


def test_revocation_preserves_original_approval_and_task_and_cannot_be_reapproved(setup):
    path,service,proposal,_,_=setup
    request=propose(setup);verdict=decision(request)
    approval=service.decide(verdict,operator='local-test-operator')
    before=TaskService(path).get(str(proposal.task_id))
    body=withdrawal(request,approval)
    receipt=service.revoke(body,operator='local-test-operator')
    item=service.list(str(proposal.task_id))['items'][0]
    assert item['effective_status']=='revoked' and item['revocation_record']==receipt
    assert item['decision_record']==approval and not item['execution_available']
    assert service.decide(verdict,operator='local-test-operator')==approval  # historical receipt, not renewed authority
    assert service.list(str(proposal.task_id))['items'][0]['effective_status']=='revoked'
    with pytest.raises(ApprovalConflict):service.decide(decision(request),operator='local-test-operator')
    assert TaskService(path).get(str(proposal.task_id))==before
    with get_connection(path) as connection:assert connection.execute('SELECT status FROM incidents').fetchone()[0]=='open'


def test_revocation_retries_are_idempotent_and_conflicting_content_or_actor_rejected(setup):
    _,service,proposal,_,_=setup
    request=propose(setup);approval=service.decide(decision(request),operator='local-test-operator')
    body=withdrawal(request,approval);first=service.revoke(body,operator='local-test-operator')
    assert service.revoke(body,operator='local-test-operator')==first
    with pytest.raises(ApprovalConflict):service.revoke(body.model_copy(update={'reason':'changed'}),operator='local-test-operator')
    with pytest.raises(ApprovalConflict):service.revoke(body,operator='different-operator')
    with pytest.raises(ApprovalConflict):service.revoke(body.model_copy(update={'revocation_id':uuid4()}),operator='local-test-operator')
    assert service.list(str(proposal.task_id))['items'][0]['revocation_record']==first


def test_concurrent_revocations_create_exactly_one_immutable_record(setup):
    path,service,_,_,_=setup
    request=propose(setup);approval=service.decide(decision(request),operator='local-test-operator')
    body=withdrawal(request,approval)
    with ThreadPoolExecutor(max_workers=2) as pool:
        receipts=list(pool.map(lambda _:service.revoke(body,operator='local-test-operator'),range(2)))
    assert receipts[0]==receipts[1]
    with get_connection(path) as connection:assert connection.execute('SELECT COUNT(*) FROM repair_revocations').fetchone()[0]==1
    for sql in ('DELETE FROM repair_revocations','UPDATE repair_revocations SET reason=reason'):
        with pytest.raises(sqlite3.IntegrityError):
            with get_connection(path) as connection:connection.execute(sql)


@pytest.mark.parametrize('state',['pending','rejected'])
def test_only_an_actual_approval_can_be_revoked(setup,state):
    path,service,_,_,_=setup
    request=propose(setup)
    approval=service.decide(decision(request,'reject'),operator='local-test-operator') if state=='rejected' else {'id':str(uuid4())}
    with pytest.raises(ApprovalConflict):service.revoke(withdrawal(request,approval),operator='local-test-operator')
    with get_connection(path) as connection:assert connection.execute('SELECT COUNT(*) FROM repair_revocations').fetchone()[0]==0


@pytest.mark.parametrize('mutation',['request','hash','approval'])
def test_revocation_binds_exact_request_hash_and_approval_id(setup,mutation):
    path,service,proposal,_,_=setup
    request=propose(setup);approval=service.decide(decision(request),operator='local-test-operator')
    body=withdrawal(request,approval)
    if mutation=='request':body.request_id=uuid4()
    elif mutation=='hash':body.request_sha256='0'*64
    else:
        other=service.propose(proposal.model_copy(update={'request_id':uuid4()}),operator='local-test-operator')
        other_approval=service.decide(decision(other),operator='local-test-operator')
        body=RepairRevocation.model_validate({**body.model_dump(mode='json'),'approval_decision_id':other_approval['id']})
    with pytest.raises((ApprovalConflict,LookupError)):service.revoke(body,operator='local-test-operator')
    with get_connection(path) as connection:assert connection.execute('SELECT COUNT(*) FROM repair_revocations').fetchone()[0]==0


def test_revocation_works_when_expired_or_stale_and_current_knowledge_files_are_invalid(setup,monkeypatch):
    _,service,proposal,clock,_=setup
    request=propose(setup);approval=service.decide(decision(request),operator='local-test-operator')
    def invalid_files():raise ValueError('PRIVATE_KNOWLEDGE_PARSER_ERROR')
    monkeypatch.setattr(RunbookRetriever,'from_directory',invalid_files)
    assert service.list(str(proposal.task_id))['items'][0]['effective_status']=='stale'
    clock[0]+=timedelta(hours=1)
    assert service.list(str(proposal.task_id))['items'][0]['effective_status']=='expired'
    service.revoke(withdrawal(request,approval),operator='local-test-operator')
    view=service.list(str(proposal.task_id))
    assert view['items'][0]['effective_status']=='revoked' and not view['knowledge_files_available']
    assert 'PRIVATE_KNOWLEDGE_PARSER_ERROR' not in json.dumps(view)


def test_actual_mock_worker_revocation_demo_preserves_approval_but_withdraws_authority():
    from app.revocation_demo import demonstrate
    from app.investigation.review_demo import run_demo
    data=run_demo(on_reviewed=demonstrate)
    replay=data['extension']
    assert data['real_model_api_calls']==0 and data['incident_status']=='open'
    assert replay['before']['items'][0]['effective_status']=='approved'
    assert replay['after_revoke']['items'][0]['effective_status']=='revoked'
    assert replay['after_revoke']['items'][0]['decision_record']==replay['approval_receipt']
    assert replay['after_revoke']['items'][0]['revocation_record']==replay['revocation_receipt']
    assert [i['effective_status'] for i in replay['final']['items']]==['revoked','approved']
    assert replay['original_task_unchanged'] and replay['repair_executions']==0


def test_revocation_does_not_reactivate_after_a_b_a_publication(setup):
    path,service,proposal,_,_=setup
    request=propose(setup);approval=service.decide(decision(request),operator='local-test-operator')
    service.revoke(withdrawal(request,approval),operator='local-test-operator')
    source=RunbookRetriever.from_directory()
    publish_knowledge(path,operator='controlled-publisher',retriever=publication_b(source))
    publish_knowledge(path,operator='controlled-publisher',retriever=source)
    assert service.list(str(proposal.task_id))['items'][0]['effective_status']=='revoked'


def test_failed_revocation_insert_rolls_back_without_changing_approval(setup):
    path,service,proposal,_,_=setup
    request=propose(setup);approval=service.decide(decision(request),operator='local-test-operator')
    with get_connection(path) as connection:connection.execute("CREATE TRIGGER fail_revoke BEFORE INSERT ON repair_revocations BEGIN SELECT RAISE(ABORT,'fail'); END")
    with pytest.raises(sqlite3.IntegrityError):service.revoke(withdrawal(request,approval),operator='local-test-operator')
    item=service.list(str(proposal.task_id))['items'][0]
    assert item['effective_status']=='approved' and item['revocation_record'] is None and item['decision_record']==approval


def test_revocation_cli_and_read_only_api_and_agent_tool_boundary(setup,tmp_path):
    path,service,proposal,_,_=setup
    request=propose(setup);approval=service.decide(decision(request),operator='local-test-operator')
    payload=tmp_path/'withdraw.json';payload.write_text(withdrawal(request,approval).model_dump_json(),encoding='utf-8')
    process=subprocess.run([sys.executable,'-X','utf8','-B','-m','app.approvals','--database',str(path),
        'revoke','--file',str(payload),'--operator','local-test-operator'],cwd=ROOT,capture_output=True,text=True,encoding='utf-8',timeout=15)
    assert process.returncode==0,process.stderr
    with TestClient(create_app(path,model_config=ModelConfig())) as api:
        route=f'/api/v1/tasks/{proposal.task_id}/repair-requests'
        assert api.get(route).json()['items'][0]['effective_status']=='revoked'
        assert api.post(route,json={}).status_code==405
        assert api.post('/api/v1/services/orders/tools/revoke_repair',json={'parameters':{'service':'orders'}}).status_code==404


def test_revocation_schema_upgrade_preserves_approval_and_rolls_back_ddl_failure(setup,monkeypatch):
    path,service,proposal,_,_=setup
    request=propose(setup);approval=service.decide(decision(request),operator='local-test-operator')
    with get_connection(path) as connection:connection.execute('DROP TABLE repair_revocations')
    from app.persistence import database
    original=database.TASK_COLUMNS
    monkeypatch.setattr(database,'TASK_COLUMNS',{**original,'invalid_column':'NOT VALID SQL !'})
    with pytest.raises(sqlite3.DatabaseError):initialize_database(path)
    with get_connection(path) as connection:
        assert connection.execute("SELECT name FROM sqlite_master WHERE name='repair_revocations'").fetchone() is None
        assert dict(connection.execute('SELECT * FROM repair_decisions').fetchone())==approval
    monkeypatch.setattr(database,'TASK_COLUMNS',original)
    initialize_database(path);initialize_database(path)
    item=service.list(str(proposal.task_id))['items'][0]
    assert item['effective_status']=='approved' and item['revocation_record'] is None
    service.revoke(withdrawal(request,approval),operator='local-test-operator')
