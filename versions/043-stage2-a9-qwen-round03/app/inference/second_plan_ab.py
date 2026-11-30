"""Two single local planning requests from a frozen historical success state.

Diagnostic CLI only: no graph continuation, tool execution or task/database writes.
"""

import argparse
import asyncio
from copy import deepcopy
from datetime import datetime
import json
from pathlib import Path

import httpx
from pydantic import ValidationError

from app.inference.local_investigation import LocalRecordingTransport, local_investigation_config
from app.inference.local_probe import LocalProbeProvider
from app.inference.manager import InferenceError, InferenceManager
from app.investigation.graph import InvestigationDecision
from app.tools.investigation import (
    READ_TOOLS, BaselineLookbackQuery, DependencyQuery, MetricQuery, RunbookQuery, baseline_from_lookback,
)


def prepare_inputs(source: Path) -> dict:
    calls = json.loads((source / "model-calls.json").read_text(encoding="utf-8"))
    outcome = json.loads((source / "outcome.json").read_text(encoding="utf-8"))
    state = deepcopy(outcome["task"]["result"]["graph_state"])
    cutoff = next(i for i, t in enumerate(state["trace"]) if t.get("event") == "tool_completed")
    state["trace"] = state["trace"][:cutoff + 1]
    assert state["trace"][-1]["request"]["tool"] == "query_metric_baseline"
    assert state["trace"][-1]["result"]["status"] == "success"
    state["evidence"] = state["evidence"][:1]
    assert state["evidence"][0]["availability"] == "available"
    state["model_calls"], state["tool_calls"] = 1, 1
    state["seen_requests"] = state["seen_requests"][:1]
    state["decision"] = deepcopy(next(t["decision"] for t in reversed(state["trace"]) if t.get("event") == "model_decision"))
    state["notes"] = deepcopy(state["decision"]["notes"])
    state.update(status="running", stop_reason=None, pending_request=None)
    control = deepcopy(calls[1]["request"])
    config = local_investigation_config()
    assert control["model"] == config.model and control["max_tokens"] == 512
    assert control["temperature"] == 0 and control["response_format"] == {"type": "json_object"}
    prefix, block = control["messages"][0]["content"].split("\nPlanning input: ", 1)
    payload = json.loads(block)
    assert payload["remaining_tool_calls"] == 1 and len(payload["tool_evidence"]) == 1
    assert payload["tool_evidence"][0]["query_parameters"] == state["trace"][-1]["request"]["parameters"]
    assert payload["tool_evidence"][0]["items"][0]["mean"] == state["evidence"][0]["items"][0]["mean"]
    allowed = set(BaselineLookbackQuery.model_json_schema()["properties"])
    original = payload["tool_evidence"][0]["query_parameters"]
    filtered = {k: v for k, v in original.items() if k in allowed}
    removed = {k: v for k, v in original.items() if k not in allowed}
    assert set(removed) == {"service", "start", "end", "limit", "alert_at"}
    # Splice only this object; every other prompt character stays unchanged.
    needle = '"query_parameters": '
    assert block.count(needle) == 1
    begin = block.index(needle) + len(needle)
    decoded, length = json.JSONDecoder().raw_decode(block[begin:])
    assert decoded == original
    changed = block[:begin] + json.dumps(filtered, ensure_ascii=False) + block[begin + length:]
    expected = deepcopy(payload)
    expected["tool_evidence"][0]["query_parameters"] = filtered
    assert json.loads(changed) == expected
    experiment = deepcopy(control)
    experiment["messages"][0]["content"] = prefix + "\nPlanning input: " + changed
    return {"frozen_state": state, "control": control, "without_server_parameters": experiment,
            "removed_fields": removed, "remaining_tool_calls": 1,
            "variable_path": "tool_evidence[0].query_parameters", "source": str(source)}


