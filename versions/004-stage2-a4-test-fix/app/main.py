from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Query

from app.core.config import DATABASE_PATH
from app.monitor.simulator import MetricSimulator
from app.monitor.simulator import MetricSample
from app.monitor.incidents import IncidentService
from app.persistence.database import get_connection, initialize_database
from app.tasks.service import TaskService


FaultScenario = Literal["orders_error_rate", "database_connections", "downstream_timeout"]


def create_app(database_path: Path = DATABASE_PATH) -> FastAPI:
    simulator = MetricSimulator()
    incidents = IncidentService(database_path)
    tasks = TaskService(database_path)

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

    @application.post("/api/v1/detections/run", tags=["incidents"])
    def run_detection(
        service: str = Query(default="orders", min_length=1, max_length=50),
        limit: int = Query(default=100, ge=1, le=500),
    ) -> dict[str, object]:
        # Bounded recent window, replayed oldest first. Only the initial error-rate
        # rule is enabled. scenario_id is not exposed to the detector.
        with get_connection(database_path) as connection:
            rows = connection.execute(
                "SELECT service, metric, value, observed_at FROM metric_samples "
                "WHERE service = ? AND metric = 'error_rate' "
                "ORDER BY observed_at DESC, id DESC LIMIT ?", (service, limit),
            ).fetchall()
        results = []
        for row in reversed(rows):
            update = incidents.process_sample(MetricSample(
                row["service"], row["metric"], row["value"], datetime.fromisoformat(row["observed_at"])
            ))
            task_id = None
            if update.incident is not None:
                task_id = tasks.enqueue(update.incident["id"])["id"]
            results.append({
                "observed_at": row["observed_at"], "accepted": update.detection.accepted,
                "reason": update.detection.reason, "action": update.action,
                "incident_id": update.incident["id"] if update.incident else None,
                "task_id": task_id,
            })
        return {"service": service, "items": results}

    @application.get("/api/v1/incidents", tags=["incidents"])
    def list_incidents(
        service: str = Query(default="orders", min_length=1, max_length=50),
        limit: int = Query(default=50, ge=1, le=500),
    ) -> dict[str, object]:
        return {"service": service, "items": incidents.list_incidents(service, limit)}

    @application.post("/api/v1/incidents/{incident_id}/tasks", status_code=202, tags=["tasks"])
    def enqueue_task(incident_id: str) -> dict[str, object]:
        try:
            return tasks.enqueue(incident_id)
        except LookupError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error

    @application.get("/api/v1/tasks/{task_id}", tags=["tasks"])
    def get_task(task_id: str) -> dict[str, object]:
        try:
            return tasks.get(task_id)
        except LookupError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error

    @application.post("/api/v1/tasks/{task_id}/cancel", tags=["tasks"])
    def cancel_task(task_id: str) -> dict[str, object]:
        try:
            return tasks.cancel(task_id)
        except LookupError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error
        except ValueError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error

    return application


app = create_app()
