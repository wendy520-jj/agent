"""Pure, incremental detection for the initial order error-rate rule."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from math import isfinite
from typing import Literal

from app.monitor.simulator import MetricSample


@dataclass(frozen=True, slots=True)
class DetectionRule:
    rule_id: str = "error_rate_high_v1"
    metric: str = "error_rate"
    threshold: float = 0.05
    recovery_threshold: float = 0.03
    consecutive_abnormal_count: int = 2
    consecutive_recovery_count: int = 2
    max_gap: timedelta | None = None

    def __post_init__(self) -> None:
        if not self.rule_id or not self.metric:
            raise ValueError("Rule ID and metric must be nonempty")
        if not (isfinite(self.threshold) and isfinite(self.recovery_threshold)):
            raise ValueError("Thresholds must be finite")
        if self.recovery_threshold >= self.threshold:
            raise ValueError("Recovery threshold must be below abnormal threshold")
        counts = (self.consecutive_abnormal_count, self.consecutive_recovery_count)
        if any(type(count) is not int or count < 1 for count in counts):
            raise ValueError("Consecutive counts must be positive integers")
        if self.max_gap is not None and self.max_gap <= timedelta(0):
            raise ValueError("Maximum gap must be positive")


@dataclass(frozen=True, slots=True)
class DetectionState:
    service: str
    metric: str = "error_rate"
    rule_id: str = "error_rate_high_v1"
    abnormal: bool = False
    abnormal_count: int = 0
    recovery_count: int = 0
    last_observed_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class DetectionResult:
    state: DetectionState
    transition: Literal["none", "confirmed_abnormal", "confirmed_recovery"]
    accepted: bool
    reason: str
    sample: MetricSample


def evaluate_sample(
    state: DetectionState,
    sample: MetricSample,
    rule: DetectionRule = DetectionRule(),
) -> DetectionResult:
    """Return new state without mutating input, reading a clock, or performing I/O.

    Duplicate timestamps and older observations are ignored. A configured gap
    breaks pending streaks but preserves a confirmed abnormal state. Time-based
    freshness is the caller's responsibility. scenario_id is never inspected.
    """
    if (state.service, state.metric, state.rule_id) != (
        sample.service, sample.metric, rule.rule_id
    ) or sample.metric != rule.metric:
        raise ValueError("State, sample, and rule must belong to the same group")
    if not isfinite(sample.value) or sample.value < 0:
        raise ValueError("Metric value must be finite and nonnegative")
    if sample.observed_at.utcoffset() is None:
        raise ValueError("Observation time must be timezone-aware")
    if state.last_observed_at is not None:
        if state.last_observed_at.utcoffset() is None:
            raise ValueError("State time must be timezone-aware")
        if sample.observed_at <= state.last_observed_at:
            return DetectionResult(state, "none", False, "duplicate_or_out_of_order", sample)

    abnormal_count = state.abnormal_count
    recovery_count = state.recovery_count
    if (
        rule.max_gap is not None
        and state.last_observed_at is not None
        and sample.observed_at - state.last_observed_at > rule.max_gap
    ):
        abnormal_count = recovery_count = 0

    abnormal = state.abnormal
    transition = "none"
    if sample.value > rule.threshold:
        abnormal_count = abnormal_count + 1 if not abnormal else 0
        recovery_count = 0
        reason = "above_threshold"
        if abnormal_count >= rule.consecutive_abnormal_count:
            abnormal = True
            abnormal_count = 0
            transition = "confirmed_abnormal"
    elif sample.value < rule.recovery_threshold:
        abnormal_count = 0
        recovery_count = recovery_count + 1 if abnormal else 0
        reason = "below_recovery_threshold"
        if recovery_count >= rule.consecutive_recovery_count:
            abnormal = False
            recovery_count = 0
            transition = "confirmed_recovery"
    else:
        abnormal_count = recovery_count = 0
        reason = "hysteresis_band"

    new_state = DetectionState(
        service=state.service,
        metric=state.metric,
        rule_id=state.rule_id,
        abnormal=abnormal,
        abnormal_count=abnormal_count,
        recovery_count=recovery_count,
        last_observed_at=sample.observed_at,
    )
    return DetectionResult(new_state, transition, True, reason, sample)