def validate_proposal(decision: dict, state: dict) -> dict:
    """Offline use of original parameter models; never repair or execute a proposal."""
    result = {"action": decision["action"], "parameters_valid": None,
              "repeats_completed_request_exact": None, "repeats_completed_baseline_choice": None,
              "parameter_errors": [], "tool_executed": False}
    if decision["action"] == "finish":
        return result
    tool, args = decision["tool"], deepcopy(decision["parameters"])
    service = state["initial_alert"]["service"]
    at = datetime.fromisoformat(state["initial_alert"]["alert_at"])
    if tool == "query_metric_baseline":
        chosen = {k: args[k] for k in ("metric", "lookback_minutes") if k in args}
        previous = [t.get("requested_parameters") for t in state["trace"] if t.get("event") == "tool_started" and t.get("tool") == tool]
        result["repeats_completed_baseline_choice"] = chosen in previous
    try:
        if tool not in READ_TOOLS:
            raise ValueError("tool_not_allowed")
        if tool == "query_metric_baseline":
            params = baseline_from_lookback(args, service=service, alert_at=at).model_dump(mode="json")
            params["alert_at"] = at.isoformat()
        else:
            if args.get("service", service) != service:
                raise ValueError("invalid_tool_context")
            args["service"] = service
            schemas = {"query_metrics": MetricQuery, "query_dependency_metrics": DependencyQuery, "search_runbooks": RunbookQuery}
            schemas[tool].model_validate(args)
            params = args  # Original graph signatures precede default insertion.
        signature = json.dumps({"tool": tool, "parameters": params}, sort_keys=True, ensure_ascii=False)
        result.update(parameters_valid=True, repeats_completed_request_exact=signature in state["seen_requests"])
    except ValidationError as error:
        result.update(parameters_valid=False, parameter_errors=error.errors(
            include_input=False, include_url=False, include_context=False))
    except ValueError as error:
        result.update(parameters_valid=False, parameter_errors=[{"type": str(error)}])
    return result


async def run_experiment(output: Path, source: Path) -> dict:
    prepared = prepare_inputs(source)
    output.mkdir(parents=True, exist_ok=False)
    (output / "prepared.json").write_text(json.dumps(prepared, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    config = local_investigation_config()
    (output / "config.json").write_text(json.dumps(config.model_dump(mode="json", exclude={"api_key"}), indent=2) + "\n", encoding="utf-8")
    results = {}
    for name in ("control", "without_server_parameters"):
        folder = output / name
        folder.mkdir()
        body = prepared[name]
        (folder / "input.json").write_text(json.dumps(body, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        (folder / "prompt.txt").write_text(body["messages"][0]["content"], encoding="utf-8")
        transport = LocalRecordingTransport(folder / "http.json")
        result = {"schema_passed": False, "raw_output": None, "decision": None, "model_call": None,
                  "error_code": None, "tool_executed": False, "graph_continued": False}
        async with httpx.AsyncClient(transport=transport, trust_env=False) as client:
            try:
                response = await InferenceManager(LocalProbeProvider(config, client)).generate(
                    body["messages"][0]["content"], max_tokens=body["max_tokens"], output_model=InvestigationDecision)
                result.update(schema_passed=True, raw_output=response.text, decision=response.parsed,
                              model_call=response.record.model_dump(mode="json"))
                result["proposal_check"] = validate_proposal(response.parsed, prepared["frozen_state"])
            except InferenceError as error:
                result.update(error_code=error.code, raw_output=error.raw_output,
                              model_call=error.record.model_dump(mode="json") if error.record else None)
        assert len(transport.calls) == 1 and transport.calls[0]["request"] == body
        (folder / "result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        if result["raw_output"] is not None:
            (folder / "response.txt").write_text(result["raw_output"], encoding="utf-8")
        results[name] = result
    summary = {"kind": "frozen_second_round_two_single_local_calls", "order": list(results),
               "real_local_generation_attempts": 2, "remote_model_calls": 0, "tool_executions": 0,
               "graph_continuations": 0, "diagnosis_generated": False, "provider_fee_usd": 0,
               "semantic_review": "pending_separate_saved_output_inspection", "results": results}
    (output / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=Path("reports/a9-planning-evidence/run-001"))
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = asyncio.run(run_experiment(args.output, args.source))
    print(json.dumps({name: {"schema_passed": r["schema_passed"], "error_code": r["error_code"]}
                      for name, r in result["results"].items()}))


if __name__ == "__main__":
    main()
