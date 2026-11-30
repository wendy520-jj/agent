import asyncio
import json
from pathlib import Path

import httpx

from app.inference.constraints import constrained_response, local_response_schema
from app.inference.local_probe import LocalProbeProvider
from app.inference.local_investigation import local_investigation_config
from app.inference.manager import CompatibleProvider, InferenceManager
from app.investigation.graph import InvestigationGraph, GraphLimits
from app.investigation.graph import InvestigationContext
from langsmith import tracing_context
from app.rag.retrieval import RunbookRetriever
from app.tools.investigation import create_registry
from copy import deepcopy
from app.investigation.report import evidence_catalogue, local_report_prompt
from app.investigation.report import DiagnosisDraft, ReportFact
from app.investigation.generation import report_generation_schema
from app.investigation.generation import generation_contract_issues


def frozen():
    return json.loads(Path("reports/a9-second-plan-ab/frozen-state.json").read_text(encoding="utf-8"))


def test_compact_report_keeps_exact_values_ids_and_original_catalogue():
    catalogue = evidence_catalogue(frozen())
    before = deepcopy(catalogue)
    prompt = local_report_prompt(catalogue)
    view = json.loads(prompt.split("\nDiagnosis evidence: ")[1])
    assert [(f["evidence_id"], f["value"], f["unit"]) for f in view["facts"]] == [
        (f["evidence_id"], f["value"], f["unit"]) for f in catalogue["facts"]]
    assert catalogue == before


def test_fact_generation_couples_only_real_id_value_unit_and_keeps_validator():
    catalogue = evidence_catalogue(frozen())
    original = DiagnosisDraft.model_json_schema()
    before = deepcopy(original)
    schema = report_generation_schema(catalogue, original)
    facts = [x["const"] for x in schema["$defs"]["ReportFact"]["anyOf"]]
    assert facts == [{k: f[k] for k in ("evidence_id", "value", "unit")} for f in catalogue["facts"]]
    for fact in facts:
        ReportFact.model_validate(fact)
    assert original == before
    branches = schema["$defs"]["ReportConclusion"]["anyOf"]
    assert branches[0]["properties"]["evidence_ids"]["minItems"] == 1
    assert "statement" in branches[0]["properties"]
    assert "尚缺dependency_latency_ms观测" in branches[0]["properties"]["gaps"]["items"]["enum"]
    catalogue["facts"].append({"evidence_id": "tool:1:0", "value": 10, "unit": "ms",
        "metric": "dependency_latency_ms", "kind": "measurement"})
    partial = report_generation_schema(catalogue, original)
    gaps = partial["$defs"]["ReportConclusion"]["anyOf"][0]["properties"]["gaps"]["items"]["enum"]
    assert "尚缺dependency_latency_ms观测" not in gaps
    assert "尚缺dependency_timeout_count观测" in gaps


def test_actual_handbook_schema_requires_method_candidate_and_real_source_ids():
    catalogue = evidence_catalogue(frozen())
    catalogue["runbooks"] = RunbookRetriever.from_directory().search("orders", "订单排查", 3)
    assert catalogue["runbooks"]
    schema = report_generation_schema(catalogue, DiagnosisDraft.model_json_schema())
    prefix = schema["properties"]["conclusions"]["prefixItems"]
    assert "items" not in schema["properties"]["conclusions"]
    assert schema["properties"]["conclusions"]["maxItems"] == 2
    assert [b["properties"]["kind"]["const"] for b in prefix] == ["method", "candidate"]
    assert prefix[0]["properties"]["citations"]["minItems"] == 1
    assert "尚未完成根因确认" not in prefix[1]["properties"]["gaps"]["items"]["enum"]
    assert schema["$defs"]["Citation"]["properties"]["source_id"]["enum"] == [r["source_id"] for r in catalogue["runbooks"]]


def test_saved_runtime_tuple_mismatch_is_rejected_without_rewriting():
    path = Path("reports/a9-qwen-structured-rounds/round-10/case/diagnosis.json")
    saved = json.loads(path.read_text(encoding="utf-8"))
    body = DiagnosisDraft.model_validate_json(saved["raw_output"]).model_dump()
    before = deepcopy(body)
    schema = report_generation_schema(saved["catalogue"], DiagnosisDraft.model_json_schema())
    assert "conclusion_role_mismatch:1" in generation_contract_issues(body, schema)
    assert body == before


