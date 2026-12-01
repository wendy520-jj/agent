"""Offline initial prompt previews and reproducible frozen-file manifest."""
import hashlib
import json
from pathlib import Path
from datetime import datetime

import httpx

from app.inference.local_investigation import local_investigation_config
from app.inference.local_probe import LocalProbeProvider
from app.inference.manager import InferenceManager
from app.investigation.graph import InvestigationGraph
from app.investigation.inputs import build_initial_alert
from app.tools.investigation import create_registry

ROOT = Path(__file__).resolve().parent


def main():
    assert not (ROOT/'freeze.json').exists()
    client = httpx.AsyncClient(transport=httpx.MockTransport(lambda r: None))
    graph = InvestigationGraph(InferenceManager(LocalProbeProvider(local_investigation_config(),client)),
        create_registry(Path('.runtime/never-used.sqlite3')),history_lookback=True)
    previews=[]
    for file in sorted((ROOT/'cases').glob('*.json')):
        r=json.loads(file.read_text(encoding='utf-8'))
        alert=build_initial_alert(event_id='00000000-0000-4000-8000-000000000001',service=r['service'],
            alert_at=datetime.fromisoformat(r['alert_at']),samples=r['alert_samples'])
        state={'initial_alert':alert.model_dump(mode='json'),'evidence':[],'trace':[],'model_calls':0,
               'tool_calls':0,'seen_requests':[],'decision':None,'pending_request':None,
               'status':'running','stop_reason':None,'notes':[]}
        prompt=graph._prompt(state)
        assert all(x not in prompt for x in ['fixture_id','scenario_id','dependency_mode','root_cause'])
        target=ROOT/('initial-'+file.stem+'.txt');target.write_text(prompt,encoding='utf-8');previews.append(target)
        target=ROOT/('constraint-'+file.stem+'.json')
        target.write_text(json.dumps(graph._decision_schema(state),ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
        previews.append(target)
    files=[p for folder in ['app','tests'] for p in Path(folder).rglob('*')
           if p.is_file() and '__pycache__' not in p.parts]
    files += list((ROOT/'cases').glob('*.json')) + previews
    files += [ROOT/n for n in ['oracles.json','accepted-criteria.json','run_group.py','inspect_case.py','prepare_freeze.py']]
    files += [Path(n) for n in ['pyproject.toml','requirements-dev.lock']]
    manifest={'frozen_before_generation':True,'automatic_retries':0,'remote_model_calls':0,'api_fee_limit':0,
        'shared_generation_ceiling':17,'per_group_ceiling':17,'no_case_retries':True,
        'before_load_min_available_gib':3.5,'during_generation_min_available_gib':1,
        'files':{str(p.relative_to(Path.cwd()) if p.is_absolute() else p).replace('\\','/'):
                 hashlib.sha256(p.read_bytes()).hexdigest() for p in files}}
    (ROOT/'freeze.json').write_text(json.dumps(manifest,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    print(json.dumps({'frozen_files':len(manifest['files']),'previews':len(previews),'model_generations':0}))


if __name__=='__main__': main()
