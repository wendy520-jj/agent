"""Verify persisted post-effect recovery observations; never generate healthy metrics."""

import argparse
import json
import sqlite3
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from math import isfinite
from pathlib import Path
from uuid import NAMESPACE_URL, UUID, uuid5

from app.monitor.detector import DetectionRule, DetectionState, evaluate_sample
from app.monitor.incidents import IncidentService, incident_fingerprint, rule_signature
from app.monitor.simulator import MetricSample
from app.persistence.database import get_connection

MAX_SAMPLES = 500


class RecoveryService:
    def __init__(self, database_path: Path, *, clock=None):
        self.database_path = database_path
        self.clock = clock or (lambda: datetime.now(UTC))

    @staticmethod
    def _record(row):
        data = dict(row)
        data['evidence'] = json.loads(data.pop('evidence_json'))
        return data

    def verify(self, effect_id: str, *, operator: str) -> dict:
        if not operator.strip() or len(operator) > 100: raise ValueError('A bounded operator label is required')
        with get_connection(self.database_path) as connection:
            connection.execute('BEGIN IMMEDIATE')
            now = self.clock()
            if now.utcoffset() is None: raise ValueError('Clock must be timezone aware')
            now = now.astimezone(UTC)
            effect = connection.execute('SELECT * FROM simulated_repair_effects WHERE id=?', (effect_id,)).fetchone()
            if effect is None: raise LookupError('Simulation effect not found')
            old = connection.execute('SELECT * FROM recovery_records WHERE effect_id=?', (effect_id,)).fetchone()
            if old:
                return {'status':'verified','replayed':True,'record':self._record(old),'current_health_claimed':False}
            boundary = datetime.fromisoformat(effect['created_at']).astimezone(UTC)
            base = {'effect_id':effect_id,'effect_created_at':boundary.isoformat(),
                    'sample_id_watermark':effect['sample_id_watermark'],'current_health_claimed':False}
            if effect['sample_id_watermark'] is None:
                return {**base,'status':'unverifiable_legacy_effect','record':None}
            incident = connection.execute('SELECT * FROM incidents WHERE id=?', (effect['incident_id'],)).fetchone()
            row = connection.execute('SELECT * FROM detector_states WHERE fingerprint=?', (incident['fingerprint'],)).fetchone()
            if row is None: raise ValueError('Original detector rule is missing')
            params = json.loads(row['rule_json'])
            gap = params.pop('max_gap_seconds')
            rule = DetectionRule(rule_id=row['rule_id'],metric=row['metric'],max_gap=timedelta(seconds=gap) if gap is not None else None,**params)
            if (incident['service'] != effect['service'] or incident['fingerprint'] != incident_fingerprint(effect['service'],rule.metric,rule.rule_id)):
                raise ValueError('Effect and original detector group differ')
            raw = connection.execute('SELECT id,service,metric,value,observed_at FROM metric_samples '
                'WHERE service=? AND metric=? AND id>? ORDER BY id LIMIT ?',
                (effect['service'],rule.metric,effect['sample_id_watermark'],MAX_SAMPLES+1)).fetchall()
            if len(raw) > MAX_SAMPLES:
                return {**base,'status':'window_limit_exceeded','record':None}
            ignored = {'at_or_before_effect':0,'future':0,'duplicate_or_out_of_order':0,'conflicting_timestamp_rows':0}
            candidates = []
            for sample in raw:
                observed = datetime.fromisoformat(sample['observed_at'])
                if observed.utcoffset() is None: raise ValueError('Sample time must be timezone aware')
                observed = observed.astimezone(UTC)
                if observed <= boundary: ignored['at_or_before_effect'] += 1; continue
                if observed > now: ignored['future'] += 1; continue
                candidates.append((observed,sample['id'],sample))
            by_time = {}
            for observed,sample_id,sample in candidates:
                value = float(sample['value'])
                if not isfinite(value) or value < 0: raise ValueError('Invalid metric value')
                by_time.setdefault(observed,[]).append({'sample_id':sample_id,'value':value})
            conflicting = {at:items for at,items in by_time.items() if len({s['value'] for s in items}) > 1}
            conflicts = [{'observed_at':at.isoformat(),'samples':items} for at,items in sorted(conflicting.items())]
            state = DetectionState(effect['service'],rule.metric,rule.rule_id,abnormal=True,last_observed_at=boundary)
            streak, ready = [], False
            for observed,sample_id,sample in sorted(candidates,key=lambda r:(r[0],r[1])):
                if observed in conflicting:
                    # An unknown/contradictory point interrupts continuity;
                    # never select its healthy value or invent a replacement.
                    state = replace(state,abnormal=True,abnormal_count=0,recovery_count=0,last_observed_at=observed)
                    streak, ready = [], False
                    ignored['conflicting_timestamp_rows'] += 1
                    continue
                metric = MetricSample(sample['service'],sample['metric'],float(sample['value']),observed)
                check = evaluate_sample(state,metric,rule)
                if not check.accepted:
                    ignored['duplicate_or_out_of_order'] += 1
                    continue
                gap_broken = rule.max_gap is not None and observed-state.last_observed_at > rule.max_gap
                if check.reason == 'below_recovery_threshold':
                    if gap_broken or state.recovery_count == 0: streak = []
                    streak.append({'sample_id':sample_id,'service':metric.service,'metric':metric.metric,
                                   'value':metric.value,'observed_at':observed.isoformat()})
                    streak = streak[-rule.consecutive_recovery_count:]
                else:
                    streak = []
                ready = check.transition == 'confirmed_recovery'
                state = check.state
                if ready:
                    # Keep checking the remaining known observations. A later
                    # abnormal/middle value must invalidate a healthy prefix.
                    state = replace(state,abnormal=True,recovery_count=rule.consecutive_recovery_count-1)
            if not ready or ignored['future']:
                return {**base,'status':'pending','record':None,'recovery_count':len(streak),'ignored':ignored,'conflicts':conflicts}
            proof = [MetricSample(s['service'],s['metric'],s['value'],datetime.fromisoformat(s['observed_at'])) for s in streak]
            mode = IncidentService(self.database_path).resolve_verified_recovery(connection,effect_id,proof,rule)
            record_id = str(uuid5(NAMESPACE_URL,'aiops://recovery/'+effect_id))
            connection.execute('INSERT INTO recovery_records '
                '(id,effect_id,incident_id,service,metric,rule_id,rule_json,effect_created_at,sample_id_watermark,'
                'last_observed_at,verified_at,verified_by,resolution_mode,evidence_json) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                (record_id,effect_id,incident['id'],effect['service'],rule.metric,rule.rule_id,rule_signature(rule),
                 boundary.isoformat(),effect['sample_id_watermark'],streak[-1]['observed_at'],now.isoformat(),operator,
                 mode,json.dumps(streak,ensure_ascii=False)))
            result = connection.execute('SELECT * FROM recovery_records WHERE id=?', (record_id,)).fetchone()
            return {**base,'status':'verified','replayed':False,'record':self._record(result),'ignored':ignored,'conflicts':conflicts}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database',type=Path,required=True)
    commands = parser.add_subparsers(dest='command',required=True)
    verify = commands.add_parser('verify')
    verify.add_argument('--effect-id',type=UUID,required=True)
    verify.add_argument('--operator',required=True)
    args = parser.parse_args()
    if not args.database.is_file(): parser.exit(2,'Database must exist and be upgraded separately after backup.\n')
    try:
        result = RecoveryService(args.database).verify(str(args.effect_id),operator=args.operator)
    except (OSError,LookupError,ValueError,sqlite3.DatabaseError):
        parser.exit(2,'Recovery verification rejected or storage failed; inspect durable evidence before retry.\n')
    print(json.dumps(result,ensure_ascii=False,indent=2))


if __name__ == '__main__': main()
