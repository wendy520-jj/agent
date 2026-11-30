from dataclasses import dataclass
from datetime import UTC, datetime
from random import Random


@dataclass(frozen=True, slots=True)
class MetricSample:
    service: str
    metric: str
    value: float
    observed_at: datetime
    scenario_id: str | None = None


class MetricSimulator:
    """Generate reproducible synthetic service metrics; no real host is monitored."""

    def __init__(self, seed: int = 0) -> None:
        self._random = Random(seed)

    def sample(self, service: str = "orders", scenario_id: str | None = None) -> list[MetricSample]:
        now = datetime.now(UTC)
        baseline = {
            "cpu_percent": 35.0,
            "memory_percent": 58.0,
            "latency_ms": 90.0,
            "error_rate": 0.01,
            "db_connections": 24.0,
        }
        if scenario_id == "orders_error_rate":
            baseline.update(error_rate=0.35, latency_ms=420.0)
        elif scenario_id == "database_connections":
            baseline.update(db_connections=92.0, latency_ms=260.0)
        elif scenario_id == "downstream_timeout":
            baseline.update(latency_ms=1500.0, error_rate=0.18)

        samples = []
        for metric, center in baseline.items():
            spread = max(center * 0.03, 0.01)
            samples.append(
                MetricSample(
                    service=service,
                    metric=metric,
                    value=round(max(0.0, self._random.gauss(center, spread)), 3),
                    observed_at=now,
                    scenario_id=scenario_id,
                )
            )
        return samples
