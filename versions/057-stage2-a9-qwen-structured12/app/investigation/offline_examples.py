"""Offline visibility examples; explicit tool calls, no LLM/graph execution."""

import argparse
import asyncio
import json
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from app.investigation.inputs import build_initial_alert, initial_prompt, tool_evidence
from app.persistence.database import get_connection, initialize_database
from app.tools.investigation import READ_TOOLS, create_registry
from app.tools.registry import ToolContext


async def make_examples(records: dict) -> dict:
    """Handwritten test records are private input, not pre-injected model data."""
    alert = build_initial_alert(event_id=records["event_id"], service=records["service"],
        alert_at=datetime.fromisoformat(records["alert_at"]), samples=records["alert_samples"])
    visible = {"payload": alert.model_dump(mode="json"), "prompt": initial_prompt(alert)}
    context = ToolContext(alert.service, READ_TOOLS)
    result = {}
    # Each branch has the SAME alert; evidence availability is independent of
    # incident labels. No rule derives dependency values from alert values.
    with TemporaryDirectory(prefix="aiops-visibility-") as temporary:
        for name, available in (("found", True), ("no-data", False)):
            path = Path(temporary) / (name + ".sqlite3")
            initialize_database(path)
            if available:
                with get_connection(path) as connection:
                    connection.executemany(
                        "INSERT INTO metric_samples(service, metric, value, observed_at) VALUES (?, ?, ?, ?)",
                        [(r["service"], r["metric"], r["value"], r["observed_at"]) for r in records["historical_samples"]])

            async def dependency_source(query):
                return [r for r in records["dependency_observations"] if r["service"] == query.service
                        and query.start <= datetime.fromisoformat(r["observed_at"]) <= query.end][:query.limit]

            registry = create_registry(path, dependency_query=dependency_source if available else None)
            requests = [{"tool": "query_dependency_metrics", "parameters": {"service": alert.service,
                "start": records["alert_at"], "end": records["alert_at"]}}]
            requests.extend({"tool": "query_metric_baseline", "parameters": {"service": alert.service,
                "metric": metric, "alert_at": records["alert_at"], **records["reference_window"]}}
                for metric in ("error_rate", "latency_ms", "db_connections"))
            additions = [tool_evidence(await registry.execute(req["tool"], req["parameters"], context))
                         for req in requests]
            result[name] = {"mode": "offline_handwritten_observation_fixture", "model_api_calls": 0,
                "model_initial": visible, "explicit_tool_requests": requests,
                "after_tool_queries": additions,
                "limitations": "Synthetic observations; historical reference is not independently verified healthy. No diagnosis or model result."}
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--records", type=Path, default=Path("tests/fixtures/a7_observation_records.json"))
    parser.add_argument("--output", type=Path, default=Path("reports/a7-neutral-input"))
    args = parser.parse_args()
    records = json.loads(args.records.read_text(encoding="utf-8"))
    examples = asyncio.run(make_examples(records))
    args.output.mkdir(parents=True, exist_ok=False)
    for name, data in examples.items():
        (args.output / (name + ".json")).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"output": args.output.as_posix(), "cases": list(examples), "model_api_calls": 0}))


if __name__ == "__main__":
    main()
