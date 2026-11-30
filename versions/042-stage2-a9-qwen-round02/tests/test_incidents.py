import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Barrier

import pytest

from app.monitor.detector import DetectionRule
from app.monitor.incidents import IncidentService, incident_fingerprint
from app.monitor.simulator import MetricSample
from app.persistence.database import SCHEMA, get_connection, initialize_database


START = datetime(2026, 11, 28, tzinfo=UTC)


def sample(value, second, service="orders", metric="error_rate"):
    return MetricSample(service, metric, value, START + timedelta(seconds=second))


@pytest.fixture
def service(tmp_path):
    path = tmp_path / "incidents.sqlite3"
    initialize_database(path)
    return IncidentService(path)


def test_normal_samples_and_single_spike_do_not_create_incidents(service):
    for second, value in enumerate([0.01, 0.02, 0.1, 0.04, 0.1]):
        assert service.process_sample(sample(value, second)).action == "none"
    assert service.list_incidents("orders") == []


def test_lifecycle_replay_and_recurrence(service):
    samples = [sample(value, second) for second, value in enumerate(
        [0.1, 0.2, 0.3, 0.02, 0.03, 0.02, 0.01, 0.1, 0.2]
    )]
    results = [service.process_sample(point) for point in samples]
    assert [r.action for r in results] == [
        "none", "created", "updated", "none", "none", "none", "resolved", "none", "created"
    ]
    first = results[1].incident
    assert first["first_seen_at"] == START.isoformat()
    assert first["detected_at"] == (START + timedelta(seconds=1)).isoformat()
    assert results[2].incident["occurrence_count"] == 3
    assert results[6].incident["status"] == "resolved"
    assert results[6].incident["last_seen_at"] == (START + timedelta(seconds=2)).isoformat()
    assert results[6].incident["resolved_at"] == (START + timedelta(seconds=6)).isoformat()
    assert results[-1].incident["id"] != first["id"]
    assert results[-1].incident["fingerprint"] == first["fingerprint"]
    before = service.list_incidents("orders")
    for point in samples:
        assert not service.process_sample(point).detection.accepted
    assert service.list_incidents("orders") == before


def test_restart_retains_pending_detection_and_recovery(service):
    service.process_sample(sample(0.1, 0))
    restarted = IncidentService(service.database_path)
    created = restarted.process_sample(sample(0.1, 1))
    assert created.action == "created"
    restarted.process_sample(sample(0.01, 2))
    resolved = IncidentService(service.database_path).process_sample(sample(0.01, 3))
    assert resolved.action == "resolved"
    assert resolved.incident["id"] == created.incident["id"]


def test_same_timestamp_conflict_is_ignored(service):
    service.process_sample(sample(0.1, 0))
    assert not service.process_sample(sample(0.01, 0)).detection.accepted
    assert service.process_sample(sample(0.1, 1)).action == "created"


def test_service_metric_and_rule_scopes_are_separate(service):
    rule = DetectionRule()
    other_rule = DetectionRule(rule_id="error_rate_other")
    latency_rule = DetectionRule(rule_id="latency_high", metric="latency_ms", threshold=150,
                                 recovery_threshold=120)
    for second in range(2):
        service.process_sample(sample(0.1, second), rule)
        service.process_sample(sample(0.1, second), other_rule)
        service.process_sample(sample(0.1, second, service="payments"), rule)
        service.process_sample(sample(200, second, metric="latency_ms"), latency_rule)
    assert len(service.list_incidents("orders")) == 3
    assert len(service.list_incidents("payments")) == 1
    assert incident_fingerprint("a|b", "c", "d") != incident_fingerprint("a", "b|c", "d")


def test_changed_rule_requires_new_id(service):
    service.process_sample(sample(0.1, 0))
    with pytest.raises(ValueError, match="new rule_id"):
        service.process_sample(sample(0.1, 1), DetectionRule(threshold=0.08))
    assert service.process_sample(sample(0.1, 1)).action == "created"


def test_long_gap_restarts_first_seen_time(service):
    rule = DetectionRule(max_gap=timedelta(seconds=10))
    service.process_sample(sample(0.1, 0), rule)
    assert service.process_sample(sample(0.1, 11), rule).action == "none"
    result = service.process_sample(sample(0.1, 12), rule)
    assert result.action == "created"
    assert result.incident["first_seen_at"] == (START + timedelta(seconds=11)).isoformat()


def test_concurrent_duplicate_confirmation_and_update(service):
    service.process_sample(sample(0.1, 0))

    def submit_concurrently(point):
        barrier = Barrier(2)

        def submit(_):
            barrier.wait(timeout=5)
            return IncidentService(service.database_path).process_sample(point)

        with ThreadPoolExecutor(max_workers=2) as pool:
            return list(pool.map(submit, range(2)))

    assert sorted(r.action for r in submit_concurrently(sample(0.1, 1))) == ["created", "none"]
    assert sorted(r.action for r in submit_concurrently(sample(0.1, 2))) == ["none", "updated"]
    incidents = service.list_incidents("orders")
    assert len(incidents) == 1
    assert incidents[0]["occurrence_count"] == 3
    evidence = json.loads(incidents[0]["evidence_json"])
    assert evidence["observed_value"] == 0.1
    assert "scenario_id" not in evidence


