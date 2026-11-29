import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC
from dataclasses import asdict
from pathlib import Path
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from app.persistence.database import get_connection
from app.tools.registry import InvalidToolOutput, ToolRegistry, ToolSpec
from app.rag.retrieval import RunbookRetriever


READ_TOOLS = frozenset({"query_metrics", "search_runbooks"})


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

    registry.register(ToolSpec("query_metrics", "Query observed metrics in a bounded time window",
                               MetricQuery, query_metrics))
    registry.register(ToolSpec("search_runbooks", "Retrieve runbook evidence for the scoped service",
                               RunbookQuery, validated_search))
    return registry
