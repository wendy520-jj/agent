from datetime import UTC, datetime, timedelta

import pytest

from app.monitor.detector import DetectionRule, DetectionState, evaluate_sample
from app.monitor.simulator import MetricSample, MetricSimulator


START = datetime(2026, 1, 1, tzinfo=UTC)


def sample(value, second=0, service="orders", metric="error_rate", scenario=None):
    return MetricSample(service, metric, value, START + timedelta(seconds=second), scenario)


@pytest.mark.parametrize(
    "values,transitions,abnormal,high,low",
    [
        ([0.01, 0.02], ["none", "none"], False, 0, 0),
        ([0.06], ["none"], False, 1, 0),
        ([0.06, 0.04, 0.06], ["none"] * 3, False, 1, 0),
        ([0.06, 0.07, 0.08], ["none", "confirmed_abnormal", "none"], True, 0, 0),
        ([0.06, 0.07, 0.02], ["none", "confirmed_abnormal", "none"], True, 0, 1),
        ([0.06, 0.07, 0.02, 0.01],
         ["none", "confirmed_abnormal", "none", "confirmed_recovery"], False, 0, 0),
        ([0.06, 0.05, 0.06], ["none"] * 3, False, 1, 0),
        ([0.06, 0.07, 0.028, 0.03, 0.017],
         ["none", "confirmed_abnormal", "none", "none", "none"], True, 0, 1),
        ([0.06, 0.07, 0.02, 0.08, 0.02],
         ["none", "confirmed_abnormal", "none", "none", "none"], True, 0, 1),
        ([0.06, 0.07, 0.01, 0.01, 0.06, 0.07],
         ["none", "confirmed_abnormal", "none", "confirmed_recovery",
          "none", "confirmed_abnormal"], True, 0, 0),
    ],
)
def test_sequences(values, transitions, abnormal, high, low):
    state = DetectionState("orders")
    actual = []
    for second, value in enumerate(values):
        result = evaluate_sample(state, sample(value, second))
        state = result.state
        actual.append(result.transition)
    assert actual == transitions
    assert (state.abnormal, state.abnormal_count, state.recovery_count) == (abnormal, high, low)


@pytest.mark.parametrize("second", [0, 1])
def test_duplicate_and_older_samples_do_not_advance_state(second):
    state = evaluate_sample(DetectionState("orders"), sample(0.08, 1)).state
    result = evaluate_sample(state, sample(0.09, second))
    assert not result.accepted
    assert result.state is state
    assert result.transition == "none"


@pytest.mark.parametrize("abnormal", [False, True])
def test_long_gap_breaks_streak_without_assuming_recovery(abnormal):
    state = DetectionState("orders", abnormal=abnormal)
    rule = DetectionRule(max_gap=timedelta(seconds=10))
    value = 0.01 if abnormal else 0.08
    state = evaluate_sample(state, sample(value), rule).state
    result = evaluate_sample(state, sample(value, 11), rule)
    assert result.transition == "none"
    assert result.state.abnormal is abnormal
    assert (result.state.recovery_count if abnormal else result.state.abnormal_count) == 1


def test_groups_cannot_share_state():
    state = DetectionState("orders")
    with pytest.raises(ValueError):
        evaluate_sample(state, sample(0.1, service="payments"))
    with pytest.raises(ValueError):
        evaluate_sample(state, sample(100, metric="latency_ms"))
    with pytest.raises(ValueError):
        evaluate_sample(state, sample(0.1), DetectionRule(rule_id="other"))
    other = evaluate_sample(DetectionState("payments"), sample(0.1, service="payments"))
    assert other.state.abnormal_count == 1
    assert state.abnormal_count == 0


@pytest.mark.parametrize("value", [float("nan"), float("inf"), -0.01])
def test_invalid_values_rejected(value):
    with pytest.raises(ValueError):
        evaluate_sample(DetectionState("orders"), sample(value))


def test_naive_time_rejected():
    with pytest.raises(ValueError):
        evaluate_sample(DetectionState("orders"), MetricSample(
            "orders", "error_rate", 0.1, datetime(2026, 1, 1)
        ))


@pytest.mark.parametrize("kwargs", [
    {"threshold": 0.02}, {"threshold": float("nan")},
    {"consecutive_abnormal_count": 0}, {"consecutive_recovery_count": 1.5},
    {"max_gap": timedelta(0)},
])
def test_invalid_rule_rejected(kwargs):
    with pytest.raises(ValueError):
        DetectionRule(**kwargs)


def test_scenario_label_is_ignored_and_inputs_are_not_mutated():
    state = DetectionState("orders")
    a = evaluate_sample(state, sample(0.01, scenario="orders_error_rate"))
    b = evaluate_sample(state, sample(0.01))
    assert a.state == b.state
    assert a.transition == b.transition
    assert state.last_observed_at is None


def test_seed_zero_replay_matches_a1():
    simulator = MetricSimulator(seed=0)
    state = DetectionState("orders")
    values, transitions = [], []
    for second, scenario in enumerate([None] * 2 + ["orders_error_rate"] * 3 + [None] * 3):
        generated = next(s for s in simulator.sample(scenario_id=scenario) if s.metric == "error_rate")
        # Fixed observation times make detector results reproducible as well as values.
        result = evaluate_sample(state, sample(generated.value, second, scenario=scenario))
        state = result.state
        values.append(generated.value)
        transitions.append(result.transition)
    assert values == [0.014, 0.0, 0.367, 0.358, 0.341, 0.032, 0.028, 0.017]
    assert transitions == ["none", "none", "none", "confirmed_abnormal",
                           "none", "none", "none", "confirmed_recovery"]
