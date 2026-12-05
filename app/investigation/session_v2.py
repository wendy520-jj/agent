"""Opt-in A11 v2 session; supplied manager only, no credentials/network setup."""
import asyncio
from time import perf_counter

from app.investigation.correcting_session import BudgetedManager, SharedBudget
from app.investigation.graph import GraphLimits
from app.investigation.graph_v2 import InvestigationGraphV2
from app.investigation.report_v2 import generate_report_v2


TOOL_CAP = 3
CALL_CAP = 6  # Four normal plans (3 tools + finish), one correction, one report.


class BudgetedManagerV2(BudgetedManager):
    def __init__(self, manager, budget, *, clock=perf_counter, graph_seconds=60, total_seconds=110):
        # Same admission/debit/cancellation implementation as v1. Only the
        # explicitly versioned cap grows from5 to6; do not mutate a live budget.
        if (manager.config.retries != 0 or not 1 <= budget.call_cap <= CALL_CAP
                or not 0 < budget.cny_cap <= 1
                or manager.config.attempt_timeout > manager.config.total_timeout
                or graph_seconds + manager.config.total_timeout > total_seconds):
            raise ValueError("Invalid v2 calls/money/time configuration")
        self.manager, self.budget, self.clock = manager, budget, clock
        self.config, self.provider = manager.config, manager.provider
        start = clock()
        self.graph_deadline, self.deadline = start + graph_seconds, start + total_seconds
        self.reporting = self.correcting = False


async def run_v2(manager, registry, alert, retriever, *, arm="dynamic", budget=None,
                 checkpoint=None, task_id="a11-v2", clock=perf_counter):
    if (arm not in {"dynamic", "fixed"} or manager.config.model != "deepseek-flash"
            or manager.config.retries != 0 or not manager.config.json_output
            or manager.config.thinking_mode != "disabled" or manager.config.max_output_tokens_limit != 2048
            or manager.config.attempt_timeout != 40 or manager.config.total_timeout != 45
            or manager.config.concurrency != 1):
        raise ValueError("Invalid frozen v2 session configuration")
    ledger = budget if budget is not None else SharedBudget(call_cap=CALL_CAP)
    if ledger.call_cap != CALL_CAP or ledger.cny_cap != 1:
        raise ValueError("Paired runs require identical6-call/1CNY per-task caps")
    bounded = BudgetedManagerV2(manager, ledger, clock=clock)
    graph = InvestigationGraphV2(bounded, registry, GraphLimits(max_model_calls=5,
        max_tool_calls=TOOL_CAP, timeout_seconds=60), history_lookback=True,
        report_contract=True, format_correction=bounded if arm == "dynamic" else None)
    graph.structured_planning = True
    state, report = None, None
    try:
        async with asyncio.timeout(110):
            if arm == "dynamic":
                state = await graph.run(alert, task_id=task_id, checkpoint=checkpoint)
            else:
                from app.investigation.graph import InvestigationContext
                from types import SimpleNamespace
                state = {"initial_alert": alert.model_dump(mode="json"), "evidence": [], "trace": [],
                    "model_calls": 0, "tool_calls": 0, "seen_requests": [], "decision": None,
                    "pending_request": None, "status": "running", "stop_reason": None, "notes": []}
                # Frozen policy, no hidden case label or answer access. Errors
                # count as tools; continue with another read channel, then KB.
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
                report = await generate_report_v2(bounded, state, retriever, task_id)
    except TimeoutError:
        return {"state": state, "report": report, "budget": ledger, "error_code": "session_timeout"}
    return {"state": state, "report": report, "budget": ledger,
            "diagnosis_passed": False, "semantic_status": "needs_independent_review"}
