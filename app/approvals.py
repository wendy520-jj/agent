"""Local operator decisions about a simulated action. No execution capability."""

import argparse
import json
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.investigation.report import assess_report, digest
from app.investigation.reviews import ReviewService
from app.persistence.database import get_connection
from app.rag.retrieval import RunbookRetriever
from app.rag.publications import current_publication


class ApprovalConflict(ValueError):
    pass


class ServiceTarget(BaseModel):
    model_config = ConfigDict(extra='forbid')
    service: str = Field(min_length=1, max_length=50, pattern=r'\S')


class RepairProposal(BaseModel):
    model_config = ConfigDict(extra='forbid')
    request_id: UUID
    task_id: UUID
    review_id: UUID
    expected_attempt: int = Field(strict=True, ge=1)
    action: Literal['simulate_restart_service']
    parameters: ServiceTarget
    reason: str = Field(min_length=1, max_length=500, pattern=r'\S')


class RepairDecision(BaseModel):
    model_config = ConfigDict(extra='forbid')
    decision_id: UUID
    request_id: UUID
    request_sha256: str = Field(pattern=r'^[0-9a-f]{64}$')
    decision: Literal['approve', 'reject']
    reason: str = Field(min_length=1, max_length=500, pattern=r'\S')


class RepairRevocation(BaseModel):
    model_config = ConfigDict(extra='forbid')
    revocation_id: UUID
    request_id: UUID
    approval_decision_id: UUID
    request_sha256: str = Field(pattern=r'^[0-9a-f]{64}$')
    reason: str = Field(min_length=1, max_length=500, pattern=r'\S')


def snapshot(connection, task_id: str) -> dict:
    task = connection.execute('SELECT id,incident_id,status,attempt,result_json FROM tasks WHERE id=?', (task_id,)).fetchone()
    if task is None:
        raise LookupError('Task not found')
    incident = connection.execute('SELECT * FROM incidents WHERE id=?', (task['incident_id'],)).fetchone()
    review = connection.execute('SELECT * FROM diagnosis_reviews WHERE task_id=? ORDER BY rowid DESC LIMIT 1', (task_id,)).fetchone()
    evidence = connection.execute('SELECT evidence_json FROM incident_evidence WHERE incident_id=?', (task['incident_id'],)).fetchone()
    detector = connection.execute('SELECT * FROM detector_states WHERE fingerprint=?', (incident['fingerprint'],)).fetchone()
    return {'task': dict(task), 'incident': dict(incident), 'review': dict(review) if review else None,
            'evidence': json.loads(evidence[0]) if evidence else None, 'detector': dict(detector) if detector else None,
            'knowledge_publication': current_publication(connection)}


