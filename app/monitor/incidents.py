"""Persist detector progress and incident lifecycle in one short transaction."""

import hashlib
import json
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal
from uuid import uuid4

from app.core.config import DATABASE_PATH
from app.monitor.detector import DetectionResult, DetectionRule, DetectionState, evaluate_sample
from app.monitor.simulator import MetricSample
from app.persistence.database import get_connection
from app.tasks.service import enqueue_investigation


def incident_fingerprint(service: str, metric: str, rule_id: str) -> str:
    """Canonical structured encoding avoids ambiguous delimiter-based keys."""
    payload = json.dumps([service, metric, rule_id], ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def rule_signature(rule: DetectionRule) -> str:
    return json.dumps({
        "threshold": rule.threshold,
        "recovery_threshold": rule.recovery_threshold,
        "consecutive_abnormal_count": rule.consecutive_abnormal_count,
        "consecutive_recovery_count": rule.consecutive_recovery_count,
        "max_gap_seconds": rule.max_gap.total_seconds() if rule.max_gap else None,
    }, sort_keys=True)


@dataclass(frozen=True, slots=True)
class IncidentUpdate:
    detection: DetectionResult
    action: Literal["none", "created", "updated", "resolved"]
    incident: dict[str, object] | None


class IncidentService:
    def __init__(self, database_path: Path = DATABASE_PATH) -> None:
        self.database_path = database_path

    def resolve_verified_recovery(self, connection, effect_id: str, samples: list[MetricSample], rule: DetectionRule) -> str:
        """Close only the effect's incident, inside the verifier's transaction.

        This separate path does not alter process_sample's natural recovery.
        The caller supplies a persisted, consecutive post-effect evidence streak.
        """
        effect = connection.execute('SELECT * FROM simulated_repair_effects WHERE id=?', (effect_id,)).fetchone()
        if effect is None: raise LookupError('Simulation effect not found')
        incident = connection.execute('SELECT * FROM incidents WHERE id=?', (effect['incident_id'],)).fetchone()
        row = connection.execute('SELECT * FROM detector_states WHERE fingerprint=?', (incident['fingerprint'],)).fetchone()
        if (row is None or row['rule_json'] != rule_signature(rule) or row['rule_id'] != rule.rule_id
                or incident['fingerprint'] != incident_fingerprint(effect['service'],rule.metric,rule.rule_id)
                or incident['service'] != effect['service']):
            raise ValueError('Recovery rule or effect group differs from the incident')
        after = datetime.fromisoformat(effect['created_at'])
        if len(samples) != rule.consecutive_recovery_count:
            raise ValueError('A complete recovery evidence streak is required')
        state = DetectionState(effect['service'],rule.metric,rule.rule_id,abnormal=True,last_observed_at=after)
        for sample in samples:
            check = evaluate_sample(state,sample,rule)
            if not check.accepted: raise ValueError('Recovery evidence must contain distinct newer observations')
            state = check.state
        if check.transition != 'confirmed_recovery':
            raise ValueError('Recovery evidence does not satisfy the original detector rule')
        final = samples[-1]
        if datetime.fromisoformat(row['last_observed_at']) > final.observed_at:
            raise ValueError('Newer detection exists; do not overwrite it with older recovery evidence')
        active = connection.execute('SELECT id FROM incidents WHERE fingerprint=? AND resolved_at IS NULL',
                                    (incident['fingerprint'],)).fetchone()
        if active and active['id'] != incident['id']:
            raise ValueError('A new incident lifecycle supersedes this simulation effect')
        if incident['resolved_at'] is not None:
            return 'already_resolved'  # Preserve the natural closure and detector state.
        if active is None or not bool(row['abnormal']):
            raise ValueError('Incident and detector state are inconsistent')
        observed_at = final.observed_at.astimezone(UTC).isoformat()
        connection.execute("UPDATE incidents SET status='resolved',resolved_at=? WHERE id=?", (observed_at,incident['id']))
        connection.execute('UPDATE detector_states SET abnormal=0,abnormal_count=0,recovery_count=0,'
            'last_observed_at=?,pending_since=NULL WHERE fingerprint=?', (observed_at,incident['fingerprint']))
        evidence = {'service':final.service,'metric':final.metric,'rule_id':rule.rule_id,'observed_value':final.value,
            'observed_at':observed_at,'threshold':rule.threshold,'recovery_threshold':rule.recovery_threshold,
            'reason':check.reason,'transition':check.transition}
        connection.execute('INSERT INTO incident_evidence VALUES (?,?) ON CONFLICT(incident_id) '
            'DO UPDATE SET evidence_json=excluded.evidence_json', (incident['id'],json.dumps(evidence,ensure_ascii=False)))
        return 'closed_by_verifier'

    def process_sample(
        self, sample: MetricSample, rule: DetectionRule = DetectionRule()
    ) -> IncidentUpdate:
        """Process observations in time order per service/metric/rule.

        Duplicate or older timestamps are ignored, including after restart.
        Call initialize_database before using this service. This method does not
        insert into metric_samples: collection and detection are separate steps.
        """
        if not sample.service.strip():
            raise ValueError("Service must be nonempty")
        if sample.observed_at.utcoffset() is None:
            raise ValueError("Observation time must be timezone-aware")
        sample = replace(sample, observed_at=sample.observed_at.astimezone(UTC))
        fingerprint = incident_fingerprint(sample.service, sample.metric, rule.rule_id)
        signature = rule_signature(rule)
        with get_connection(self.database_path) as connection:
            # Serialize read/decide/write, not just the final INSERT.
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT * FROM detector_states WHERE fingerprint = ?", (fingerprint,)
            ).fetchone()
            state = DetectionState(sample.service, sample.metric, rule.rule_id)
            pending_since = None
            if row is not None:
                if row["rule_json"] != signature:
                    raise ValueError("Changed rule parameters require a new rule_id")
                state = DetectionState(
                    service=row["service"], metric=row["metric"], rule_id=row["rule_id"],
                    abnormal=bool(row["abnormal"]), abnormal_count=row["abnormal_count"],
                    recovery_count=row["recovery_count"],
                    last_observed_at=datetime.fromisoformat(row["last_observed_at"]),
                )
                pending_since = row["pending_since"]

            active = connection.execute(
                "SELECT * FROM incidents WHERE fingerprint = ? AND resolved_at IS NULL",
                (fingerprint,),
            ).fetchone()
            if state.abnormal != (active is not None):
                raise RuntimeError("Incident and detector state are inconsistent; inspect database")
            detection = evaluate_sample(state, sample, rule)
            if not detection.accepted:
                return IncidentUpdate(detection, "none", dict(active) if active else None)

            observed_at = sample.observed_at.isoformat()
            # The first point of the current unconfirmed high streak is evidence
            # for first_seen_at. A long gap or middle value breaks that streak.
            if not state.abnormal and sample.value > rule.threshold:
                gap_broken = (
                    rule.max_gap is not None and state.last_observed_at is not None
                    and sample.observed_at - state.last_observed_at > rule.max_gap
                )
                if state.abnormal_count == 0 or gap_broken:
                    pending_since = observed_at
            else:
                pending_since = None

            action = "none"
            incident_id = active["id"] if active else None
            if detection.transition == "confirmed_abnormal":
                incident_id = str(uuid4())
                connection.execute(
                    "INSERT INTO incidents "
                    "(id, fingerprint, service, status, severity, first_seen_at, detected_at, "
                    "last_seen_at, occurrence_count, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (incident_id, fingerprint, sample.service, "open", "warning", pending_since,
                     observed_at, observed_at, rule.consecutive_abnormal_count,
                     datetime.now(UTC).isoformat()),
                )
                enqueue_investigation(connection, incident_id, datetime.now(UTC).isoformat())
                pending_since = None
                action = "created"
            elif detection.transition == "confirmed_recovery":
                connection.execute(
                    "UPDATE incidents SET status = 'resolved', resolved_at = ? WHERE id = ?",
                    (observed_at, incident_id),
                )
                action = "resolved"
            elif active is not None and sample.value > rule.threshold:
                connection.execute(
                    "UPDATE incidents SET last_seen_at = ?, occurrence_count = occurrence_count + 1 "
                    "WHERE id = ?", (observed_at, incident_id),
                )
                action = "updated"

            if incident_id is not None:
                evidence = json.dumps({
                    "service": sample.service, "metric": sample.metric, "rule_id": rule.rule_id,
                    "observed_value": sample.value, "observed_at": observed_at,
                    "threshold": rule.threshold, "recovery_threshold": rule.recovery_threshold,
                    "reason": detection.reason, "transition": detection.transition,
                }, ensure_ascii=False)
                connection.execute(
                    "INSERT INTO incident_evidence VALUES (?, ?) ON CONFLICT(incident_id) "
                    "DO UPDATE SET evidence_json = excluded.evidence_json", (incident_id, evidence),
                )

            new = detection.state
            connection.execute(
                "INSERT INTO detector_states VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(fingerprint) DO UPDATE SET abnormal = excluded.abnormal, "
                "abnormal_count = excluded.abnormal_count, recovery_count = excluded.recovery_count, "
                "last_observed_at = excluded.last_observed_at, pending_since = excluded.pending_since",
                (fingerprint, new.service, new.metric, new.rule_id, signature, int(new.abnormal),
                 new.abnormal_count, new.recovery_count, observed_at, pending_since),
            )
            incident = connection.execute(
                "SELECT * FROM incidents WHERE id = ?", (incident_id,)
            ).fetchone()
            return IncidentUpdate(detection, action, dict(incident) if incident else None)

    def list_incidents(self, service: str, limit: int = 50) -> list[dict[str, object]]:
        if type(limit) is not int or not 1 <= limit <= 500:
            raise ValueError("Limit must be between 1 and 500")
        with get_connection(self.database_path) as connection:
            rows = connection.execute(
                "SELECT i.*, e.evidence_json FROM incidents i "
                "LEFT JOIN incident_evidence e ON e.incident_id = i.id "
                "WHERE i.service = ? ORDER BY i.created_at DESC, i.id DESC LIMIT ?",
                (service, limit),
            ).fetchall()
        return [dict(row) for row in rows]
