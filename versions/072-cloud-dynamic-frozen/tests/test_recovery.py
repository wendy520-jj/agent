import json
import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from threading import Barrier

import pytest

from app.monitor.incidents import IncidentService
from app.monitor.simulator import MetricSample
from app.persistence.database import get_connection, initialize_database
from app.recovery import RecoveryService

# Share the existing, transactionally approved simulation fixture; no duplicate
# setup or fabricated execution row. pytest's default import mode adds tests/.
from test_simulation import case as simulation_case, execute

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def recovered_case(simulation_case):
    c=simulation_case
    c.effect=execute(c)['effect']
    c.boundary=datetime.fromisoformat(c.effect['created_at'])
    c.clock[0]=c.boundary+timedelta(seconds=20)
    c.recovery=RecoveryService(c.path,clock=lambda:c.clock[0])
    return c


def collect(c,value,second,*,service='orders',metric='error_rate',offset=None):
    at=c.boundary+timedelta(seconds=second)
    if offset is not None:at=at.astimezone(offset)
    with get_connection(c.path) as connection:
        return connection.execute('INSERT INTO metric_samples(service,metric,value,observed_at) VALUES (?,?,?,?)',
                                  (service,metric,value,at.isoformat())).lastrowid


def verify(c):
    return c.recovery.verify(c.effect['id'],operator='controlled-recovery-operator')


def record_count(c):
    with get_connection(c.path) as connection:return connection.execute('SELECT COUNT(*) FROM recovery_records').fetchone()[0]


def test_old_or_equal_time_samples_cannot_verify_recovery(recovered_case):
    c=recovered_case
    for second in (-2,-1,0):collect(c,0.01,second)
    result=verify(c)
    assert result['status']=='pending' and result['recovery_count']==0
    assert result['ignored']['at_or_before_effect']==3 and record_count(c)==0
    assert IncidentService(c.path).list_incidents('orders')[0]['status']=='open'


def test_samples_collected_before_effect_cannot_be_used_even_with_later_timestamps(simulation_case):
    c=simulation_case;c.boundary=c.clock[0]
    old=[collect(c,0.01,1),collect(c,0.02,2)]
    c.effect=execute(c)['effect'];c.clock[0]+=timedelta(seconds=20)
    c.recovery=RecoveryService(c.path,clock=lambda:c.clock[0])
    assert c.effect['sample_id_watermark']==max(old)
    assert verify(c)['status']=='pending'
    first=collect(c,0.01,3)
    assert verify(c)['recovery_count']==1 and record_count(c)==0
    second=collect(c,0.02,4)
    result=verify(c)
    assert result['status']=='verified'
    assert [s['sample_id'] for s in result['record']['evidence']]==[first,second]


def test_duplicate_samples_and_repeated_verification_cannot_manufacture_a_streak(recovered_case):
    c=recovered_case
    for _ in range(3):collect(c,0.01,1)
    for _ in range(2):
        result=verify(c)
        assert result['status']=='pending' and result['recovery_count']==1 and record_count(c)==0
    assert result['ignored']['duplicate_or_out_of_order']==2
    collect(c,0.02,2)
    assert verify(c)['status']=='verified' and record_count(c)==1


@pytest.mark.parametrize('values',[[0.01],[0.03,0.02],[0.01,0.04],[0.01,0.18],[0.01,0.18,0.02],[0.01,0.02,0.18]])
def test_incomplete_or_broken_recovery_streak_does_not_pass(recovered_case,values):
    c=recovered_case
    for second,value in enumerate(values,1):collect(c,value,second)
    assert verify(c)['status']=='pending' and record_count(c)==0
    assert IncidentService(c.path).list_incidents('orders')[0]['status']=='open'


def test_only_same_service_and_original_metric_are_used(recovered_case):
    c=recovered_case
    for second in (1,2):
        collect(c,0.01,second,service='payments')
        collect(c,0.01,second,metric='latency_ms')
    assert verify(c)['status']=='pending'
    first=collect(c,0.01,3);second=collect(c,0.02,4)
    result=verify(c)
    assert [s['sample_id'] for s in result['record']['evidence']]==[first,second]


