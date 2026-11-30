"""Replay publication/approval races in a temporary DB; no model API or execution."""

import argparse
import json
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

from app.approvals import ApprovalConflict, ApprovalService, RepairDecision, RepairProposal
from app.investigation.review_demo import run_demo
from app.investigation.reviews import ReviewService
from app.persistence.database import get_connection
from app.rag.publications import publish_knowledge
from app.rag.retrieval import RunbookRetriever
from app.tasks.service import TaskService


class ControlledPublicationRace(ApprovalService):
    """Demo-only fault injection after real validation, before its write transaction."""
    after_validation = None

    def _context(self, *args):
        checked = super()._context(*args)
        if self.after_validation is not None:
            callback, self.after_validation = self.after_validation, None
            callback()
        return checked


def demonstrate(database_path: Path, task_id: str) -> dict:
    source_a = RunbookRetriever.from_directory()
    source_b = RunbookRetriever((replace(source_a.chunks[0],title=source_a.chunks[0].title+' [replay B]'),*source_a.chunks[1:]))
    initial_task = TaskService(database_path).get(task_id)
    release_a = publish_knowledge(database_path,operator='controlled-replay-publisher',retriever=source_a)
    service = ControlledPublicationRace(database_path)
    proposal = RepairProposal(request_id=uuid4(),task_id=task_id,
        review_id=ReviewService(database_path).list(task_id)['latest_current_review_id'],
        expected_attempt=initial_task['attempt'],action='simulate_restart_service',parameters={'service':'orders'},
        reason='Controlled replay proposal only; no human authorization or action execution.')
    old = service.propose(proposal,operator='controlled-replay-operator')
    old_decision = RepairDecision(decision_id=uuid4(),request_id=old['id'],request_sha256=old['request_sha256'],
                                 decision='approve',reason='Controlled race input; must be rejected.')
    published_b = []
    service.after_validation = lambda: published_b.append(publish_knowledge(
        database_path,operator='controlled-replay-publisher',retriever=source_b))
    try:
        service.decide(old_decision,operator='controlled-replay-operator')
    except ApprovalConflict as error:
        if 'published after validation' not in str(error): raise
        rejection = {'code':'knowledge_published_after_validation','message':str(error)}
    else:
        raise AssertionError('Race incorrectly allowed an approval')
    with get_connection(database_path) as connection:
        decision_count_after_race = connection.execute('SELECT COUNT(*) FROM repair_decisions').fetchone()[0]
    assert decision_count_after_race == 0
    after_b = service.list(task_id)
    release_a_again = publish_knowledge(database_path,operator='controlled-replay-publisher',retriever=source_a)
    after_aba = service.list(task_id)
    assert after_aba['items'][0]['effective_status'] == 'stale'
    assert release_a['corpus_sha256'] == release_a_again['corpus_sha256'] != published_b[0]['corpus_sha256']
    assert release_a['version'] < published_b[0]['version'] < release_a_again['version']
    new_proposal = proposal.model_copy(update={'request_id':uuid4()})
    new = service.propose(new_proposal,operator='controlled-replay-operator')
    new_decision = RepairDecision(decision_id=uuid4(),request_id=new['id'],request_sha256=new['request_sha256'],
                                 decision='approve',reason='Controlled new-version approval fixture only.')
    receipt = service.decide(new_decision,operator='controlled-replay-operator')
    final = service.list(task_id)
    with get_connection(database_path) as connection:
        rows = [dict(r) for r in connection.execute('SELECT * FROM knowledge_releases ORDER BY version')]
        for row in rows: row['chunks'] = json.loads(row.pop('chunks_json'))
        decisions = [dict(r) for r in connection.execute('SELECT * FROM repair_decisions')]
    assert [i['effective_status'] for i in final['items']] == ['stale','approved']
    assert len(decisions) == 1 and decisions[0]['request_id'] == new['id']
    assert TaskService(database_path).get(task_id) == initial_task
    return {'mode':'controlled_mock_review_and_approval_replay_not_human_authorization',
        'original_request':old,'rejected_decision_input':old_decision.model_dump(mode='json'),
        'rejection':rejection,'decision_count_after_race':decision_count_after_race,
        'after_b':after_b,'after_aba':after_aba,'publication_history':rows,
        'new_request':new,'new_decision_input':new_decision.model_dump(mode='json'),
        'new_decision_receipt':receipt,'decisions':decisions,'final':final,
        'original_task_unchanged':True,'repair_executions':0,'project_runbook_files_modified':False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,default=Path('reports/a8-knowledge-release-replay/demo'))
    args = parser.parse_args()
    if args.output.exists(): parser.error('Preserve history; choose a new output directory')
    data = run_demo(on_reviewed=demonstrate)
    args.output.mkdir(parents=True,exist_ok=False)
    (args.output/'publication-approval-replay.json').write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({'versions':[r['version'] for r in data['extension']['publication_history']],
        'decision_count_after_race':data['extension']['decision_count_after_race'],
        'final_statuses':[i['effective_status'] for i in data['extension']['final']['items']],
        'real_model_api_calls':0,'repair_executions':0}))


if __name__ == '__main__': main()
