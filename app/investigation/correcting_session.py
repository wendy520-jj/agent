"""Explicit opt-in graph + report path, with one shared fail-closed ledger.

This module never loads credentials, creates HTTP clients, or enables paid runs.
The caller supplies its configured InferenceManager and recording transport.
"""
import asyncio
from dataclasses import dataclass, field
from decimal import Decimal
import json
from time import perf_counter

from app.inference.manager import InferenceError
from app.investigation.format_correction import CorrectionBudget, CorrectionStopped, correction_prompt
from app.investigation.graph import GraphLimits, InvestigationGraph
from app.investigation.report import generate_report


REPORT_RESERVE = Decimal('.147456')  # 65536 input * 2 + 2048 output * 8 / 1M CNY.


@dataclass
class SharedBudget:
    call_cap: int = 5
    cny_cap: Decimal = Decimal(1)
    records: list = field(default_factory=list)
    reserved_cny: Decimal = Decimal(0)


class BudgetedManager:
    def __init__(self, manager, budget, *, clock=perf_counter, graph_seconds=60, total_seconds=110):
        if manager.config.retries != 0:
            raise ValueError('Explicit correction requires zero retries')
        if (not 1 <= budget.call_cap <= 5 or not Decimal(0) < budget.cny_cap <= Decimal(1)
                or manager.config.attempt_timeout > manager.config.total_timeout
                or graph_seconds + manager.config.total_timeout > total_seconds):
            raise ValueError('Invalid bounded calls/money/time configuration')
        self.manager, self.budget, self.clock = manager, budget, clock
        self.config, self.provider = manager.config, manager.provider
        start = clock()
        self.graph_deadline, self.deadline = start + graph_seconds, start + total_seconds
        self.reporting = False
        self.correcting = False

    def check_request(self, prompt, *, correction=False, max_tokens=512, evidence=None):
        if correction:
            prompt = correction_prompt(prompt, evidence=evidence)
        upper = len(json.dumps([{'role': 'user', 'content': prompt}], ensure_ascii=False).encode()) + 16384
        reserve = (Decimal(upper) * 2 + Decimal(max_tokens) * 8) / 1000000
        future = 0 if self.reporting else 1
        if upper > 65536 or len(prompt) > 16000:
            raise CorrectionStopped('input_reservation_exceeded')
        if len(self.budget.records) + 1 + future > self.budget.call_cap:
            raise CorrectionStopped('shared_call_budget_insufficient')
        if self.budget.reserved_cny + reserve + future * REPORT_RESERVE > self.budget.cny_cap:
            raise CorrectionStopped('shared_money_budget_insufficient')
        self.request_timeout()
        return reserve, upper

    def request_timeout(self):
        now = self.clock()
        task_remaining = self.deadline - now
        if self.reporting:
            # Keep the report's full reserved Manager window.
            if task_remaining < self.config.total_timeout:
                raise CorrectionStopped('shared_time_budget_insufficient')
            return self.config.total_timeout
        timeout = min(self.config.total_timeout, self.graph_deadline - now,
                      task_remaining - self.config.total_timeout)
        if timeout <= 0:
            raise CorrectionStopped('shared_time_budget_insufficient')
        return timeout

    def correction_budget(self):
        return CorrectionBudget(self.budget.call_cap, len(self.budget.records),
                                self.budget.cny_cap - self.budget.reserved_cny)

    async def generate(self, prompt, max_tokens=256, output_model=None, task_id=None):
        try:
            reserve, upper = self.check_request(prompt, max_tokens=max_tokens)
            timeout = self.request_timeout()  # Recompute after prompt checks; no fresh deadline.
            request_deadline = min(self.clock() + timeout, self.deadline,
                                   self.deadline if self.reporting else self.graph_deadline,
                                   self.deadline if self.reporting else self.deadline - self.config.total_timeout)
        except CorrectionStopped as error:
            raise InferenceError(str(error)) from error
        row = {'index': len(self.budget.records) + 1,
               'phase': 'report' if self.reporting else 'correction' if self.correcting else 'planning',
               'prompt': prompt, 'max_tokens': max_tokens, 'input_upper': upper,
               'reserved_cny': str(reserve), 'status': 'started', 'raw_output': None,
               'effective_timeout_seconds': timeout, 'usage_complete': False}
        # No await between admission and debit. Failed/unknown usage keeps reserve.
        self.budget.records.append(row)
        self.budget.reserved_cny += reserve
        try:
            # Covers semaphore queue + request, without changing shared config.
            # Existing attempt/Manager/graph/session deadlines remain upper bounds.
            async with asyncio.timeout(max(0, request_deadline - self.clock())):
                result = await self.manager.generate(prompt, max_tokens=max_tokens,
                                                    output_model=output_model, task_id=task_id)
        except TimeoutError as error:
            row.update(status='cancelled', error_code='shared_call_timeout', cancel_requested=True)
            # Provider may already have billed; keep count and full reservation.
            raise InferenceError('shared_call_timeout') from error
        except asyncio.CancelledError:
            row.update(status='cancelled', error_code='cancelled', cancel_requested=True)
            raise
        except BaseException as error:
            row.update(status='failed', error_code=getattr(error, 'code', type(error).__name__),
                       raw_output=getattr(error, 'raw_output', None),
                       model_call=error.record.model_dump() if getattr(error, 'record', None) else None)
            raise
        row.update(status='succeeded', raw_output=result.text, model_call=result.record.model_dump(),
                   usage_complete=result.record.usage_complete)
        return result


async def run_investigation(manager, registry, alert, retriever, *, enable_format_correction=False,
                            budget=None, checkpoint=None, task_id='explicit-investigation', clock=perf_counter):
    """Runs real graph/tools/report with supplied manager; default does not correct.

    SharedBudget is single-session/single-task state, not a new paid authorization.
    A paid caller must ALSO enforce its approved cumulative transport ledger.
    """
    if (manager.config.model != 'deepseek-flash' or not manager.config.json_output
            or manager.config.thinking_mode != 'disabled' or manager.config.max_output_tokens_limit < 2048):
        raise ValueError('Session requires the frozen Flash JSON/non-thinking report configuration')
    ledger = budget if budget is not None else SharedBudget(call_cap=5 if enable_format_correction else 4)
    bounded = BudgetedManager(manager, ledger, clock=clock)
    graph = InvestigationGraph(bounded, registry,
        GraphLimits(max_model_calls=4 if enable_format_correction else 3, max_tool_calls=2, timeout_seconds=60),
        history_lookback=True, report_contract=True,
        format_correction=bounded if enable_format_correction else None)
    graph.structured_planning = True
    state, report = None, None
    try:
        async with asyncio.timeout(110):
            state = await graph.run(alert, task_id=task_id, checkpoint=checkpoint)
            if state['status'] == 'needs_review':
                bounded.reporting = True
                report = await generate_report(bounded, state, retriever, task_id,
                                               require_health_support=True, require_handoff=True)
    except TimeoutError:
        return {'state': state, 'report': report, 'budget': ledger, 'error_code': 'session_timeout',
                'diagnosis_passed': False}
    return {'state': state, 'report': report, 'budget': ledger,
            'diagnosis_passed': bool(report and (report.get('checks') or {}).get('overall_passed'))}
