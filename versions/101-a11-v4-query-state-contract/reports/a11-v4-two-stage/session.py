"""Explicit A11 v4 investigation entrypoint. No credentials or live launcher.

The v2 session is retained for historical replay. Same budget manager, 3 tools,
4 ordinary plans + at most 1 planning correction + 1 report, no report repair.
"""
import asyncio
from time import perf_counter
from types import SimpleNamespace

from app.investigation.correcting_session import SharedBudget
from app.investigation.graph import GraphLimits, InvestigationContext
import importlib
_notes = importlib.import_module("reports.a11-v4-minimal.notes")
_report = importlib.import_module("reports.a11-v4-two-stage.query_contract")
InvestigationGraphV4 = _notes.InvestigationGraphV4
NotesBudgetedManager = _notes.NotesBudgetedManager
generate_report_v4 = _report.generate_report_v4
from app.investigation.session_v2 import CALL_CAP, TOOL_CAP
from app.rag.retrieval_v3 import AliasRunbookRetriever


async def run_v4(manager, registry, alert, retriever, *, arm="dynamic", budget=None,
                 checkpoint=None, task_id="a11-v4", clock=perf_counter):
    if (arm not in {"dynamic", "fixed"} or not isinstance(retriever, AliasRunbookRetriever)
            or manager.config.model != "deepseek-flash" or manager.config.retries != 0
            or not manager.config.json_output or manager.config.thinking_mode != "disabled"
            or manager.config.max_output_tokens_limit != 2048 or manager.config.attempt_timeout != 40
            or manager.config.total_timeout != 45 or manager.config.concurrency != 1):
        raise ValueError("Invalid frozen v4 session configuration")
    ledger = budget if budget is not None else SharedBudget(call_cap=CALL_CAP)
    if ledger.call_cap != CALL_CAP or ledger.cny_cap != 1:
        raise ValueError("Paired runs require identical6-call/1CNY per-task caps")
    bounded = NotesBudgetedManager(manager, ledger, clock=clock)
    graph = InvestigationGraphV4(bounded, registry, GraphLimits(max_model_calls=5,
        max_tool_calls=TOOL_CAP, timeout_seconds=60), history_lookback=True,
        report_contract=True, format_correction=bounded if arm == "dynamic" else None)
    graph.structured_planning = True
    state, report = None, None
    try:
        async with asyncio.timeout(110):
            if arm == "dynamic":
                state = await graph.run(alert, task_id=task_id, checkpoint=checkpoint)
            else:
                state = {"initial_alert": alert.model_dump(mode="json"), "evidence": [], "trace": [],
                    "model_calls": 0, "tool_calls": 0, "seen_requests": [], "decision": None,
                    "pending_request": None, "status": "running", "stop_reason": None, "notes": []}
                decisions = [
                    {"action": "call_tool", "tool": "query_dependency_metrics", "parameters": {"lookback_minutes": 5}},
                    {"action": "call_tool", "tool": "query_metric_baseline", "parameters": {"metric": "latency_ms", "lookback_minutes": 5}},
                    {"action": "call_tool", "tool": "search_runbooks", "parameters": {"query": alert.service + " 服务排查方法", "top_k": 3}}]
                async with asyncio.timeout(60):
                    for decision in decisions:
                        state["decision"] = decision
                        state["trace"].append({"event": "fixed_decision", "decision": decision, "not_model_choice": True})
                        state.update(graph._prepare_tool(state))
                        if state["status"] != "running":
                            break
                        state.update(await graph._execute_tool(state, SimpleNamespace(context=InvestigationContext(
                            task_id=task_id, checkpoint=checkpoint))))
                        if checkpoint and not await checkpoint(state):
                            state.update(status="failed", stop_reason="task_ownership_lost")
                            break
                if state["status"] == "running":
                    state.update(status="needs_review", stop_reason="fixed_workflow_finished")
            if state and state["status"] == "needs_review":
                bounded.reporting = True
                report = await generate_report_v4(bounded, state, retriever, task_id)
    except TimeoutError:
        return {"state": state, "report": report, "budget": ledger, "error_code": "session_timeout", "planning_notes_view": _notes.presentation(state)}
    return {"state": state, "report": report, "budget": ledger,
            "diagnosis_passed": False, "semantic_status": "needs_independent_review", "planning_notes_view": _notes.presentation(state)}
