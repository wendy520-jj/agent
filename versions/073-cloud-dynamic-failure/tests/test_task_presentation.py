import asyncio
from copy import deepcopy
from datetime import datetime, timedelta
import json
from pathlib import Path
import subprocess
import sys

from fastapi.testclient import TestClient
import pytest

from app.main import create_app
from app.inference.local_investigation import dependency_records
from app.monitor.incidents import IncidentService
from app.monitor.simulator import MetricSample
from app.persistence.database import initialize_database, get_connection
from app.tasks.service import TaskService
from app.tools.investigation import create_registry, READ_TOOLS
from app.tools.registry import ToolContext

RECORD=Path('reports/a9-local-hybrid/qwen15/available/case/outcome.json')


@pytest.mark.parametrize('case,status,count',[
    ('available','available',2),('no_data','no_data',0),
    ('partial','available',1),('tool_failure','unavailable',0)])
def test_actual_api_and_detail_never_promote_failed_model(tmp_path,case,status,count):
    records=json.loads(Path(f'reports/a9-qwen15-comparison/cases/{case}.json').read_text(encoding='utf-8'))
    path=tmp_path/'view.sqlite3';initialize_database(path)
    at=datetime.fromisoformat(records['alert_at']);incidents=IncidentService(path)
    incidents.process_sample(MetricSample('orders','error_rate',.13,at-timedelta(seconds=1)))
    incident=incidents.process_sample(MetricSample('orders','error_rate',.13,at)).incident
    tasks=TaskService(path);task=tasks.enqueue(incident['id']);claim=tasks.claim()
    result=deepcopy(json.loads(RECORD.read_text(encoding='utf-8'))['task']['result'])
    result['task_id']=task['id'];result['attempt']=claim.attempt
    result['diagnosis_report']['catalogue']['event_id']=incident['id']
    graph=result['graph_state'];graph['initial_alert']['event_id']=incident['id']
    graph['initial_alert']['alert_at']=records['alert_at']
    for fact in graph['initial_alert']['metrics']:fact['observed_at']=records['alert_at']
    async def query():
        async def adapter(q):return await dependency_records(records,q)
        registry=create_registry(path,dependency_query=adapter)
        params={'service':'orders','start':(at-timedelta(minutes=5)).isoformat(),'end':at.isoformat(),'limit':100}
        actual=await registry.execute('query_dependency_metrics',params,ToolContext('orders',READ_TOOLS))
        return {'event':'tool_completed','request':{'tool':'query_dependency_metrics','parameters':params},
                'result':actual.model_dump(mode='json')}
    completed=asyncio.run(query())
    # Keep original failed report/notes and deliberately stale available handoff.
    graph['trace']=[x for x in graph['trace'] if x.get('event')!='tool_completed']+[completed]
    original_raw=result['diagnosis_report']['raw_output'];assert '阈值0.1' in original_raw
    # Archive replay fixture at the read boundary, not a new Worker completion.
    with get_connection(path) as connection:
        connection.execute("UPDATE tasks SET status='succeeded',result_json=? WHERE id=?",(json.dumps(result),task['id']))
    with TestClient(create_app(path)) as api:
        shown=api.get('/api/v1/tasks/'+task['id']).json()
        assert shown==tasks.detail(task['id'])
        formal=shown['result']['formal'];assert formal['queries'][0]['availability']==status
        assert len([f for f in formal['facts'] if f['evidence_id'].startswith('tool:')])==count
        assert '无数据' not in json.dumps(formal,ensure_ascii=False)
        assert '阈值0.1' not in json.dumps(formal,ensure_ascii=False)
        assert formal['comparisons'][0]['threshold']==.05
        assert formal['comparisons'][0]['result'] is True
        assert formal['root_cause']=='待确认' and formal['handoff']['recipient']
        draft=api.get('/api/v1/tasks/'+task['id']+'?include_draft=true').json()['result']['model_draft']
        assert draft['raw_output']==original_raw and draft['accepted'] is False
        assert shown['result']['model_draft']['label'].startswith('模型待审草稿')
        with get_connection(path) as connection:
            original_at=connection.execute('SELECT last_observed_at FROM detector_states').fetchone()[0]
            connection.execute("UPDATE detector_states SET last_observed_at=?",((at+timedelta(seconds=1)).isoformat(),))
        assert api.get('/api/v1/tasks/'+task['id']).json()['result']['formal']['comparisons']==[]
        with get_connection(path) as connection:
            connection.execute('UPDATE detector_states SET last_observed_at=?',(original_at,))
        # Missing or no-longer-bound rules must never be supplied by model text.
        with get_connection(path) as connection:connection.execute('DELETE FROM detector_states')
        assert api.get('/api/v1/tasks/'+task['id']).json()['result']['formal']['comparisons']==[]
    assert tasks.get(task['id'])['result']['diagnosis_report']['raw_output']==original_raw


def test_read_only_cli_hides_draft_by_default_and_preserves_original():
    before=RECORD.read_bytes()
    proc=subprocess.run([sys.executable,'-X','utf8','-B','-m','app.tasks.view','--record',str(RECORD)],
                        check=True,capture_output=True,encoding='utf-8')
    shown=json.loads(proc.stdout)
    assert shown['result']['formal']['queries'][0]['availability']=='available'
    assert len(shown['result']['formal']['facts'])==5
    assert shown['result']['formal']['comparisons']==[]
    assert 'raw_output' not in shown['result']['model_draft']
    assert RECORD.read_bytes()==before
