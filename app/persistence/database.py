import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from app.core.config import DATABASE_PATH, ensure_data_dir


SCHEMA = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS metric_samples (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    service TEXT NOT NULL,
    metric TEXT NOT NULL,
    value REAL NOT NULL,
    observed_at TEXT NOT NULL,
    scenario_id TEXT
);

CREATE INDEX IF NOT EXISTS idx_metric_samples_service_time
    ON metric_samples(service, observed_at);

CREATE TABLE IF NOT EXISTS incidents (
    id TEXT PRIMARY KEY,
    fingerprint TEXT NOT NULL,
    service TEXT NOT NULL,
    status TEXT NOT NULL,
    severity TEXT NOT NULL,
    first_seen_at TEXT NOT NULL,
    detected_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    resolved_at TEXT,
    occurrence_count INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_incidents_status_created
    ON incidents(status, created_at);

CREATE TABLE IF NOT EXISTS tasks (
    id TEXT PRIMARY KEY,
    incident_id TEXT NOT NULL REFERENCES incidents(id),
    status TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    attempt INTEGER NOT NULL DEFAULT 0,
    result_json TEXT,
    error_code TEXT
);

CREATE INDEX IF NOT EXISTS idx_tasks_status_created
    ON tasks(status, created_at);

-- resolved_at is the canonical active/historical boundary, regardless of status.
CREATE UNIQUE INDEX IF NOT EXISTS uq_incidents_active_fingerprint
    ON incidents(fingerprint) WHERE resolved_at IS NULL;

CREATE TABLE IF NOT EXISTS detector_states (
    fingerprint TEXT PRIMARY KEY,
    service TEXT NOT NULL,
    metric TEXT NOT NULL,
    rule_id TEXT NOT NULL,
    rule_json TEXT NOT NULL,
    abnormal INTEGER NOT NULL CHECK (abnormal IN (0, 1)),
    abnormal_count INTEGER NOT NULL CHECK (abnormal_count >= 0),
    recovery_count INTEGER NOT NULL CHECK (recovery_count >= 0),
    last_observed_at TEXT NOT NULL,
    pending_since TEXT,
    UNIQUE(service, metric, rule_id)
);

CREATE TABLE IF NOT EXISTS incident_evidence (
    incident_id TEXT PRIMARY KEY REFERENCES incidents(id),
    evidence_json TEXT NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_tasks_incident ON tasks(incident_id);

CREATE TABLE IF NOT EXISTS task_steps (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT NOT NULL REFERENCES tasks(id),
    attempt INTEGER NOT NULL,
    name TEXT NOT NULL,
    status TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    result_json TEXT,
    error_code TEXT,
    UNIQUE(task_id, attempt, name)
);

-- Local operator review is independent of task execution and repair approval.
CREATE TABLE IF NOT EXISTS diagnosis_reviews (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES tasks(id),
    attempt INTEGER NOT NULL CHECK (attempt >= 1),
    report_binding_sha256 TEXT NOT NULL,
    task_result_sha256 TEXT NOT NULL,
    submission_sha256 TEXT NOT NULL,
    reviewer TEXT NOT NULL,
    created_at TEXT NOT NULL,
    review_json TEXT NOT NULL,
    assessment_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_diagnosis_reviews_task
    ON diagnosis_reviews(task_id, created_at, id);
CREATE TRIGGER IF NOT EXISTS diagnosis_reviews_no_update
    BEFORE UPDATE ON diagnosis_reviews BEGIN
    SELECT RAISE(ABORT, 'diagnosis reviews are append-only'); END;
CREATE TRIGGER IF NOT EXISTS diagnosis_reviews_no_delete
    BEFORE DELETE ON diagnosis_reviews BEGIN
    SELECT RAISE(ABORT, 'diagnosis reviews are append-only'); END;

CREATE TABLE IF NOT EXISTS notification_records (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES tasks(id),
    incident_id TEXT NOT NULL REFERENCES incidents(id),
    attempt INTEGER NOT NULL CHECK (attempt >= 1),
    kind TEXT NOT NULL CHECK (kind = 'diagnosis_draft'),
    channel TEXT NOT NULL CHECK (channel = 'local_record'),
    status TEXT NOT NULL CHECK (status = 'recorded'),
    created_at TEXT NOT NULL,
    payload_sha256 TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    UNIQUE(task_id, attempt, kind)
);
CREATE INDEX IF NOT EXISTS idx_notification_records_task ON notification_records(task_id);
CREATE TRIGGER IF NOT EXISTS notification_records_no_update
    BEFORE UPDATE ON notification_records BEGIN
    SELECT RAISE(ABORT, 'notification records are append-only'); END;
CREATE TRIGGER IF NOT EXISTS notification_records_no_delete
    BEFORE DELETE ON notification_records BEGIN
    SELECT RAISE(ABORT, 'notification records are append-only'); END;

CREATE TABLE IF NOT EXISTS knowledge_releases (
    version INTEGER PRIMARY KEY AUTOINCREMENT,
    corpus_sha256 TEXT NOT NULL,
    chunks_json TEXT NOT NULL,
    published_by TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS knowledge_releases_no_update BEFORE UPDATE ON knowledge_releases BEGIN
    SELECT RAISE(ABORT, 'knowledge releases are immutable'); END;
CREATE TRIGGER IF NOT EXISTS knowledge_releases_no_delete BEFORE DELETE ON knowledge_releases BEGIN
    SELECT RAISE(ABORT, 'knowledge releases are immutable'); END;

CREATE TABLE IF NOT EXISTS repair_requests (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES tasks(id),
    incident_id TEXT NOT NULL REFERENCES incidents(id),
    review_id TEXT NOT NULL REFERENCES diagnosis_reviews(id),
    attempt INTEGER NOT NULL CHECK (attempt >= 1),
    action TEXT NOT NULL CHECK (action = 'simulate_restart_service'),
    parameters_json TEXT NOT NULL,
    requested_by TEXT NOT NULL,
    reason TEXT NOT NULL,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    context_sha256 TEXT NOT NULL,
    corpus_sha256 TEXT NOT NULL,
    request_sha256 TEXT NOT NULL,
    submission_sha256 TEXT NOT NULL,
    knowledge_version INTEGER REFERENCES knowledge_releases(version)
);
CREATE INDEX IF NOT EXISTS idx_repair_requests_task ON repair_requests(task_id);
CREATE TABLE IF NOT EXISTS repair_decisions (
    id TEXT PRIMARY KEY,
    request_id TEXT NOT NULL UNIQUE REFERENCES repair_requests(id),
    decision TEXT NOT NULL CHECK (decision IN ('approve', 'reject')),
    decided_by TEXT NOT NULL,
    reason TEXT NOT NULL,
    created_at TEXT NOT NULL,
    submission_sha256 TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS repair_requests_no_update BEFORE UPDATE ON repair_requests BEGIN
    SELECT RAISE(ABORT, 'repair requests are immutable'); END;
CREATE TRIGGER IF NOT EXISTS repair_requests_no_delete BEFORE DELETE ON repair_requests BEGIN
    SELECT RAISE(ABORT, 'repair requests are immutable'); END;
CREATE TRIGGER IF NOT EXISTS repair_decisions_no_update BEFORE UPDATE ON repair_decisions BEGIN
    SELECT RAISE(ABORT, 'repair decisions are immutable'); END;
CREATE TRIGGER IF NOT EXISTS repair_decisions_no_delete BEFORE DELETE ON repair_decisions BEGIN
    SELECT RAISE(ABORT, 'repair decisions are immutable'); END;

CREATE TABLE IF NOT EXISTS repair_revocations (
    id TEXT PRIMARY KEY,
    request_id TEXT NOT NULL UNIQUE REFERENCES repair_requests(id),
    approval_decision_id TEXT NOT NULL UNIQUE REFERENCES repair_decisions(id),
    request_sha256 TEXT NOT NULL,
    revoked_by TEXT NOT NULL,
    reason TEXT NOT NULL,
    created_at TEXT NOT NULL,
    submission_sha256 TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS repair_revocations_no_update BEFORE UPDATE ON repair_revocations BEGIN
    SELECT RAISE(ABORT, 'repair revocations are immutable'); END;
CREATE TRIGGER IF NOT EXISTS repair_revocations_no_delete BEFORE DELETE ON repair_revocations BEGIN
    SELECT RAISE(ABORT, 'repair revocations are immutable'); END;

CREATE TABLE IF NOT EXISTS simulated_repair_effects (
    id TEXT PRIMARY KEY,
    incident_id TEXT NOT NULL REFERENCES incidents(id),
    action TEXT NOT NULL CHECK (action = 'simulate_restart_service'),
    service TEXT NOT NULL,
    first_request_id TEXT NOT NULL REFERENCES repair_requests(id),
    first_approval_id TEXT NOT NULL REFERENCES repair_decisions(id),
    knowledge_version INTEGER NOT NULL REFERENCES knowledge_releases(version),
    context_sha256 TEXT NOT NULL,
    created_at TEXT NOT NULL,
    result_json TEXT NOT NULL,
    sample_id_watermark INTEGER CHECK (sample_id_watermark >= 0),
    UNIQUE(incident_id, action)
);
CREATE TABLE IF NOT EXISTS simulation_executions (
    id TEXT PRIMARY KEY,
    request_id TEXT NOT NULL REFERENCES repair_requests(id),
    approval_decision_id TEXT NOT NULL REFERENCES repair_decisions(id),
    effect_id TEXT NOT NULL REFERENCES simulated_repair_effects(id),
    effect_created INTEGER NOT NULL CHECK (effect_created IN (0, 1)),
    executed_by TEXT NOT NULL,
    created_at TEXT NOT NULL,
    submission_sha256 TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS simulated_repair_effects_no_update BEFORE UPDATE ON simulated_repair_effects BEGIN
    SELECT RAISE(ABORT, 'simulated effects are immutable'); END;
CREATE TRIGGER IF NOT EXISTS simulated_repair_effects_no_delete BEFORE DELETE ON simulated_repair_effects BEGIN
    SELECT RAISE(ABORT, 'simulated effects are immutable'); END;
CREATE TRIGGER IF NOT EXISTS simulation_executions_no_update BEFORE UPDATE ON simulation_executions BEGIN
    SELECT RAISE(ABORT, 'simulation receipts are immutable'); END;
CREATE TRIGGER IF NOT EXISTS simulation_executions_no_delete BEFORE DELETE ON simulation_executions BEGIN
    SELECT RAISE(ABORT, 'simulation receipts are immutable'); END;

CREATE TABLE IF NOT EXISTS recovery_records (
    id TEXT PRIMARY KEY,
    effect_id TEXT NOT NULL UNIQUE REFERENCES simulated_repair_effects(id),
    incident_id TEXT NOT NULL UNIQUE REFERENCES incidents(id),
    service TEXT NOT NULL,
    metric TEXT NOT NULL,
    rule_id TEXT NOT NULL,
    rule_json TEXT NOT NULL,
    effect_created_at TEXT NOT NULL,
    sample_id_watermark INTEGER NOT NULL CHECK (sample_id_watermark >= 0),
    last_observed_at TEXT NOT NULL,
    verified_at TEXT NOT NULL,
    verified_by TEXT NOT NULL,
    resolution_mode TEXT NOT NULL CHECK (resolution_mode IN ('closed_by_verifier','already_resolved')),
    evidence_json TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS recovery_records_no_update BEFORE UPDATE ON recovery_records BEGIN
    SELECT RAISE(ABORT, 'recovery records are immutable'); END;
CREATE TRIGGER IF NOT EXISTS recovery_records_no_delete BEFORE DELETE ON recovery_records BEGIN
    SELECT RAISE(ABORT, 'recovery records are immutable'); END;
"""


# Additive, restart-safe upgrades for the pre-existing tasks table.
TASK_COLUMNS = {
    "available_at": "TEXT",
    "lease_token": "TEXT",
    "lease_expires_at": "TEXT",
    "max_attempts": "INTEGER NOT NULL DEFAULT 3 CHECK (max_attempts >= 1)",
}

# NULL deliberately invalidates legacy requests; never infer a release from
# an old content hash, since its publishing history is unknown.
REPAIR_REQUEST_COLUMNS = {
    "knowledge_version": "INTEGER REFERENCES knowledge_releases(version)",
}

EFFECT_COLUMNS = {
    # Legacy effects cannot prove collection order. Leave NULL, never guess.
    "sample_id_watermark": "INTEGER CHECK (sample_id_watermark >= 0)",
}


def connect(database_path: Path = DATABASE_PATH) -> sqlite3.Connection:
    database_path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(database_path, timeout=5.0)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def initialize_database(database_path: Path = DATABASE_PATH) -> None:
    if database_path == DATABASE_PATH:
        ensure_data_dir()
    with get_connection(database_path) as connection:
        # Additive upgrade for Stage 1 databases. Fail atomically if legacy
        # unresolved incidents conflict with the new uniqueness constraint.
        connection.executescript("BEGIN IMMEDIATE;\n" + SCHEMA)
        columns = {row["name"] for row in connection.execute("PRAGMA table_info(tasks)")}
        for name, definition in TASK_COLUMNS.items():
            if name not in columns:
                connection.execute(f"ALTER TABLE tasks ADD COLUMN {name} {definition}")
        columns = {row["name"] for row in connection.execute("PRAGMA table_info(repair_requests)")}
        for name, definition in REPAIR_REQUEST_COLUMNS.items():
            if name not in columns:
                connection.execute(f"ALTER TABLE repair_requests ADD COLUMN {name} {definition}")
        columns = {row["name"] for row in connection.execute("PRAGMA table_info(simulated_repair_effects)")}
        for name, definition in EFFECT_COLUMNS.items():
            if name not in columns:
                connection.execute(f"ALTER TABLE simulated_repair_effects ADD COLUMN {name} {definition}")
        connection.execute(
            "UPDATE tasks SET status = 'queued', error_code = 'legacy_unleased_task' "
            "WHERE status = 'pending' OR (status = 'running' "
            "AND (lease_token IS NULL OR lease_expires_at IS NULL))"
        )


@contextmanager
def get_connection(database_path: Path = DATABASE_PATH) -> Iterator[sqlite3.Connection]:
    connection = connect(database_path)
    try:
        yield connection
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()
