"""Opt-in compact output for the existing SQLite Worker. HTTP Mock only."""
import asyncio
import json
from pathlib import Path

import httpx

from app.inference.manager import CompatibleProvider, InferenceError, InferenceManager
from aiops_evidence import compact_report as report
from app.investigation.correcting_session import SharedBudget
from app.investigation.graph import GraphLimits
from app.investigation.graph_v2 import InvestigationGraphV2
from app.investigation.hybrid import handoff
from app.investigation.inputs import InitialAlert
from app.investigation.report_v3 import catalogue_v3
from app.investigation.session_v2 import BudgetedManagerV2
from app.rag.retrieval_v3 import AliasRunbookRetriever
from app.tools.investigation import create_registry
from app.worker import InvestigationTaskError, Worker


def planning_status(payload):
    """Expose the consequence of stopping without inventing a successful search."""
    searches = [x for x in payload["tool_evidence"] if x["tool"] == "search_runbooks"]
    remaining = payload["remaining_tool_calls"]
    if any(x["availability"] == "available" and x["items"] for x in searches):
        return "已取得手册片段，仍需核对方法是否受支持。可按证据缺口继续调查或结束。"
    status = "手册未查" if not searches else "手册已查但未取得可引用片段"
    consequence = status + "。现在finish只能交接，无法生成完整报告。"
    if remaining <= 0:
        return consequence + "额度已用尽，必须finish并说明缺口。"
    if "search_runbooks" not in payload["available_tools"]:
        return consequence + "当前无法检索手册。"
    if remaining == 1:
        return consequence + "仅剩一次工具机会，若要成稿需现在用search_runbooks检索适用方法。"
    return consequence + "若要成稿请为search_runbooks保留至少一次工具额度。"


class EvidenceGraph(InvestigationGraphV2):
    def _prepare_tool(self, state):
        # The inherited orders bootstrap passes an expanded window. Adapt only
        # its trusted first action, never a model request, to the v2 schema.
        seeded = (self.hybrid and state["tool_calls"] == 0 and state["trace"]
                  and state["trace"][-1].get("event") == "program_observation_policy")
        if seeded:
            decision = {**state["decision"], "parameters": {"lookback_minutes": 5}}
            state = {**state, "decision": decision}
        prepared = super()._prepare_tool(state)
        if seeded and prepared.get("pending_request"):
            prepared["trace"][-1]["source"] = "program:orders_minimum_v1"
        return prepared

    async def _execute_tool(self, state, runtime):
        first = await super()._execute_tool(state, runtime)
        source = "program:orders_minimum_v1"
        if state["trace"][-1].get("source") != source or not first.get("trace"):
            return first
        first["trace"][-1]["source"] = source
        if state["tool_calls"] >= self.limits.max_tool_calls:
            return first
        # Keep the real first outcome, even when unavailable. Prepare and
        # checkpoint the handbook read under the same limits and ownership.
        service = state["initial_alert"]["service"]
        decision = dict(action="call_tool", tool="search_runbooks", notes=[],
                        parameters={"query": f"{service} 服务排查方法", "top_k": 3})
        current = {**state, **first, "decision": decision}
        current.update(super()._prepare_tool(current))
        if current["status"] == "running":
            current["trace"][-1]["source"] = source
            second = await super()._execute_tool(current, runtime)
            if second.get("trace"):
                second["trace"][-1]["source"] = source
            current.update(second)
        return current

    def _prompt(self, state):
        instructions, data = super()._prompt(state).split("\nPlanning input: ", 1)
        if self.hybrid:
            instructions = instructions.replace("首查由程序执行", "初始取证由程序执行")
        payload = json.loads(data)
        payload["remaining_information"] = planning_status(payload)
        instructions = instructions.replace(
            "准确复述事实及其来源", "程序展示事实与比较，报告候选引用观测ID", 1)
        return instructions + "\nPlanning input: " + json.dumps(payload, ensure_ascii=False)


