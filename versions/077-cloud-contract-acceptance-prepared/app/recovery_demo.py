"""Actual local CLI recovery verification on explicitly synthetic collected observations."""

import argparse
import json
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

from app.investigation.review_demo import run_demo
from app.persistence.database import get_connection
from app.simulation_demo import demonstrate as simulate
from app.tasks.service import TaskService


def demonstrate(database_path: Path, task_id: str, *, conflicting_duplicate: bool = False) -> dict:
    original_task = TaskService(database_path).get(task_id)
    with get_connection(database_path) as connection:
        old_id = connection.execute('INSERT INTO metric_samples(service,metric,value,observed_at) VALUES (?,?,?,?)',
            ('orders','error_rate',0.01,(datetime.now(UTC)-timedelta(seconds=1)).isoformat())).lastrowid
    simulation = simulate(database_path,task_id)
    effect = simulation['effects'][0]
    responses, calls = [], []
    def verify():
        process = subprocess.run([sys.executable,'-X','utf8','-B','-m','app.recovery','--database',str(database_path),
            'verify','--effect-id',effect['id'],'--operator','controlled-recovery-fixture'],
            cwd=Path(__file__).resolve().parents[1],capture_output=True,text=True,encoding='utf-8',timeout=20)
        calls.append({'effect_id':effect['id'],'exit_code':process.returncode,'stdout':process.stdout,'stderr':process.stderr})
        assert process.returncode==0,process.stderr
        responses.append(json.loads(process.stdout))
    def collect(value, observed_at):
        with get_connection(database_path) as connection:
            return connection.execute('INSERT INTO metric_samples(service,metric,value,observed_at) VALUES (?,?,?,?)',
                ('orders','error_rate',value,observed_at)).lastrowid
    verify()  # Pre-effect observations cannot count.
    first_at = datetime.now(UTC).isoformat()
    first_id = collect(0.01,first_at)
    verify()  # One real collection is insufficient.
    duplicate_id = collect(0.18 if conflicting_duplicate else 0.01,first_at)
    verify()  # A repeated observation time is not a new recovery point.
    second_id = collect(0.02,datetime.now(UTC).isoformat())
    verify()
    proof_ids = [first_id,second_id]
    if conflicting_duplicate:
        third_id = collect(0.01,datetime.now(UTC).isoformat())
        proof_ids = [second_id,third_id]
        verify()
    verify()  # Idempotent historical result, no second closure/record.
    with get_connection(database_path) as connection:
        count = connection.execute('SELECT COUNT(*) FROM recovery_records').fetchone()[0]
        incident = dict(connection.execute('SELECT * FROM incidents WHERE id=?',(effect['incident_id'],)).fetchone())
    assert count==1 and incident['status']=='resolved'
    assert original_task==TaskService(database_path).get(task_id)
    simulation['recovery'] = {'mode':'explicitly_synthetic_monitoring_samples_not_real_health_measurements',
        'old_sample_id':old_id,'duplicate_sample_id':duplicate_id,'proof_sample_ids':proof_ids,
        'conflicting_duplicate_fixture':conflicting_duplicate,
        'cli_calls':calls,'statuses':[r['status'] for r in responses],'last_response':responses[-1],
        'record_count':count,'incident':incident,'original_task_unchanged':True,
        'causal_repair_success_claimed':False}
    return simulation


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,default=Path('reports/a8-recovery-verification/demo'))
    parser.add_argument('--conflicting-duplicate',action='store_true',help='Inject contradictory synthetic observations for offline verification')
    args = parser.parse_args()
    if args.output.exists():parser.error('Preserve history; choose a new output directory')
    data = run_demo(on_reviewed=lambda path,task_id:demonstrate(path,task_id,conflicting_duplicate=args.conflicting_duplicate))
    # The reused investigation harness captured its status before the callback.
    # Preserve that historical value and expose the verified final status.
    data['incident_status_before_recovery'] = data['incident_status']
    data['incident_status'] = data['extension']['recovery']['incident']['status']
    args.output.mkdir(parents=True,exist_ok=False)
    (args.output/'recovery-lifecycle.json').write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding='utf-8')
    proof = data['extension']['recovery']
    print(json.dumps({'statuses':proof['statuses'],'recovery_records':proof['record_count'],
        'incident_status':proof['incident']['status'],'real_model_api_calls':0}))


if __name__ == '__main__':main()