def test_constraint_blocks_duplicate_active_but_allows_history(service):
    service.process_sample(sample(0.1, 0))
    service.process_sample(sample(0.1, 1))
    with pytest.raises(sqlite3.IntegrityError):
        with get_connection(service.database_path) as connection:
            connection.execute(
                "INSERT INTO incidents SELECT 'duplicate', fingerprint, service, status, severity, "
                "first_seen_at, detected_at, last_seen_at, resolved_at, occurrence_count, created_at "
                "FROM incidents"
            )
    service.process_sample(sample(0.01, 2))
    service.process_sample(sample(0.01, 3))
    service.process_sample(sample(0.1, 4))
    assert service.process_sample(sample(0.1, 5)).action == "created"


def test_write_failure_rolls_back_state_and_incident(service):
    service.process_sample(sample(0.1, 0))
    with get_connection(service.database_path) as connection:
        connection.execute(
            "CREATE TRIGGER injected_failure BEFORE INSERT ON incident_evidence "
            "BEGIN SELECT RAISE(ABORT, 'injected failure'); END"
        )
    with pytest.raises(sqlite3.IntegrityError, match="injected failure"):
        service.process_sample(sample(0.1, 1))
    assert service.list_incidents("orders") == []
    with get_connection(service.database_path) as connection:
        row = connection.execute("SELECT * FROM detector_states").fetchone()
        assert row["abnormal_count"] == 1
        assert row["last_observed_at"] == START.isoformat()
        connection.execute("DROP TRIGGER injected_failure")
    assert service.process_sample(sample(0.1, 1)).action == "created"


def test_stage1_database_additive_upgrade_preserves_metrics(tmp_path):
    path = tmp_path / "old.sqlite3"
    with get_connection(path) as connection:
        connection.executescript(SCHEMA.split("-- resolved_at")[0])
        connection.execute(
            "INSERT INTO metric_samples(service, metric, value, observed_at) VALUES (?, ?, ?, ?)",
            ("orders", "error_rate", 0.01, START.isoformat()),
        )
        connection.execute(
            "INSERT INTO incidents VALUES ('old', 'legacy', 'orders', 'resolved', 'warning', "
            "?, ?, ?, ?, 2, ?)", ([START.isoformat()] * 5),
        )
        connection.execute(
            "INSERT INTO tasks(id, incident_id, status, created_at, updated_at) "
            "VALUES ('task-old', 'old', 'succeeded', ?, ?)", ([START.isoformat()] * 2),
        )
    initialize_database(path)
    initialize_database(path)
    with get_connection(path) as connection:
        assert connection.execute("SELECT COUNT(*) FROM metric_samples").fetchone()[0] == 1
        assert connection.execute("SELECT COUNT(*) FROM detector_states").fetchone()[0] == 0
        assert connection.execute("SELECT status FROM incidents WHERE id = 'old'").fetchone()[0] == "resolved"
        assert connection.execute("SELECT incident_id FROM tasks WHERE id = 'task-old'").fetchone()[0] == "old"


def test_timezone_equivalent_sample_is_duplicate(service):
    service.process_sample(sample(0.1, 0))
    from datetime import timezone

    same_time = MetricSample("orders", "error_rate", 0.1,
                             START.astimezone(timezone(timedelta(hours=8))))
    assert not service.process_sample(same_time).detection.accepted


def test_confirmation_count_of_one(service):
    rule = DetectionRule(consecutive_abnormal_count=1, consecutive_recovery_count=1)
    assert service.process_sample(sample(0.1, 0), rule).action == "created"
    assert service.process_sample(sample(0.01, 1), rule).action == "resolved"


def test_duplicate_legacy_incidents_abort_upgrade_without_deleting_data(tmp_path):
    path = tmp_path / "conflict.sqlite3"
    with get_connection(path) as connection:
        connection.executescript(SCHEMA.split("-- resolved_at")[0])
        for incident_id in ("old-one", "old-two"):
            connection.execute(
                "INSERT INTO incidents VALUES (?, 'same', 'orders', 'open', 'warning', "
                "?, ?, ?, NULL, 1, ?)", (incident_id, *([START.isoformat()] * 4)),
            )
    with pytest.raises(sqlite3.IntegrityError):
        initialize_database(path)
    with get_connection(path) as connection:
        assert connection.execute("SELECT COUNT(*) FROM incidents").fetchone()[0] == 2
        names = {r[0] for r in connection.execute("SELECT name FROM sqlite_master")}
        assert "detector_states" not in names
        assert "uq_incidents_active_fingerprint" not in names


def test_invalid_sample_does_not_write_state(service):
    with pytest.raises(ValueError):
        service.process_sample(sample(float("nan"), 0))
    with get_connection(service.database_path) as connection:
        assert connection.execute("SELECT COUNT(*) FROM detector_states").fetchone()[0] == 0
