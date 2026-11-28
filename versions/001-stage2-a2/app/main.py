from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, Query

from app.core.config import DATABASE_PATH
from app.monitor.simulator import MetricSimulator
from app.persistence.database import get_connection, initialize_database


FaultScenario = Literal["orders_error_rate", "database_connections", "downstream_timeout"]


def create_app(database_path: Path = DATABASE_PATH) -> FastAPI:
    simulator = MetricSimulator()

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        initialize_database(database_path)
        yield

    application = FastAPI(
        title="AI SRE Agent",
        version="0.1.0",
        description="A local, simulated enterprise operations agent prototype.",
        lifespan=lifespan,
    )

    @application.get("/health", tags=["system"])
    def health() -> dict[str, str]:
        with get_connection(database_path) as connection:
            connection.execute("SELECT 1").fetchone()
        return {"status": "ok", "database": "ok"}

    @application.get("/api/v1/metrics/simulated", tags=["monitoring"])
    def simulated_metrics(
        service: str = Query(default="orders", min_length=1, max_length=50),
        scenario_id: FaultScenario | None = None,
    ) -> dict[str, object]:
        samples = simulator.sample(service=service, scenario_id=scenario_id)
        with get_connection(database_path) as connection:
            connection.executemany(
                "INSERT INTO metric_samples(service, metric, value, observed_at, scenario_id) "
                "VALUES (?, ?, ?, ?, ?)",
                [
                    (s.service, s.metric, s.value, s.observed_at.isoformat(), s.scenario_id)
                    for s in samples
                ],
            )
        return {
            "service": service,
            "observed_at": samples[0].observed_at.isoformat(),
            "samples": [{"metric": s.metric, "value": s.value} for s in samples],
        }

    @application.get("/api/v1/metrics", tags=["monitoring"])
    def list_metrics(
        service: str = Query(default="orders", min_length=1, max_length=50),
        limit: int = Query(default=50, ge=1, le=500),
    ) -> dict[str, object]:
        with get_connection(database_path) as connection:
            rows = connection.execute(
                "SELECT service, metric, value, observed_at, scenario_id "
                "FROM metric_samples WHERE service = ? ORDER BY id DESC LIMIT ?",
                (service, limit),
            ).fetchall()
        return {"service": service, "items": [dict(row) for row in rows]}

    return application


app = create_app()
