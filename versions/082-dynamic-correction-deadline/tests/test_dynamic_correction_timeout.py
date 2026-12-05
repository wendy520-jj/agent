"""Real asyncio cancellation with HTTP Mock; no network/model calls."""
import asyncio
from decimal import Decimal
import json
from pathlib import Path

import httpx
import pytest

from app.inference.manager import CompatibleProvider, InferenceError, InferenceManager, ModelConfig
from app.investigation.correcting_session import BudgetedManager, SharedBudget, REPORT_RESERVE
from app.investigation.format_correction import correct_once, CorrectionStopped


def original_failure():
    path = Path('reports/cloud-contract-acceptance-preparation/case/paid-calls.json')
    return json.loads(json.loads(path.read_text(encoding='utf-8'))[2]['raw_response'])['choices'][0]['message']['content']


@pytest.mark.parametrize('mode', ['timeout', 'cancel'])
def test_inflight_correction_cancel_keeps_count_and_cost(mode, caplog):
    async def run():
        entered, cancelled = asyncio.Event(), asyncio.Event()
        requests = []
        async def reply(request):
            requests.append(request)
            entered.set()
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()
        config = ModelConfig(retries=0, attempt_timeout=1, total_timeout=2)
        async with httpx.AsyncClient(transport=httpx.MockTransport(reply), trust_env=False) as client:
            # Small real deadlines for this timing test; production remains60/110.
            ledger = SharedBudget()
            bounded = BudgetedManager(InferenceManager(CompatibleProvider(config, client)), ledger,
                                      graph_seconds=.08 if mode == 'timeout' else 1, total_seconds=3)
            bounded.correcting = True
            budget = bounded.correction_budget()
            before = bounded.deadline
            task = asyncio.create_task(correct_once(bounded, original_failure(), budget))
            await asyncio.wait_for(entered.wait(), 1)
            if mode == 'cancel':
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
            else:
                with pytest.raises(InferenceError) as exc:
                    await asyncio.wait_for(task, 1)
                assert exc.value.code == 'shared_call_timeout'
            assert cancelled.is_set()  # Cancellation actually reached the Mock transport.
            assert bounded.deadline == before  # No reset/extension.
            assert len(requests) == len(ledger.records) == 1
            row = ledger.records[0]
            assert row['status'] == 'cancelled' and row['cancel_requested']
            assert not row['usage_complete']
            assert ledger.reserved_cny == Decimal(row['reserved_cny']) > 0
            assert ledger.reserved_cny + REPORT_RESERVE <= ledger.cny_cap
            assert budget.used_calls == 1 and budget.attempted
            with pytest.raises(CorrectionStopped, match='already attempted'):
                await correct_once(bounded, original_failure(), budget)
            assert len(requests) == 1  # No network retry or second explicit correction.
    caplog.set_level('INFO', logger='app.inference.manager')
    asyncio.run(run())
    records = [json.loads(r.message.removeprefix('llm_call ')) for r in caplog.records
               if r.name == 'app.inference.manager' and r.message.startswith('llm_call ')]
    assert len(records) == 1
    assert records[0]['status'] == 'cancelled' and records[0]['attempts'] == 1
    assert not records[0]['usage_complete']


@pytest.mark.parametrize('boundary', ['graph', 'task_report_reserve'])
def test_exhausted_deadline_blocks_before_debit_or_request(boundary):
    async def run():
        sent = []
        def reply(request):
            sent.append(request)
            pytest.fail('Exhausted deadline must not call provider')
        async with httpx.AsyncClient(transport=httpx.MockTransport(reply), trust_env=False) as client:
            ledger = SharedBudget()
            bounded = BudgetedManager(InferenceManager(CompatibleProvider(
                ModelConfig(retries=0, attempt_timeout=1, total_timeout=2), client)), ledger, clock=lambda: 0)
            if boundary == 'graph':
                bounded.graph_deadline = 0
            else:
                bounded.deadline = 2  # All remaining time reserved for mandatory report.
            bounded.correcting = True
            with pytest.raises(InferenceError, match='shared_time_budget_insufficient'):
                await correct_once(bounded, original_failure(), bounded.correction_budget())
            assert not sent and not ledger.records and ledger.reserved_cny == 0
    asyncio.run(run())
