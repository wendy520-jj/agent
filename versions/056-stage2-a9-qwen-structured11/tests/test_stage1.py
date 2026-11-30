from fastapi.testclient import TestClient

from app.main import create_app


def test_http_health_metrics_and_database_persistence(tmp_path):
    database_path = tmp_path / "stage1.sqlite3"
    with TestClient(create_app(database_path)) as client:
        health = client.get("/health")
        assert health.status_code == 200
        assert health.json() == {"status": "ok", "database": "ok"}

        generated = client.get("/api/v1/metrics/simulated?service=orders")
        assert generated.status_code == 200
        assert len(generated.json()["samples"]) == 5
        assert {row["metric"] for row in generated.json()["samples"]} == {
            "cpu_percent", "memory_percent", "latency_ms", "error_rate", "db_connections"
        }
        normal = {row["metric"]: row["value"] for row in generated.json()["samples"]}
        assert normal["error_rate"] < 0.05
        assert normal["db_connections"] < 40
        assert normal["latency_ms"] < 150

    # A new app instance simulates a process restart with the same SQLite file.
    with TestClient(create_app(database_path)) as restarted_client:
        persisted = restarted_client.get("/api/v1/metrics?service=orders")
        assert persisted.status_code == 200
        assert len(persisted.json()["items"]) == 5


def test_three_fault_scenarios_are_exposed_and_persisted(tmp_path):
    app = create_app(tmp_path / "scenarios.sqlite3")
    cases = [
        ("orders_error_rate", "error_rate", 0.30),
        ("database_connections", "db_connections", 85.0),
        ("downstream_timeout", "latency_ms", 1000.0),
    ]
    with TestClient(app) as client:
        for scenario, target_metric, lower_bound in cases:
            response = client.get(
                "/api/v1/metrics/simulated",
                params={"service": "orders", "scenario_id": scenario},
            )
            assert response.status_code == 200
            values = {row["metric"]: row["value"] for row in response.json()["samples"]}
            assert values[target_metric] > lower_bound

        persisted = client.get("/api/v1/metrics", params={"service": "orders", "limit": 15})
        assert persisted.status_code == 200
        assert len(persisted.json()["items"]) == 15
        assert {row["scenario_id"] for row in persisted.json()["items"]} == {
            scenario for scenario, _, _ in cases
        }


def test_invalid_metric_query_parameters_return_422(tmp_path):
    with TestClient(create_app(tmp_path / "invalid.sqlite3")) as client:
        assert client.get("/api/v1/metrics/simulated", params={"service": ""}).status_code == 422
        assert client.get(
            "/api/v1/metrics/simulated", params={"scenario_id": "unknown"}
        ).status_code == 422
        assert client.get("/api/v1/metrics", params={"limit": 0}).status_code == 422
        assert client.get("/api/v1/metrics", params={"limit": 501}).status_code == 422
