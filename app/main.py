from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Literal
import logging

import httpx

from fastapi import FastAPI, HTTPException, Query

from app.core.config import DATABASE_PATH
from app.monitor.simulator import MetricSimulator
from app.monitor.simulator import MetricSample
from app.monitor.incidents import IncidentService
from app.persistence.database import get_connection, initialize_database
from app.tasks.service import TaskService
from app.api.infrastructure import router as infrastructure_router
from app.inference.manager import CompatibleProvider, InferenceManager, ModelConfig
from app.tools.investigation import create_registry
from app.investigation.reviews import ReviewService
from app.notifications import NotificationService
from app.approvals import ApprovalService


FaultScenario = Literal["orders_error_rate", "database_connections", "downstream_timeout"]


def create_app(
    database_path: Path = DATABASE_PATH, model_config: ModelConfig | None = None,
    model_transport: httpx.AsyncBaseTransport | None = None,
) -> FastAPI:
    simulator = MetricSimulator()
    incidents = IncidentService(database_path)
    tasks = TaskService(database_path)
    reviews = ReviewService(database_path)
    notifications = NotificationService(database_path)
    approvals = ApprovalService(database_path)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        initialize_database(database_path)
        logging.basicConfig(level=logging.INFO)
        config = model_config if model_config is not None else ModelConfig.from_env()
        async with httpx.AsyncClient(transport=model_transport, trust_env=False) as client:
            application.state.inference = InferenceManager(CompatibleProvider(config, client))
            application.state.tools = create_registry(database_path)
            yield

    application = FastAPI(
        title="AI SRE Agent",
        version="0.1.0",
        description="A local, simulated enterprise operations agent prototype.",
        lifespan=lifespan,
    )
    application.include_router(infrastructure_router)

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
    def get_task(task_id: str, include_draft: bool = False) -> dict[str, object]:
        try:
            return tasks.detail(task_id, include_draft=include_draft)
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

    @application.get("/api/v1/tasks/{task_id}/reviews", tags=["tasks"])
    def list_reviews(task_id: str) -> dict[str, object]:
        try:
            return reviews.list(task_id)
        except LookupError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error

    @application.get("/api/v1/tasks/{task_id}/notifications", tags=["tasks"])
    def list_notifications(task_id: str, limit: int = Query(default=50, ge=1, le=100)) -> dict[str, object]:
        try:
            return notifications.list(task_id, limit)
        except LookupError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error

    @application.get("/api/v1/tasks/{task_id}/repair-requests", tags=["tasks"])
    def list_repair_requests(task_id: str) -> dict[str, object]:
        try:
            return approvals.list(task_id)
        except LookupError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error

    return application


app = create_app()
