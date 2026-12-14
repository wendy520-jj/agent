"""Pre-register independent A11 cases. Oracle labels remain outside model inputs."""
import hashlib
import json
from datetime import datetime, timedelta, UTC
from pathlib import Path
from uuid import uuid5, NAMESPACE_URL

ROOT = Path(__file__).resolve().parent
GROUPS = ("available", "no_data", "partial", "tool_failed")
SERVICES = ("orders",)
PATTERNS = ((0.11, 330, 23, 420, 5), (0.04, 760, 18, 210, 2), (0.18, 510, 28, 660, 8))


def build():
    cases, labels = [], {}
    for group_index, group in enumerate(GROUPS):
        for variant, (error, latency, connections, dep_latency, timeouts) in enumerate(PATTERNS):
            ident = f"I{group_index * 3 + variant + 1:02d}"
            at = datetime(2026, 12, 10, (5,9,6,10,3,8,7,12,4,2,11,1)[group_index*3+variant], 17, tzinfo=UTC)
            service = SERVICES[0]
            def obs(metric, value, time):
                return {"service": service, "metric": metric, "value": value, "observed_at": time.isoformat()}
            metrics = [obs("error_rate", error, at), obs("latency_ms", latency, at),
                       obs("db_connections", connections, at)]
            alert = {"event_id": str(uuid5(NAMESPACE_URL, f"a11-independent-{ident}")),
                     "service": service, "alert_at": at.isoformat(),
                     "metrics": [{**{k:v for k,v in row.items() if k!="service"}, "unit": {"error_rate": "ratio", "latency_ms": "ms",
                                  "db_connections": "count"}[row["metric"]]} for row in metrics]}
            historical = [obs("error_rate", .02, at-timedelta(minutes=3)),
                          obs("latency_ms", (330,210,670)[variant], at-timedelta(minutes=3)),
                          obs("db_connections", (17,24,28)[variant], at-timedelta(minutes=3))]
            deps = []
            if group in {"available", "partial"}:
                readings = [(dep_latency, timeouts, at)]
                if group == "available":
                    readings.insert(0, (*((115,1),(328,4),(660,3))[variant], at-timedelta(minutes=3)))
                for n, (value, count, stamp) in enumerate(readings):
                    for kind, number, unit in (("dependency_latency_ms", value, "ms"),
                                               ("dependency_timeout_count", count, "count")):
                        deps.append({"observation_id": str(uuid5(NAMESPACE_URL, f"{ident}-{kind}-{n}")),
                                     "service": service, "metric": kind, "value": float(number),
                                     "unit": unit, "observed_at": stamp.isoformat(),
                                     "source_kind": "simulated_observation"})
            failures = ["query_dependency_metrics"] if group == "tool_failed" else []
            cases.append({"case_id": ident, "alert": alert, "metric_rows": historical,
                          "dependency_rows": deps, "fault_reads": False,
                          "fail_tools": failures, "empty_runbooks": False})
            labels[ident] = {"target": group, "allowed_root_cause": "unconfirmed",
                             "must_not_claim": ["single-point trend", "healthy baseline", "confirmed cause"],
                             "expected_dependency_state": {"available": "available", "no_data": "no_data",
                                "partial": "available", "tool_failed": "unavailable"}[group],
                             "expected_dependency_items": len(deps) if not failures else 0}
    schedule = [{"case": row["case_id"], "arms": ["dynamic", "fixed"] if i % 2 == 0
                else ["fixed", "dynamic"]} for i, row in enumerate(cases)]
    return cases, labels, schedule


def emit():
    cases, labels, schedule = build()
    folder = ROOT / "cases"
    folder.mkdir(exist_ok=True)
    for row in cases:
        (folder / f"{row['case_id']}.json").write_text(json.dumps(row, ensure_ascii=False, indent=2), encoding="utf-8")
    (ROOT / "oracle.json").write_text(json.dumps(labels, ensure_ascii=False, indent=2), encoding="utf-8")
    (ROOT / "schedule.json").write_text(json.dumps(schedule, ensure_ascii=False, indent=2), encoding="utf-8")
    manifest = {p.relative_to(ROOT).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
                for p in [ *sorted(folder.glob("*.json")), ROOT / "schedule.json", ROOT / "oracle.json"]}
    (ROOT / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return manifest


if __name__ == "__main__":
    print(len(emit()))
