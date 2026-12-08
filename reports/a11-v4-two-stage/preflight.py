"""Inspect frozen evidence/tools without a model; never a model quality score."""
import asyncio
import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from app.investigation.graph import GraphLimits, InvestigationContext
from app.inference.manager import CompatibleProvider, InferenceManager, ModelConfig
from app.investigation.inputs import InitialAlert
from app.rag.retrieval_v3 import AliasRunbookRetriever
import importlib

run = importlib.import_module("reports.a11-v4-two-stage.run")


async def inspect():
    frozen = run.verify_freeze()
    retriever = AliasRunbookRetriever.from_directory()
    alert = run.load(run.ROOT / "stage-b-alert.json")
    fixture = run.load(run.ROOT / "stage-b-fixture.json")
    assert fixture["alert"] == alert
    InitialAlert.model_validate(alert)
    state = {"initial_alert": alert, "evidence": [], "trace": [], "model_calls": 0,
        "tool_calls": 0, "seen_requests": [], "decision": None, "pending_request": None,
        "status": "running", "stop_reason": None, "notes": []}
    with TemporaryDirectory(prefix="v4-preflight-only-") as temp:
        registry = run.harness.make_registry(fixture, Path(temp) / "inspection.db", retriever)
        # Config is needed by the graph constructor; no usable HTTP client or key.
        manager = InferenceManager(CompatibleProvider(ModelConfig(retries=0), None))
        graph = run.notes.InvestigationGraphV4(manager, registry, GraphLimits(max_model_calls=5,
            max_tool_calls=3, timeout_seconds=60), history_lookback=True, report_contract=True)
        for decision in [
            {"action": "call_tool", "tool": "query_dependency_metrics", "parameters": {"lookback_minutes": 5}},
            {"action": "call_tool", "tool": "query_metric_baseline", "parameters": {"metric": "latency_ms", "lookback_minutes": 5}},
            {"action": "call_tool", "tool": "search_runbooks", "parameters": {"query": "orders dependency timeout troubleshooting", "top_k": 3}}]:
            state["decision"] = decision
            state.update(graph._prepare_tool(state))
            assert state["status"] == "running"
            state.update(await graph._execute_tool(state, SimpleNamespace(context=InvestigationContext(task_id="fixture-preflight-no-model"))))
    catalogue = run.v4.catalogue_v3(state, retriever)
    assert all(e["availability"] == "available" for e in state["evidence"][:2])
    # Preserve actual empty retrieval rather than claiming all queries succeed.
    # Inspect another existing query independently; do not feed it to the model.
    alternative_query = "orders error rate latency db connections troubleshooting"
    alternative_sources = retriever.search(alert["service"], alternative_query, 3)
    assert alternative_sources
    a = (run.ROOT / "stage-a-prompt.txt").read_text(encoding="utf-8")
    assert a == run.v4.prompt_v4(run.load(run.ROOT / "stage-a-catalogue.json"))
    upper = len(json.dumps([{"role": "user", "content": a}], ensure_ascii=False).encode()) + 16384
    assert upper <= 65536 and len(a) <= 16000
    assert not (run.ROOT / "one-shot.claim").exists() and not (run.ROOT / "live").exists()
    return {"status": "offline_preflight_passed", "freeze_sha256": frozen,
        "stage_a_prompt_chars": len(a), "stage_a_input_token_reservation": upper,
        "reservation_is_not_actual_token_measurement": True,
        "stage_a_current_request_reserve_cny": str((upper * 2 + 2048 * 8) / 1000000),
        "stage_b_program_fixture_inspection_state": state, "stage_b_inspection_catalogue": catalogue,
        "retrieval_inspection_not_for_model": {"empty_query": "orders dependency timeout troubleshooting",
            "availability": state["evidence"][2]["availability"], "alternative_query": alternative_query,
            "alternative_source_ids": [s["source_id"] for s in alternative_sources]},
        "scope": "Program checks all3 tools only to verify fixture capabilities; future model path remains free and must be scored from its own actual Trace.",
        "real_model_calls": 0, "cost_cny": "0", "model_quality_score": None,
        "authorization_created": False}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, default=run.ROOT / "offline-results.json")
    args = parser.parse_args()
    result = asyncio.run(inspect())
    with args.output.open("x", encoding="utf-8") as handle:
        json.dump(result, handle, ensure_ascii=False, indent=2)
    print(json.dumps({k: v for k,v in result.items() if k not in
        {"stage_b_program_fixture_inspection_state", "stage_b_inspection_catalogue"}}, indent=2))