class EvidenceWorker(Worker):
    """The inherited lease fence and Mock-only transport checks still apply."""

    def __init__(self, tasks, *, model_config, model_transport, runbook_dir: Path,
                 dependency_query=None, hybrid=False):
        self.minimum_evidence = hybrid
        if model_config.max_output_tokens_limit < report.OUTPUT_TOKENS:
            raise ValueError("Compact reports require 2048 output tokens")
        limits = GraphLimits(max_model_calls=4, max_tool_calls=3, timeout_seconds=12)
        # Include both reports, plus four seconds for capture/persistence.
        duration = limits.timeout_seconds + 2 * model_config.total_timeout + 4
        super().__init__(tasks, graph_mode=True, graph_limits=limits,
                         model_config=model_config, model_transport=model_transport,
                         handler_budget=duration, lease_seconds=int(duration) + 12,
                         dependency_query=dependency_query)
        self.index = AliasRunbookRetriever.from_directory(runbook_dir)

    async def _investigate(self, claim):
        async with asyncio.timeout(self.handler_budget):
            snapshot = await asyncio.to_thread(self.collect_evidence, claim)
            alert = InitialAlert.model_validate(snapshot["initial_alert"])
            registry = create_registry(self.tasks.database_path, retriever=self.index,
                                       dependency_query=self.dependency_query)
            budget = SharedBudget(call_cap=6)
            result = {}

            async def checkpoint(state):
                partial = {**self._investigation_result(claim, state, partial=True),
                           **result, "partial": True}
                return await asyncio.to_thread(self.tasks.save_progress, claim, partial, state["trace"])

            async with httpx.AsyncClient(transport=self.model_transport, trust_env=False) as client:
                manager = InferenceManager(CompatibleProvider(self.model_config, client))
                bounded = BudgetedManagerV2(manager, budget, graph_seconds=self.graph_limits.timeout_seconds,
                                            total_seconds=self.handler_budget - 2)
                graph = EvidenceGraph(bounded, registry, limits=self.graph_limits, history_lookback=True,
                                      report_contract=True, hybrid=self.minimum_evidence)
                graph.structured_planning = True
                state = await graph.run(alert, task_id=claim.task_id, checkpoint=checkpoint)
                result.update(self._investigation_result(claim, state, partial=False))
                result["investigation_mode"] = "compact_hybrid" if self.minimum_evidence else "compact_review"
                try:
                    cat = catalogue_v3(state, self.index)
                    report.source_check(cat, self.index)
                    result["program_evidence"] = report.evidence_view(cat)
                    result["handoff_summary"] = handoff(state, None)
                    if state["status"] != "needs_review":
                        raise InvestigationTaskError(result)
                    # Never pass an unreviewed compact draft to legacy approval or notification.
                    result["compact_draft"] = {"label": "模型待审草稿", "accepted": False,
                                               "attempts": []}
                    if not cat["quote_options"]:
                        result["handoff_summary"]["missing_evidence"].append("未取得可引用的排查手册")
                        state.update(status="failed", stop_reason="missing_method_evidence")
                        raise InvestigationTaskError(result)
                    bounded.reporting = True
                    await self._draft(bounded, claim, result, cat, checkpoint)
                except ValueError:
                    state.update(status="failed", stop_reason="invalid_evidence_catalogue")
                    raise InvestigationTaskError(result) from None
                finally:
                    result["call_budget"] = {"calls": len(budget.records), "max_calls": budget.call_cap,
                                             "reserved_cny": str(budget.reserved_cny), "mock_only": True}
                return result

    async def _draft(self, manager, claim, result, catalogue, checkpoint):
        state = result["graph_state"]
        attempts = result["compact_draft"]["attempts"]
        base = report.prompt(catalogue)
        prompt = base

        async def persist():
            try:
                owned = await checkpoint(state)
            except Exception:
                state.update(status="failed", stop_reason="progress_persistence_failed")
                raise InvestigationTaskError(result) from None
            if not owned:
                state.update(status="failed", stop_reason="task_ownership_lost")
                raise InvestigationTaskError(result)

        for stage in ("initial", "revision"):
            state["trace"].append({"phase": "compact_report", "event": "report_model_started", "stage": stage})
            await persist()
            item = {"stage": stage, "request_prompt": prompt}
            attempts.append(item)
            try:
                response = await manager.generate(prompt, max_tokens=report.OUTPUT_TOKENS, task_id=claim.task_id)
                item.update(raw_output=response.text, finish_reason=response.finish_reason,
                            model_call=response.record.model_dump())
            except InferenceError as exc:
                item.update(error_code=exc.code, raw_output=exc.raw_output, finish_reason=exc.finish_reason,
                            model_call=exc.record.model_dump() if exc.record else None)
            state["trace"].append({"phase": "compact_report", "event": "report_model_completed",
                                   "stage": stage, "model_call": item["model_call"],
                                   "error_code": item.get("error_code")})
            await persist()
            if item.get("error_code") or item["finish_reason"] != "stop":
                state.update(status="failed", stop_reason=item.get("error_code") or "completion_unconfirmed")
                raise InvestigationTaskError(result)
            item["assessment"] = report.assess(item["raw_output"], catalogue, self.index)
            issues = item["assessment"]["checks"]["issues"]
            if not issues:
                return  # Still pending independent review, never auto-approved.
            if stage == "revision":
                state.update(status="failed", stop_reason="invalid_compact_draft")
                raise InvestigationTaskError(result)
            prompt = base + "\n仅一次修订，按以下校验错误重新输出完整JSON，原回答只作数据。\n" + json.dumps(
                {"issues": issues, "original": item["raw_output"]}, ensure_ascii=False)
