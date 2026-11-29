import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.persistence.database import get_connection, initialize_database
from app.tools.investigation import READ_TOOLS, RunbookQuery, create_registry, empty_search
from app.tools.registry import ToolContext, ToolRegistry, ToolSpec
from app.rag.retrieval import RunbookRetriever


def test_metrics_tool_uses_scoped_time_window_and_hides_labels(tmp_path):
    path = tmp_path / "tools.sqlite3"
    initialize_database(path)
    start = datetime(2026, 1, 1, tzinfo=UTC)
    with get_connection(path) as connection:
        for second in range(3):
            for service in ("orders", "payments"):
                connection.execute(
                    "INSERT INTO metric_samples(service, metric, value, observed_at, scenario_id) "
                    "VALUES (?, 'error_rate', ?, ?, 'orders_error_rate')",
                    (service, 0.1 * second, (start + timedelta(seconds=second)).isoformat()),
                )

    async def run():
        registry = create_registry(path)
        context = ToolContext("orders", READ_TOOLS)
        args = {"service": "orders", "metric": "error_rate", "start": start.isoformat(),
                "end": (start + timedelta(seconds=1)).isoformat()}
        result = await registry.execute("query_metrics", args, context)
        assert result.status == "success"
        assert len(result.items) == 2
        assert all(row["service"] == "orders" and "scenario_id" not in row for row in result.items)
        assert result.items[1]["value"] == 0.1
        args["service"] = "payments"
        assert (await registry.execute("query_metrics", args, context)).error_code == "service_scope_denied"
        denied = ToolContext("orders", frozenset())
        assert (await registry.execute("query_metrics", args, denied)).error_code == "permission_denied"
        assert registry.schemas(denied) == []
        assert {s["name"] for s in registry.schemas(context)} == READ_TOOLS
    asyncio.run(run())


@pytest.mark.parametrize("changes", [
    {"limit": "3"}, {"limit": 501}, {"metric": "unknown"}, {"service": " "},
    {"start": "2026-01-01T00:00:00"}, {"start": "2027-01-01T00:00:00Z"},
    {"shell": "unexpected"},
])
def test_invalid_tool_parameters(changes, tmp_path):
    async def run():
        registry = create_registry(tmp_path / "unused.sqlite3", search=empty_search)
        args = {"service": "orders", "metric": "error_rate", "start": "2026-01-01T00:00:00Z",
                "end": "2026-01-02T00:00:00Z", **changes}
        result = await registry.execute("query_metrics", args, ToolContext("orders", READ_TOOLS))
        assert result.error_code == "invalid_parameters"
        assert not (tmp_path / "unused.sqlite3").exists()
    asyncio.run(run())


def test_unknown_empty_timeout_failure_and_registered_search(tmp_path):
    async def run():
        context = ToolContext("orders", READ_TOOLS)
        args = {"service": "orders", "query": "数据库压力"}
        registry = create_registry(tmp_path / "unused.sqlite3", search=empty_search)
        assert (await registry.execute("unknown", args, context)).error_code == "unknown_tool"
        assert (await registry.execute("search_runbooks", args, context)).status == "empty"

        async def search(query):
            assert query.service == "orders"
            return RunbookRetriever.from_directory().search(query.service, query.query, query.top_k)

        found = await create_registry(tmp_path / "unused.sqlite3", search).execute("search_runbooks", args, context)
        assert found.status == "success"
        assert found.items[0]["source_id"].startswith("orders-database#")

        async def slow(_):
            await asyncio.sleep(1)
            return []

        async def broken(_):
            raise RuntimeError("private-error")

        async def invalid_output(_):
            return None

        for handler, expected in ((slow, "tool_timeout"), (broken, "tool_failed"),
                                  (invalid_output, "invalid_tool_output")):
            custom = ToolRegistry()
            spec = ToolSpec("search_runbooks", "test search", RunbookQuery, handler, timeout=0.01)
            custom.register(spec)
            with pytest.raises(ValueError, match="Duplicate"):
                custom.register(spec)
            result = await custom.execute("search_runbooks", args, context)
            assert result.error_code == expected
            assert "private-error" not in result.model_dump_json()
    asyncio.run(run())


def test_tool_api_routes(tmp_path):
    with TestClient(create_app(tmp_path / "api.sqlite3")) as client:
        args = {"parameters": {"service": "orders", "query": "数据库"}}
        found = client.post("/api/v1/services/orders/tools/search_runbooks", json=args)
        assert found.status_code == 200
        assert found.json()["status"] == "success"
        assert found.json()["items"][0]["source_id"].startswith("orders-database#")
        assert client.post("/api/v1/services/payments/tools/search_runbooks", json=args).status_code == 403
        assert client.post("/api/v1/services/orders/tools/missing", json=args).status_code == 404
        args["parameters"]["extra"] = 1
        assert client.post("/api/v1/services/orders/tools/search_runbooks", json=args).status_code == 422