class ApprovalService:
    def __init__(self, database_path: Path, *, clock=None):
        self.database_path = database_path
        self.clock = clock or (lambda: datetime.now(UTC))

    def _now(self):
        value = self.clock()
        if value.utcoffset() is None:
            raise ValueError('Clock must be timezone aware')
        return value.astimezone(UTC)

    def _context(self, task_id: str, review_id: str) -> tuple[dict, str]:
        with get_connection(self.database_path) as connection:
            connection.execute('BEGIN')
            state = snapshot(connection, task_id)
        publication = state['knowledge_publication']
        if publication is None:
            raise ApprovalConflict('Publish the knowledge snapshot before proposing or approving')
        prepared = ReviewService(self.database_path).prepare(task_id)
        review = state['review']
        if (state['task']['status'] != 'succeeded' or not review or review['id'] != review_id
                or state['incident']['resolved_at'] is not None
                or state['task']['attempt'] != prepared['attempt']
                or digest(json.loads(state['task']['result_json'])) != prepared['task_result_sha256']
                or review['task_result_sha256'] != prepared['task_result_sha256']):
            raise ApprovalConflict('Active incident and latest matching review required')
        retriever = RunbookRetriever.from_directory()
        if publication['corpus_sha256'] != retriever.corpus_sha256:
            raise ApprovalConflict('Runbook files differ from the published knowledge snapshot')
        artifact = prepared['artifact']
        checks = assess_report(artifact['raw_output'], artifact['catalogue'], retriever, json.loads(review['review_json']))
        if not checks.get('overall_passed'):
            raise ApprovalConflict('Latest diagnosis review must pass current evidence checks')
        return state, retriever.corpus_sha256

    @staticmethod
    def _request(row):
        data = dict(row)
        data['parameters'] = json.loads(data.pop('parameters_json'))
        return data

    def propose(self, proposal: RepairProposal, *, operator: str) -> dict:
        if not operator.strip() or len(operator) > 100:
            raise ApprovalConflict('A bounded local operator label is required')
        body = proposal.model_dump(mode='json')
        submission_hash = digest({'proposal':body, 'operator':operator})
        def existing(connection):
            old = connection.execute('SELECT * FROM repair_requests WHERE id=?', (str(proposal.request_id),)).fetchone()
            if old and old['submission_sha256'] != submission_hash:
                raise ApprovalConflict('request_id conflicts with another proposal')
            return old
        with get_connection(self.database_path) as connection:
            old = existing(connection)
        if old: return self._request(old)  # historical receipt, not renewed authorization
        state, corpus = self._context(str(proposal.task_id), str(proposal.review_id))
        if (state['task']['attempt'] != proposal.expected_attempt
                or proposal.parameters.service != state['incident']['service']):
            raise ApprovalConflict('Attempt or service differs from the reviewed incident')
        context_hash = digest(state)
        knowledge_version = state['knowledge_publication']['version']
        with get_connection(self.database_path) as connection:
            connection.execute('BEGIN IMMEDIATE')
            old = existing(connection)
            if old: return self._request(old)
            if digest(snapshot(connection, str(proposal.task_id))) != context_hash:
                raise ApprovalConflict('Investigation changed while preparing the request')
            now = self._now()
            created, expires = now.isoformat(), (now + timedelta(minutes=15)).isoformat()
            request_hash = digest({'proposal':body, 'operator':operator, 'context_sha256':context_hash,
                                   'corpus_sha256':corpus, 'knowledge_version':knowledge_version,
                                   'created_at':created, 'expires_at':expires})
            connection.execute('INSERT INTO repair_requests '
                '(id,task_id,incident_id,review_id,attempt,action,parameters_json,requested_by,reason,created_at,'
                'expires_at,context_sha256,corpus_sha256,request_sha256,submission_sha256,knowledge_version) '
                'VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                (str(proposal.request_id),str(proposal.task_id),state['incident']['id'],str(proposal.review_id),
                 proposal.expected_attempt,proposal.action,json.dumps(body['parameters']),operator,proposal.reason,
                 created,expires,context_hash,corpus,request_hash,submission_hash,knowledge_version))
            row = existing(connection)
        return self._request(row)

    def decide(self, decision: RepairDecision, *, operator: str) -> dict:
        if not operator.strip() or len(operator) > 100:
            raise ApprovalConflict('A bounded local operator label is required')
        body = decision.model_dump(mode='json')
        submission_hash = digest({'decision':body,'operator':operator})
        def existing(connection):
            old = connection.execute('SELECT * FROM repair_decisions WHERE id=?', (str(decision.decision_id),)).fetchone()
            if old and old['submission_sha256'] != submission_hash:
                raise ApprovalConflict('decision_id conflicts with another decision')
            return old
        with get_connection(self.database_path) as connection:
            old = existing(connection)
            request = connection.execute('SELECT * FROM repair_requests WHERE id=?', (str(decision.request_id),)).fetchone()
        if old: return dict(old)
        if request is None: raise LookupError('Repair request not found')
        if decision.request_sha256 != request['request_sha256']:
            raise ApprovalConflict('Decision does not bind the exact request')
        if decision.decision == 'approve':
            if request['knowledge_version'] is None:
                raise ApprovalConflict('Legacy request has no published knowledge version; create a new request')
            state, corpus = self._context(request['task_id'], request['review_id'])
            if (state['knowledge_publication']['version'] != request['knowledge_version']
                    or digest(state) != request['context_sha256'] or corpus != request['corpus_sha256']):
                raise ApprovalConflict('Repair request context is stale')
        with get_connection(self.database_path) as connection:
            connection.execute('BEGIN IMMEDIATE')
            old = existing(connection)
            if old: return dict(old)
            if connection.execute('SELECT id FROM repair_revocations WHERE request_id=?', (str(decision.request_id),)).fetchone():
                raise ApprovalConflict('Approval has been revoked; create a new request')
            if connection.execute('SELECT id FROM repair_decisions WHERE request_id=?', (str(decision.request_id),)).fetchone():
                raise ApprovalConflict('This request already has a terminal decision')
            now = self._now()
            # The publisher uses the same SQLite writer lock. No publication
            # can commit between this epoch comparison and the decision INSERT.
            publication = current_publication(connection)
            if decision.decision == 'approve' and (publication is None
                    or publication['version'] != request['knowledge_version']
                    or publication['corpus_sha256'] != request['corpus_sha256']):
                raise ApprovalConflict('Knowledge was published after validation; approval rejected')
            if decision.decision == 'approve' and (now >= datetime.fromisoformat(request['expires_at'])
                    or digest(snapshot(connection, request['task_id'])) != request['context_sha256']):
                raise ApprovalConflict('Request expired or changed before approval')
            connection.execute('INSERT INTO repair_decisions VALUES (?,?,?,?,?,?,?)',
                (str(decision.decision_id),str(decision.request_id),decision.decision,operator,decision.reason,
                 now.isoformat(),submission_hash))
            row = existing(connection)
        return dict(row)

    def revoke(self, revocation: RepairRevocation, *, operator: str) -> dict:
        """Withdraw an existing approval without changing its historical receipt.

        No model, filesystem knowledge check, or external call is needed to
        reduce authority. Eligibility and insertion share one writer transaction.
        """
        if not operator.strip() or len(operator) > 100:
            raise ApprovalConflict('A bounded local operator label is required')
        body = revocation.model_dump(mode='json')
        submission_hash = digest({'revocation':body,'operator':operator})
        with get_connection(self.database_path) as connection:
            connection.execute('BEGIN IMMEDIATE')
            old = connection.execute('SELECT * FROM repair_revocations WHERE id=?', (str(revocation.revocation_id),)).fetchone()
            if old:
                if old['submission_sha256'] != submission_hash:
                    raise ApprovalConflict('revocation_id conflicts with another submission')
                return dict(old)
            request = connection.execute('SELECT * FROM repair_requests WHERE id=?', (str(revocation.request_id),)).fetchone()
            if request is None:
                raise LookupError('Repair request not found')
            approved = connection.execute('SELECT * FROM repair_decisions WHERE id=?',
                                          (str(revocation.approval_decision_id),)).fetchone()
            if (approved is None or approved['request_id'] != request['id'] or approved['decision'] != 'approve'
                    or revocation.request_sha256 != request['request_sha256']):
                raise ApprovalConflict('Revocation must bind the exact approved request and decision')
            if connection.execute('SELECT id FROM repair_revocations WHERE request_id=?', (request['id'],)).fetchone():
                raise ApprovalConflict('Approval already revoked; replay its original receipt')
            connection.execute('INSERT INTO repair_revocations '
                '(id,request_id,approval_decision_id,request_sha256,revoked_by,reason,created_at,submission_sha256) '
                'VALUES (?,?,?,?,?,?,?,?)',
                (str(revocation.revocation_id),request['id'],approved['id'],revocation.request_sha256,
                 operator,revocation.reason,self._now().isoformat(),submission_hash))
            row = connection.execute('SELECT * FROM repair_revocations WHERE id=?', (str(revocation.revocation_id),)).fetchone()
        return dict(row)

    def list(self, task_id: str) -> dict:
        try:
            corpus = RunbookRetriever.from_directory().corpus_sha256
        except (OSError, ValueError):
            # Broken current files must not hide withdrawal history or make an
            # existing approval look valid. Do not expose parser error details.
            corpus = None
        with get_connection(self.database_path) as connection:
            connection.execute('BEGIN')
            state = snapshot(connection, task_id)
            rows = connection.execute('SELECT * FROM repair_requests WHERE task_id=? ORDER BY rowid', (task_id,)).fetchall()
            decisions = {r['request_id']:dict(r) for r in connection.execute(
                'SELECT d.* FROM repair_decisions d JOIN repair_requests r ON r.id=d.request_id WHERE r.task_id=?', (task_id,))}
            revocations = {r['request_id']:dict(r) for r in connection.execute(
                'SELECT v.* FROM repair_revocations v JOIN repair_requests r ON r.id=v.request_id WHERE r.task_id=?', (task_id,))}
        current_hash, now = digest(state), self._now()
        publication = state['knowledge_publication']
        items = []
        for row in rows:
            item = self._request(row)
            recorded = decisions.get(row['id'])
            revoked = revocations.get(row['id'])
            status = 'approved' if recorded and recorded['decision']=='approve' else ('rejected' if recorded else 'pending')
            version_valid = bool(publication and row['knowledge_version'] is not None
                                 and row['knowledge_version'] == publication['version']
                                 and row['corpus_sha256'] == publication['corpus_sha256'])
            if revoked:
                status = 'revoked'
            elif status != 'rejected':
                if not version_valid: status = 'stale'
                elif now >= datetime.fromisoformat(row['expires_at']): status = 'expired'
                elif row['context_sha256'] != current_hash or row['corpus_sha256'] != corpus: status = 'stale'
            item.update(decision_record=recorded, revocation_record=revoked,
                        effective_status=status, knowledge_version_valid=version_valid,
                        execution_available=False)
            items.append(item)
        return {'task_id':task_id,'items':items,'knowledge_publication':publication,
                'knowledge_files_available':corpus is not None,
                'execution_availability_scope':'http_endpoint',
                'simulation_only':True,'execution_available':False,
                'notice':'No HTTP execution route. The local simulation CLI rechecks authorization transactionally; approval is not recovery. OS account is the trust boundary.'}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database', type=Path, required=True)
    commands = parser.add_subparsers(dest='command', required=True)
    for name in ('propose','decide','revoke'):
        command = commands.add_parser(name)
        command.add_argument('--file', type=Path, required=True)
        command.add_argument('--operator', required=True)
    commands.add_parser('list').add_argument('--task-id', required=True)
    args = parser.parse_args()
    if not args.database.is_file(): parser.exit(2,'Database must exist and be upgraded separately after backup.\n')
    service = ApprovalService(args.database)
    try:
        if args.command == 'list': result = service.list(args.task_id)
        else:
            if args.file.stat().st_size > 16384: raise ValueError('Oversized submission')
            raw = args.file.read_text(encoding='utf-8-sig')
            if args.command == 'propose': result = service.propose(RepairProposal.model_validate_json(raw),operator=args.operator)
            elif args.command == 'decide': result = service.decide(RepairDecision.model_validate_json(raw),operator=args.operator)
            else: result = service.revoke(RepairRevocation.model_validate_json(raw),operator=args.operator)
    except (OSError, LookupError, ValueError, sqlite3.DatabaseError):
        parser.exit(2,'Request rejected: check schema, latest review, context, expiry and database upgrade. No action executed.\n')
    print(json.dumps(result,ensure_ascii=False,indent=2))


if __name__ == '__main__': main()