def test_valid_post_effect_streak_closes_via_incident_service_and_keeps_exact_evidence(recovered_case):
    c=recovered_case
    first=collect(c,0.01,1);second=collect(c,0.02,2)
    before_task=c.tasks.get(str(c.proposal.task_id))
    result=verify(c)
    assert result['status']=='verified' and result['record']['resolution_mode']=='closed_by_verifier'
    assert result['record']['effect_id']==c.effect['id']
    assert [s['sample_id'] for s in result['record']['evidence']]==[first,second]
    assert json.loads(result['record']['rule_json'])['recovery_threshold']==0.03
    with get_connection(c.path) as connection:
        incident=connection.execute('SELECT * FROM incidents').fetchone()
        state=connection.execute('SELECT * FROM detector_states').fetchone()
        assert incident['status']=='resolved' and incident['resolved_at']==result['record']['last_observed_at']
        assert state['abnormal']==0 and state['recovery_count']==0
        assert state['last_observed_at']==incident['resolved_at']
        assert connection.execute('SELECT COUNT(*) FROM simulated_repair_effects').fetchone()[0]==1
    assert c.tasks.get(str(c.proposal.task_id))==before_task
    assert verify(c)['replayed'] and record_count(c)==1


def test_concurrent_verification_writes_only_one_record(recovered_case):
    c=recovered_case
    collect(c,0.01,1);collect(c,0.02,2)
    barrier=Barrier(2)
    def run(_):barrier.wait(timeout=10);return verify(c)
    with ThreadPoolExecutor(max_workers=2) as pool:results=list(pool.map(run,range(2)))
    assert record_count(c)==1 and len({r['record']['id'] for r in results})==1
    assert sorted(r['replayed'] for r in results)==[False,True]


def test_recovery_record_failure_rolls_back_incident_detector_and_evidence(recovered_case):
    c=recovered_case
    collect(c,0.01,1);collect(c,0.02,2)
    with get_connection(c.path) as connection:
        before={t:[dict(r) for r in connection.execute(f'SELECT * FROM {t}')] for t in ('incidents','detector_states','incident_evidence')}
        connection.execute("CREATE TRIGGER fail_recovery BEFORE INSERT ON recovery_records BEGIN "
            "SELECT CASE WHEN (SELECT status FROM incidents WHERE id=NEW.incident_id) != 'resolved' THEN RAISE(ABORT,'not closed') END; "
            "SELECT RAISE(ABORT,'controlled recovery failure'); END")
    with pytest.raises(sqlite3.IntegrityError,match='controlled recovery failure'):verify(c)
    with get_connection(c.path) as connection:
        assert {t:[dict(r) for r in connection.execute(f'SELECT * FROM {t}')] for t in before}==before
        connection.execute('DROP TRIGGER fail_recovery')
    assert record_count(c)==0
    assert verify(c)['status']=='verified' and record_count(c)==1


def test_natural_recovery_without_effect_is_unchanged(simulation_case):
    c=simulation_case;service=IncidentService(c.path)
    at=datetime.fromisoformat(c.tasks.get(str(c.proposal.task_id))['result']['graph_state']['initial_alert']['alert_at'])
    assert service.process_sample(MetricSample('orders','error_rate',0.01,at+timedelta(seconds=1))).action=='none'
    assert service.process_sample(MetricSample('orders','error_rate',0.02,at+timedelta(seconds=2))).action=='resolved'
    assert record_count(c)==0


