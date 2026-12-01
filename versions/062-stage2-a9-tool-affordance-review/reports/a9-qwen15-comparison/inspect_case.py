"""Mechanical evidence checks only; semantic/handoff review must remain separate."""
import argparse
import json
from pathlib import Path


def inspect(case_dir):
    outcome=json.loads((case_dir/'outcome.json').read_text(encoding='utf-8'))
    report=json.loads((case_dir/'diagnosis.json').read_text(encoding='utf-8'))
    calls=json.loads((case_dir/'model-calls.json').read_text(encoding='utf-8'))
    checks=report.get('checks') or {}
    decisions=[];usage=[]
    for call in calls:
        raw=call.get('raw_response')
        if not raw: continue
        try:
            response=json.loads(raw)
            usage.append(response.get('usage'))
            text=response['choices'][0]['message']['content']
            if '\nDiagnosis evidence: ' not in call['request']['messages'][0]['content']:
                decisions.append(json.loads(text))
        except (ValueError,KeyError,TypeError): pass
    return {'engineering':{'passed':outcome['task']['status']=='succeeded'
                and checks.get('structure_passed') is True and checks.get('integrity_passed') is True,
            'task_status':outcome['task']['status'],'error_code':outcome['task'].get('error_code'),
            'report_error_code':report.get('error_code'),'original_checks':checks},
            'investigation':{'status':'requires_independent_statement_review','passed':None},
            'handoff':{'status':'requires_reason_owner_action_review','passed':None,
                       'actual_notification_sent':False},
            'specific_root_localized':None,'decisions':decisions,'usage':usage,
            'generation_requests':len(calls),'remote_calls':0,'api_fee':0,
            'important':'A legal JSON, exact fact slot or actual quote substring is not semantic support. Do not auto-promote original overall_passed.'}


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('directory',type=Path);args=parser.parse_args()
    target=args.directory/'mechanical-review.json'
    assert not target.exists()
    target.write_text(json.dumps(inspect(args.directory),ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
