"""Offline notification lifecycle; model and review judgments are controlled fixtures."""

import argparse
import json
from pathlib import Path

from app.investigation.review_demo import run_demo


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=Path('reports/a8-local-notifications/demo'))
    args = parser.parse_args()
    if args.output.exists(): parser.error('Choose a new output directory; preserve history')
    data = run_demo()
    before = data['notification_before_review']
    after = data['notifications_api']
    assert before == after and len(after['items']) == 1
    assert after['items'][0]['payload']['review_status'] == 'needs_review'
    assert not after['external_delivery_performed'] and not after['items'][0]['payload']['approval_granted']
    args.output.mkdir(parents=True, exist_ok=False)
    (args.output/'notification-lifecycle.json').write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({'notifications':len(after['items']),'status':after['items'][0]['status'],
                      'external_delivery':False,'incident_status':data['incident_status'],
                      'original_task_unchanged':data['original_task_unchanged']}))


if __name__ == '__main__': main()