def test_natural_pre_effect_streak_is_not_reused_for_post_effect_verification(simulation_case):
    c=simulation_case;service=IncidentService(c.path)
    c.boundary=c.clock[0]
    service.process_sample(MetricSample('orders','error_rate',0.01,c.boundary-timedelta(seconds=1)))
    # Updating detector progress invalidates the original approval. Create a
    # new reviewed context rather than bypassing the executor's guards.
    from app.investigation.reviews import ReviewService, ReviewSubmission
    from app.approvals import RepairDecision
    from uuid import UUID, uuid4
    body=c.review_body;body['review_id']=str(uuid4())
    review=ReviewService(c.path).submit(str(c.proposal.task_id),ReviewSubmission.model_validate(body),operator='controlled-fixture')
    proposal=c.proposal.model_copy(update={'request_id':uuid4(),'review_id':UUID(review['id'])})
    request=c.approvals.propose(proposal,operator='controlled-operator')
    approved=c.approvals.decide(RepairDecision(decision_id=uuid4(),request_id=request['id'],request_sha256=request['request_sha256'],
        decision='approve',reason='Controlled refreshed approval.'),operator='controlled-operator')
    from app.simulation import SimulationCommand
    command=SimulationCommand(execution_id=uuid4(),request_id=request['id'],approval_decision_id=approved['id'],request_sha256=request['request_sha256'])
    c.effect=execute(c,command)['effect'];c.clock[0]+=timedelta(seconds=20)
    c.recovery=RecoveryService(c.path,clock=lambda:c.clock[0])
    first=collect(c,0.01,1)
    natural=service.process_sample(MetricSample('orders','error_rate',0.01,c.boundary+timedelta(seconds=1)))
    assert natural.action=='resolved'
    assert verify(c)['status']=='pending' and record_count(c)==0
    second=collect(c,0.02,2)
    result=verify(c)
    assert result['status']=='verified' and result['record']['resolution_mode']=='already_resolved'
    assert [s['sample_id'] for s in result['record']['evidence']]==[first,second]
    assert service.list_incidents('orders')[0]['resolved_at']==natural.incident['resolved_at']


def test_no_backwards_detector_update_or_wrong_lifecycle_closure(recovered_case):
    c=recovered_case
    collect(c,0.01,1);collect(c,0.02,2)
    IncidentService(c.path).process_sample(MetricSample('orders','error_rate',0.18,c.boundary+timedelta(seconds=5)))
    with pytest.raises(ValueError,match='Newer detection'):verify(c)
    assert record_count(c)==0 and IncidentService(c.path).list_incidents('orders')[0]['status']=='open'


def test_future_observations_do_not_verify_current_recovery(recovered_case):
    c=recovered_case
    collect(c,0.01,1);collect(c,0.02,2);collect(c,0.18,100)
    result=verify(c)
    assert result['status']=='pending' and result['ignored']['future']==1 and record_count(c)==0


def test_collection_boundary_is_first_effect_not_later_execution_receipt(recovered_case):
    from test_simulation import second_approval
    c=recovered_case
    first=collect(c,0.01,1);second=collect(c,0.02,2)
    later=execute(c,second_approval(c))
    assert later['effect']['id']==c.effect['id'] and later['effect']['created_at']==c.effect['created_at']
    assert later['effect']['sample_id_watermark']==c.effect['sample_id_watermark']
    assert [s['sample_id'] for s in verify(c)['record']['evidence']]==[first,second]


def test_legacy_effect_without_collection_watermark_cannot_be_guessed(recovered_case):
    c=recovered_case
    with get_connection(c.path) as connection:connection.execute('ALTER TABLE simulated_repair_effects DROP COLUMN sample_id_watermark')
    initialize_database(c.path)
    collect(c,0.01,1);collect(c,0.02,2)
    assert verify(c)['status']=='unverifiable_legacy_effect' and record_count(c)==0


