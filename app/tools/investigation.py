import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from dataclasses import asdict
from pathlib import Path
from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator, model_validator

from app.persistence.database import get_connection
from app.tools.registry import InvalidToolOutput, ToolRegistry, ToolSpec
from app.rag.retrieval import RunbookRetriever


READ_TOOLS = frozenset({"query_metrics", "search_runbooks", "query_dependency_metrics", "query_metric_baseline"})


class MetricQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")
    service: str = Field(min_length=1, max_length=50, pattern=r"\S")
    metric: Literal["cpu_percent", "memory_percent", "latency_ms", "error_rate", "db_connections"]
    start: AwareDatetime
    end: AwareDatetime
    limit: int = Field(default=100, ge=1, le=500, strict=True)

    @model_validator(mode="after")
    def ordered_window(self):
        if self.start > self.end:
            raise ValueError("Start must not exceed end")
        return self


class RunbookQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")
    service: str = Field(min_length=1, max_length=50, pattern=r"\S")
    query: str = Field(min_length=1, max_length=200, pattern=r"\S")
    top_k: int = Field(default=3, ge=1, le=5, strict=True)


class BaselineQuery(MetricQuery):
    alert_at: AwareDatetime

    @model_validator(mode="after")
    def historical_only(self):
        if self.end >= self.alert_at:
            raise ValueError("Reference window must end before the alert")
        return self


class BaselineLookbackQuery(BaseModel):
    """Model-facing selection only; service, timestamps and limit are trusted."""
    model_config = ConfigDict(extra="forbid", strict=True)
    metric: Literal["cpu_percent", "memory_percent", "latency_ms", "error_rate", "db_connections"]
    lookback_minutes: Literal[5, 10, 30] = Field(description="Integer minutes before the alert: 5, 10 or 30")

    @field_validator("lookback_minutes", mode="before")
    @classmethod
    def integer_choice(cls, value):
        if type(value) is not int:
            raise ValueError("Lookback must be an integer choice")
        return value


def baseline_from_lookback(parameters: dict, *, service: str, alert_at: datetime) -> BaselineQuery:
    selection = BaselineLookbackQuery.model_validate(parameters)
    return BaselineQuery(service=service, metric=selection.metric,
                         start=alert_at - timedelta(minutes=selection.lookback_minutes),
                         end=alert_at - timedelta(microseconds=1), alert_at=alert_at, limit=100)


class DependencyQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")
    service: str = Field(min_length=1, max_length=50, pattern=r"\S")
    start: AwareDatetime
    end: AwareDatetime
    limit: int = Field(default=100, ge=1, le=500, strict=True)

    @model_validator(mode="after")
    def ordered_window(self):
        if self.start > self.end:
            raise ValueError("Start must not exceed end")
        return self


class DependencyObservation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    observation_id: UUID
    service: str
    metric: Literal["dependency_latency_ms", "dependency_timeout_count"]
    value: float = Field(strict=True, ge=0, allow_inf_nan=False)
    unit: Literal["ms", "count"]
    observed_at: AwareDatetime
    source_kind: Literal["simulated_observation", "measured_observation"]

    @model_validator(mode="after")
    def matching_unit_and_count(self):
        expected = "ms" if self.metric == "dependency_latency_ms" else "count"
        if self.unit != expected or (expected == "count" and not self.value.is_integer()):
            raise ValueError("Dependency unit/count mismatch")
        return self


