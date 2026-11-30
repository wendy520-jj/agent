"""CLI-only SQLite simulation; no real restart, new metrics, or recovery claim."""

import argparse
import hashlib
import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from uuid import NAMESPACE_URL, UUID, uuid5

from pydantic import BaseModel, ConfigDict, Field

from app.approvals import ApprovalConflict, ServiceTarget, snapshot
from app.investigation.report import assess_report, digest, evidence_catalogue
from app.persistence.database import get_connection
from app.rag.retrieval import RunbookChunk, RunbookRetriever


class SimulationCommand(BaseModel):
    model_config = ConfigDict(extra='forbid')
    execution_id: UUID
    request_id: UUID
    approval_decision_id: UUID
    request_sha256: str = Field(pattern=r'^[0-9a-f]{64}$')


class SimulationExecutor:
    def __init__(self, database_path: Path, *, clock=None):
        self.database_path = database_path
        self.clock = clock or (lambda: datetime.now(UTC))

    @staticmethod
    def _response(connection, receipt, *, replayed: bool) -> dict:
        effect = dict(connection.execute('SELECT * FROM simulated_repair_effects WHERE id=?', (receipt['effect_id'],)).fetchone())
        effect['result'] = json.loads(effect.pop('result_json'))
        return {'receipt':dict(receipt),'effect':effect,'replayed':replayed,
                'simulation_only':True,'recovery_verified':False}

    def execute(self, command: SimulationCommand, *, operator: str) -> dict:
        if not operator.strip() or len(operator) > 100:
            raise ApprovalConflict('A bounded local operator label is required')
        # A conservative veto consistent with the approval view. This is NOT
        # authorization: the published epoch and every DB guard are rechecked
        # below under the writer lock. Keep filesystem I/O outside that lock.
        try:
            file_corpus = RunbookRetriever.from_directory().corpus_sha256
        except (OSError, ValueError) as error:
            raise ApprovalConflict('Current knowledge files cannot be validated') from error
        submission_hash = digest({'command':command.model_dump(mode='json'),'operator':operator})
        with get_connection(self.database_path) as connection:
            connection.execute('BEGIN IMMEDIATE')
            request = connection.execute('SELECT * FROM repair_requests WHERE id=?', (str(command.request_id),)).fetchone()
            if request is None: raise LookupError('Repair request not found')
            approval = connection.execute('SELECT * FROM repair_decisions WHERE id=?',
                                          (str(command.approval_decision_id),)).fetchone()
            if (request['request_sha256'] != command.request_sha256 or approval is None
                    or approval['request_id'] != request['id'] or approval['decision'] != 'approve'):
                raise ApprovalConflict('Execution must bind the exact approved request')
            if connection.execute('SELECT id FROM repair_revocations WHERE request_id=?', (request['id'],)).fetchone():
                raise ApprovalConflict('Approval has been revoked')
            state = snapshot(connection, request['task_id'])
            publication = state['knowledge_publication']
            if (request['knowledge_version'] is None or publication is None
                    or publication['version'] != request['knowledge_version']
                    or publication['corpus_sha256'] != request['corpus_sha256']
                    or publication['corpus_sha256'] != file_corpus):
                raise ApprovalConflict('Published knowledge version is stale or unbound')
            if (state['task']['status'] != 'succeeded' or state['task']['attempt'] != request['attempt']
                    or state['task']['incident_id'] != request['incident_id']
                    or state['incident']['status'] != 'open' or state['incident']['resolved_at'] is not None
                    or not state['review'] or state['review']['id'] != request['review_id']
                    or digest(state) != request['context_sha256']):
                raise ApprovalConflict('Task or incident context has changed')
            if request['action'] != 'simulate_restart_service':
                raise ApprovalConflict('Only the configured simulation action is permitted')
            target = ServiceTarget.model_validate_json(request['parameters_json'])
            if target.service != state['incident']['service']:
                raise ApprovalConflict('Simulation target differs from the incident service')
            # Authoritative published bytes come from this same DB snapshot.
            # There are no filesystem, network, model, or nested DB reads here.
            release = connection.execute('SELECT chunks_json FROM knowledge_releases WHERE version=?',
                                         (publication['version'],)).fetchone()
            try:
                chunks = tuple(RunbookChunk(**row) for row in json.loads(release['chunks_json']))
                retriever = RunbookRetriever(chunks)
                if (retriever.corpus_sha256 != publication['corpus_sha256'] or any(
                        hashlib.sha256(c.text.encode('utf-8')).hexdigest() != c.content_sha256 for c in chunks)):
                    raise ValueError('Invalid published snapshot')
                result = json.loads(state['task']['result_json'])
                artifact = result['diagnosis_report']
                catalogue = evidence_catalogue(result['graph_state'])
                checks = assess_report(artifact['raw_output'],catalogue,retriever,json.loads(state['review']['review_json']))
                if (result.get('partial') is not False or result.get('task_id') != request['task_id']
                        or result.get('attempt') != request['attempt'] or catalogue != artifact['catalogue']
                        or catalogue['event_id'] != request['incident_id'] or artifact.get('error_code')
                        or artifact.get('finish_reason') != 'stop' or not checks.get('overall_passed')):
                    raise ValueError('Invalid reviewed report')
            except (KeyError, TypeError, ValueError) as error:
                raise ApprovalConflict('Published evidence and diagnosis review failed validation') from error
            now = self.clock()
            if now.utcoffset() is None: raise ValueError('Clock must be timezone aware')
            now = now.astimezone(UTC)
            if now >= datetime.fromisoformat(request['expires_at']):
                raise ApprovalConflict('Approval expired')
            # Even a retry must pass all guards above. An existing receipt is
            # never used as a substitute for current authorization.
            old = connection.execute('SELECT * FROM simulation_executions WHERE id=?', (str(command.execution_id),)).fetchone()
            if old:
                if old['submission_sha256'] != submission_hash:
                    raise ApprovalConflict('execution_id conflicts with another command')
                return self._response(connection,old,replayed=True)
            effect = connection.execute('SELECT * FROM simulated_repair_effects WHERE incident_id=? AND action=?',
                                        (request['incident_id'],request['action'])).fetchone()
            created = effect is None
            if created:
                watermark = connection.execute('SELECT COALESCE(MAX(id),0) FROM metric_samples').fetchone()[0]
                effect_id = str(uuid5(NAMESPACE_URL,f"aiops://simulated-effect/{request['incident_id']}/{request['action']}"))
                outcome = {'service':target.service,'simulated_restart_generation':1,'simulation_only':True,
                           'recovery_status':'not_verified','external_restart_performed':False}
                connection.execute('INSERT INTO simulated_repair_effects '
                    '(id,incident_id,action,service,first_request_id,first_approval_id,knowledge_version,context_sha256,created_at,result_json,sample_id_watermark) '
                    'VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                    (effect_id,request['incident_id'],request['action'],target.service,request['id'],approval['id'],
                     publication['version'],request['context_sha256'],now.isoformat(),json.dumps(outcome,ensure_ascii=False),watermark))
            else:
                effect_id = effect['id']
            connection.execute('INSERT INTO simulation_executions '
                '(id,request_id,approval_decision_id,effect_id,effect_created,executed_by,created_at,submission_sha256) '
                'VALUES (?,?,?,?,?,?,?,?)',
                (str(command.execution_id),request['id'],approval['id'],effect_id,int(created),operator,now.isoformat(),submission_hash))
            receipt = connection.execute('SELECT * FROM simulation_executions WHERE id=?', (str(command.execution_id),)).fetchone()
            return self._response(connection,receipt,replayed=False)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database',type=Path,required=True)
    commands = parser.add_subparsers(dest='command',required=True)
    execute = commands.add_parser('execute')
    execute.add_argument('--file',type=Path,required=True)
    execute.add_argument('--operator',required=True)
    args = parser.parse_args()
    if not args.database.is_file(): parser.exit(2,'Database must exist and be upgraded separately after backup.\n')
    try:
        if args.file.stat().st_size > 16384: raise ValueError('Oversized command')
        command = SimulationCommand.model_validate_json(args.file.read_text(encoding='utf-8-sig'))
        result = SimulationExecutor(args.database).execute(command,operator=args.operator)
    except (OSError,LookupError,ValueError,sqlite3.DatabaseError):
        parser.exit(2,'Simulation rejected or storage failed; check durable receipts and current approval before retry. No external restart attempted.\n')
    print(json.dumps(result,ensure_ascii=False,indent=2))


if __name__ == '__main__': main()
