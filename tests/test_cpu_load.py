import json
from pathlib import Path

from evaluations.cpu_load.run import summary


def test_archived_load_has_real_endpoints_counts_and_monotonic_times():
    root = Path(__file__).resolve().parents[1] / "reports/a10-cpu-124"
    warm = json.loads((root / "warm.json").read_bytes())
    assert warm["status"] == "succeeded"
    for level in (1, 2, 4):
        data = json.loads((root / f"c{level}.json").read_bytes())
        rows = data["rows"]
        assert len(rows) == 4
        assert summary(rows) == data["stats"]
        for r in rows:
            assert r["arrival_ms"] <= r["begin_ms"] <= r["text_at_ms"] <= r["end_ms"]
            assert r["sse"]["request"] == warm["request"]
            assert r["sse"]["finish_reason"] == "stop" and r["sse"]["done"]
            assert r["sse"]["text"] and r["sse"]["usage"]["completion_tokens"] > 0
            assert sum(x["begin_ms"] <= r["begin_ms"] < x["end_ms"] for x in rows) <= level


def test_failures_and_missing_usage_do_not_inflate_throughput():
    row = dict(end_ms=1000, queue_ms=0, first_text_ms=10, arrival_to_text_ms=10,
               e2e_ms=1000, sse=dict(status="succeeded", usage=None))
    stats = summary([row, dict(end_ms=2000, sse=dict(status="failed"))])
    assert stats["ok"] == 1 and stats["total"] == 2
    assert stats["tokens_s"] is None and stats["requests_s"] == 0.5