def test_recovery_records_are_immutable_and_cli_replays_evidence(recovered_case):
    c=recovered_case
    collect(c,0.01,1);collect(c,0.02,2);verified=verify(c)
    for sql in ('DELETE FROM recovery_records','UPDATE recovery_records SET verified_by=verified_by'):
        with pytest.raises(sqlite3.IntegrityError):
            with get_connection(c.path) as connection:connection.execute(sql)
    process=subprocess.run([sys.executable,'-X','utf8','-B','-m','app.recovery','--database',str(c.path),
        'verify','--effect-id',c.effect['id'],'--operator','controlled-cli'],cwd=ROOT,capture_output=True,text=True,encoding='utf-8',timeout=15)
    assert process.returncode==0,process.stderr
    result=json.loads(process.stdout)
    assert result['replayed'] and result['record']==verified['record'] and record_count(c)==1


def test_old_effect_does_not_close_a_new_incident_lifecycle(recovered_case):
    c=recovered_case;service=IncidentService(c.path)
    for value,second in ((0.01,1),(0.02,2),(0.18,3),(0.18,4)):
        update=service.process_sample(MetricSample('orders','error_rate',value,c.boundary+timedelta(seconds=second)))
    assert update.action=='created' and update.incident['id']!=c.effect['incident_id']
    collect(c,0.01,5);collect(c,0.02,6)
    with pytest.raises(ValueError,match='new incident lifecycle'):verify(c)
    with get_connection(c.path) as connection:
        assert connection.execute('SELECT status FROM incidents WHERE id=?',(update.incident['id'],)).fetchone()[0]=='open'
    assert record_count(c)==0


def test_oversized_window_fails_closed_instead_of_skipping_observations(recovered_case):
    from app.recovery import MAX_SAMPLES
    c=recovered_case;c.clock[0]=c.boundary+timedelta(seconds=MAX_SAMPLES+10)
    with get_connection(c.path) as connection:
        connection.executemany('INSERT INTO metric_samples(service,metric,value,observed_at) VALUES (?,?,?,?)',
            [('orders','error_rate',0.01,(c.boundary+timedelta(seconds=i)).isoformat()) for i in range(1,MAX_SAMPLES+2)])
    assert verify(c)['status']=='window_limit_exceeded' and record_count(c)==0


def test_recovery_upgrade_failure_preserves_legacy_effect_without_watermark(recovered_case,monkeypatch):
    c=recovered_case
    with get_connection(c.path) as connection:
        connection.execute('DROP TABLE recovery_records')
        connection.execute('ALTER TABLE simulated_repair_effects DROP COLUMN sample_id_watermark')
        before=dict(connection.execute('SELECT * FROM simulated_repair_effects').fetchone())
    from app.persistence import database
    original=database.EFFECT_COLUMNS
    monkeypatch.setattr(database,'EFFECT_COLUMNS',{**original,'invalid_column':'NOT VALID SQL !'})
    with pytest.raises(sqlite3.DatabaseError):initialize_database(c.path)
    with get_connection(c.path) as connection:
        assert connection.execute("SELECT name FROM sqlite_master WHERE name='recovery_records'").fetchone() is None
        assert dict(connection.execute('SELECT * FROM simulated_repair_effects').fetchone())==before
        assert 'sample_id_watermark' not in {r['name'] for r in connection.execute('PRAGMA table_info(simulated_repair_effects)')}
    monkeypatch.setattr(database,'EFFECT_COLUMNS',original)
    initialize_database(c.path);initialize_database(c.path)
    with get_connection(c.path) as connection:
        after=dict(connection.execute('SELECT * FROM simulated_repair_effects').fetchone())
    assert after.pop('sample_id_watermark') is None and after==before


def test_actual_cli_post_effect_recovery_lifecycle():
    from app.recovery_demo import demonstrate
    from app.investigation.review_demo import run_demo
    data=run_demo(on_reviewed=demonstrate)
    recovery=data['extension']['recovery']
    assert data['real_model_api_calls']==0
    assert recovery['statuses']==['pending','pending','pending','verified','verified']
    assert recovery['record_count']==1 and recovery['incident']['status']=='resolved'
    assert recovery['last_response']['replayed']
    assert [s['sample_id'] for s in recovery['last_response']['record']['evidence']]==recovery['proof_sample_ids']
    assert recovery['old_sample_id'] not in recovery['proof_sample_ids']
    assert recovery['original_task_unchanged']