def test_saved_wrong_source_text_pair_and_duplicate_ids_stay_rejected():
    saved = json.loads(Path("reports/a9-qwen-structured-rounds/round-12/case/diagnosis.json").read_text(encoding="utf-8"))
    body = DiagnosisDraft.model_validate_json(saved["raw_output"]).model_dump()
    before = deepcopy(body)
    schema = report_generation_schema(saved["catalogue"], DiagnosisDraft.model_json_schema())
    issues = generation_contract_issues(body, schema)
    assert "conclusion_id_mismatch:1" in issues
    assert "citation_slot_mismatch:1" in issues
    assert body == before
    for slot in schema["properties"]["conclusions"]["prefixItems"]:
        for option in slot["properties"]["citations"]["items"]["anyOf"]:
            pair = option["const"]
            source = next(r for r in saved["catalogue"]["runbooks"] if r["source_id"] == pair["source_id"])
            assert pair["quote"] in source["text"]


def test_ignoring_generation_schema_still_rejects_duplicate_at_execution(tmp_path):
    async def run():
        response = {"model": local_investigation_config().model, "choices": [{"finish_reason": "stop", "message": {
            "content": json.dumps({"action": "call_tool", "tool": "query_metric_baseline",
                "parameters": {"metric": "error_rate", "lookback_minutes": 10}, "notes": []})}}]}
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200, json=response))) as client:
            graph = InvestigationGraph(InferenceManager(LocalProbeProvider(local_investigation_config(), client)),
                create_registry(tmp_path / "unused.sqlite3"), limits=GraphLimits(max_tool_calls=2), history_lookback=True)
            graph.structured_planning = True
            state = frozen()
            with tracing_context(enabled=False):
                result = await graph.compiled.ainvoke(state, context=InvestigationContext(), config={"recursion_limit": 18})
            assert result["stop_reason"] == "repeated_tool_request"
            assert result["tool_calls"] == 1 and len(result["evidence"]) == 1
    asyncio.run(run())


def test_dynamic_schema_removes_completed_baseline_and_forces_finish_only_at_zero(tmp_path):
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: None)) as client:
            graph = InvestigationGraph(InferenceManager(LocalProbeProvider(local_investigation_config(), client)),
                create_registry(tmp_path / "unused.sqlite3"), limits=GraphLimits(max_tool_calls=2), history_lookback=True)
            state = frozen()
            schema = graph._decision_schema(state)
            branch = next(b for b in schema["anyOf"] if b["properties"].get("tool", {}).get("const") == "query_metric_baseline")
            combinations = branch["properties"]["parameters"]["anyOf"]
            assert len(combinations) == 14
            assert not any(c["properties"]["metric"]["const"] == "error_rate" and c["properties"]["lookback_minutes"]["const"] == 10 for c in combinations)
            for c in combinations:
                params = {k: v["const"] for k, v in c["properties"].items()}
                assert graph._prepare_tool({**state, "decision": {"tool": "query_metric_baseline", "parameters": params}}).get("pending_request")
            assert schema["anyOf"][0]["properties"]["action"]["const"] == "finish"
            search = next(b for b in schema["anyOf"] if b["properties"].get("tool", {}).get("const") == "search_runbooks")
            options = search["properties"]["parameters"]["anyOf"]
            assert len(options) == 3
            candidate = graph._prepare_tool({**state, "decision": {"tool": "search_runbooks", "parameters": options[0]["const"]}})
            updated = {**state, **candidate}
            updated["tool_calls"] = 1
            filtered = graph._decision_schema(updated)
            search2 = next(b for b in filtered["anyOf"] if b["properties"].get("tool", {}).get("const") == "search_runbooks")
            assert len(search2["properties"]["parameters"]["anyOf"]) == 2
            state["tool_calls"] = 2
            assert graph._decision_schema(state)["properties"]["action"]["const"] == "finish"
            assert "anyOf" not in graph._decision_schema(state)
    asyncio.run(run())


def test_context_isolation_and_remote_format_unchanged():
    async def run():
        async with httpx.AsyncClient() as client:
            local = LocalProbeProvider(local_investigation_config(), client)
            remote = CompatibleProvider(local_investigation_config(), client)
            async def task(value):
                with constrained_response({"const": value}):
                    await asyncio.sleep(0)
                    assert local.response_format()["json_schema"]["schema"] == {"const": value}
                    assert remote.response_format() == {"type": "json_object"}
            await asyncio.gather(task(1), task(2))
            assert local_response_schema.get() is None
            assert local.response_format() == {"type": "json_object"}
            try:
                with constrained_response({"type": "object"}):
                    raise ValueError("test")
            except ValueError:
                pass
            assert local_response_schema.get() is None
    asyncio.run(run())