class RunbookHit(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    source_id: str
    service: str
    revision: str
    title: str
    text: str = Field(min_length=1)
    source_file: str
    start_line: int = Field(ge=1)
    end_line: int = Field(ge=1)
    content_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    corpus_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    score: float = Field(gt=0, allow_inf_nan=False)


async def empty_search(query: RunbookQuery) -> list[dict[str, object]]:
    """Explicit empty retrieval for fallback/testing; no fabricated evidence."""
    return []


def create_registry(
    database_path: Path,
    search: Callable[[RunbookQuery], Awaitable[list[dict[str, object]]]] | None = None,
    retriever: RunbookRetriever | None = None,
    *, dependency_query: Callable[[DependencyQuery], Awaitable[list[dict[str, object]]]] | None = None,
) -> ToolRegistry:
    registry = ToolRegistry()
    authoritative = retriever if retriever is not None else RunbookRetriever.from_directory()
    if search is None:
        search = authoritative.search_tool

    async def validated_search(args: RunbookQuery) -> list[dict[str, object]]:
        items = await search(args)
        if not isinstance(items, list) or len(items) > args.top_k:
            raise InvalidToolOutput("Invalid retrieval result count")
        validated = []
        seen = set()
        for item in items:
            hit = RunbookHit.model_validate(item)
            source = authoritative.resolve(hit.source_id, args.service)
            if source is None or hit.source_id in seen:
                raise InvalidToolOutput("Unknown, duplicate, or out-of-scope source")
            if hit.corpus_sha256 != authoritative.corpus_sha256:
                raise InvalidToolOutput("Retrieval corpus version mismatch")
            data = hit.model_dump()
            if any(data[key] != value for key, value in asdict(source).items()):
                raise InvalidToolOutput("Retrieval result does not match source snapshot")
            seen.add(hit.source_id)
            validated.append(data)
        return validated

    async def query_metrics(args: MetricQuery) -> list[dict[str, object]]:
        def read():
            with get_connection(database_path) as connection:
                connection.execute("PRAGMA query_only = ON")
                rows = connection.execute(
                    "SELECT id, service, metric, value, observed_at FROM metric_samples "
                    "WHERE service = ? AND metric = ? AND observed_at >= ? AND observed_at <= ? "
                    "ORDER BY observed_at, id LIMIT ?",
                    (args.service, args.metric, args.start.astimezone(UTC).isoformat(),
                     args.end.astimezone(UTC).isoformat(), args.limit),
                ).fetchall()
            return [dict(row) for row in rows]

        # Read-only work can outlive coroutine cancellation until the bounded
        # SQLite operation returns; no write is permitted in this handler.
        return await asyncio.to_thread(read)

    async def query_dependency_metrics(args: DependencyQuery) -> list[dict[str, object]]:
        # No real dependency adapter exists yet. Default is explicitly NO DATA,
        # never infer dependency metrics from scenario names or order latency.
        if dependency_query is None:
            return []
        items = await dependency_query(args)
        if not isinstance(items, list) or len(items) > args.limit:
            raise InvalidToolOutput("Invalid dependency result count")
        validated, seen = [], set()
        for item in items:
            row = DependencyObservation.model_validate(item)
            if (row.service != args.service or not args.start <= row.observed_at <= args.end
                    or row.observation_id in seen):
                raise InvalidToolOutput("Dependency observation outside query or duplicated")
            seen.add(row.observation_id)
            validated.append(row.model_dump(mode="json"))
        return validated

    async def query_metric_baseline(args: BaselineQuery) -> list[dict[str, object]]:
        def read():
            if not database_path.is_file():
                return []
            with get_connection(database_path) as connection:
                connection.execute("PRAGMA query_only = ON")
                rows = connection.execute(
                    "SELECT value, observed_at FROM metric_samples WHERE service = ? AND metric = ? "
                    "AND observed_at >= ? AND observed_at <= ? ORDER BY observed_at DESC, id DESC LIMIT ?",
                    (args.service, args.metric, args.start.astimezone(UTC).isoformat(),
                     args.end.astimezone(UTC).isoformat(), args.limit),
                ).fetchall()
            if not rows:
                return []
            # A historical comparison is not proof this window was healthy.
            from math import isfinite
            from app.investigation.inputs import METRIC_UNITS
            values = [r["value"] for r in rows]
            if any(type(v) not in (int, float) or not isfinite(v) or v < 0 for v in values):
                raise InvalidToolOutput("Invalid historical observation")
            return [{"service": args.service, "metric": args.metric, "unit": METRIC_UNITS[args.metric],
                     "sample_count": len(values), "mean": sum(values) / len(values),
                     "min": min(values), "max": max(values),
                     "first_observed_at": rows[-1]["observed_at"], "last_observed_at": rows[0]["observed_at"],
                     "reference_kind": "historical_reference_not_verified_healthy"}]
        return await asyncio.to_thread(read)

    registry.register(ToolSpec("query_metrics", "Query observed metrics in a bounded time window",
                               MetricQuery, query_metrics))
    registry.register(ToolSpec("search_runbooks", "Retrieve runbook evidence for the scoped service",
                               RunbookQuery, validated_search))
    registry.register(ToolSpec("query_dependency_metrics", "Query dependency observations; empty means no data",
                               DependencyQuery, query_dependency_metrics))
    registry.register(ToolSpec("query_metric_baseline", "Read historical reference observations before the alert; not verified healthy",
                               BaselineQuery, query_metric_baseline))
    return registry