@pytest.mark.parametrize('other_value',[0.18,0.04])
@pytest.mark.parametrize('healthy_first',[True,False])
def test_conflicting_values_at_one_timestamp_cannot_count_as_healthy_evidence(recovered_case,other_value,healthy_first):
    c=recovered_case
    for value in ([0.01,other_value] if healthy_first else [other_value,0.01]):collect(c,value,1)
    collect(c,0.02,2)
    result=verify(c)
    assert result['status']=='pending'
    assert result['ignored']['conflicting_timestamp_rows']==2 and len(result['conflicts'])==1
    assert record_count(c)==0 and IncidentService(c.path).list_incidents('orders')[0]['status']=='open'


def test_conflicting_timestamp_breaks_streak_but_two_new_clean_points_can_recover(recovered_case):
    c=recovered_case
    collect(c,0.01,1)
    conflict_ids=[collect(c,0.01,2),collect(c,0.18,2)]
    first=collect(c,0.02,3)
    assert verify(c)['status']=='pending' and record_count(c)==0
    second=collect(c,0.01,4)
    result=verify(c)
    assert result['status']=='verified'
    ids=[s['sample_id'] for s in result['record']['evidence']]
    assert ids==[first,second] and not set(ids).intersection(conflict_ids)


def test_equivalent_utc_timestamps_with_different_offsets_are_one_conflict(recovered_case):
    from datetime import timezone
    c=recovered_case
    collect(c,0.01,1,offset=timezone(timedelta(hours=8)))
    collect(c,0.18,1,offset=timezone(timedelta(hours=-5)))
    collect(c,0.02,2)
    assert verify(c)['status']=='pending' and record_count(c)==0


def test_same_value_duplicates_still_count_once_without_permanently_blocking_recovery(recovered_case):
    c=recovered_case
    first=collect(c,0.01,1)
    for _ in range(2):collect(c,0.01,1)
    second=collect(c,0.02,2)
    result=verify(c)
    assert result['status']=='verified'
    assert [s['sample_id'] for s in result['record']['evidence']]==[first,second]


def test_natural_duplicate_policy_is_preserved_even_when_independent_verification_rejects_conflict(recovered_case):
    c=recovered_case;service=IncidentService(c.path)
    for value,second in ((0.01,1),(0.18,1),(0.02,2)):
        collect(c,value,second)
        update=service.process_sample(MetricSample('orders','error_rate',value,c.boundary+timedelta(seconds=second)))
    assert update.action=='resolved'
    resolved=service.list_incidents('orders')[0]['resolved_at']
    assert verify(c)['status']=='pending' and record_count(c)==0
    assert service.list_incidents('orders')[0]['resolved_at']==resolved



def test_actual_cli_conflict_fixture_requires_two_clean_observations_after_conflict():
    from app.recovery_demo import demonstrate
    from app.investigation.review_demo import run_demo
    data=run_demo(on_reviewed=lambda path,task:demonstrate(path,task,conflicting_duplicate=True))
    recovery=data['extension']['recovery']
    assert recovery['statuses']==['pending','pending','pending','pending','verified','verified']
    responses=[json.loads(call['stdout']) for call in recovery['cli_calls']]
    conflict=responses[2]['conflicts'][0]
    assert len(conflict['samples'])==2 and {s['value'] for s in conflict['samples']}=={0.01,0.18}
    assert responses[3]['recovery_count']==1
    assert recovery['record_count']==1 and recovery['incident']['status']=='resolved'
    assert [s['sample_id'] for s in recovery['last_response']['record']['evidence']]==recovery['proof_sample_ids']
    assert recovery['duplicate_sample_id'] not in recovery['proof_sample_ids']
    assert not recovery['causal_repair_success_claimed']
