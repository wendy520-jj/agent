import json
from pathlib import Path
from app.investigation.compact import project


def test_projection_preserves_evidence_and_matches_service_injection():
    for model in ['qwen05','qwen15']:
        path=Path('reports/a9-qwen15-comparison')/model/'available/case/model-calls.json'
        for call in json.loads(path.read_text(encoding='utf-8')):
            prompt=call['request']['messages'][0]['content']
            if '\nPlanning input: ' not in prompt: continue
            output,payload,tools=project(prompt)
            assert len(output)<len(prompt)
            visible=json.loads(output.split('Tools:',1)[1].split('\nPlanning input: ',1)[0])
            assert all('service' not in t['parameters']['properties'] for t in visible)
            assert all('service' not in t['parameters'].get('required',[]) for t in visible)
            assert '优先寻找' not in output and '通用排查步骤' not in output
            new=json.loads(output.split('\nPlanning input: ',1)[1])
            assert new['alert_observations']==payload['alert_observations']
            assert new['completed_queries']==payload['completed_queries']
