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
"""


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
        connection.executescript("BEGIN IMMEDIATE;\n" + SCHEMA + "\nCOMMIT;")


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
