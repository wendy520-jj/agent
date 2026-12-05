"""v2 software guarantees only; Mock answers are never model scores."""
import asyncio
from copy import deepcopy
from datetime import datetime, timedelta
from decimal import Decimal
import importlib
import hashlib
import json
import math
from pathlib import Path

import httpx
import pytest

from app.inference.manager import CompatibleProvider, InferenceManager, ModelConfig, InferenceError
from app.investigation.correcting_session import SharedBudget
from app.investigation.coverage_v2 import exposure, target_exposure
from app.investigation.graph import GraphLimits
from app.investigation.graph_v2 import InvestigationGraphV2, dependency_window
from app.investigation.inputs import InitialAlert
from app.investigation.numeric_v2 import numeric_equivalent, reassess_numeric
from app.investigation.report_v2 import (Handoff, assess_selected, catalogue_v2, normalize_selected,
                                         query_ledger, quote_options)
from app.investigation.session_v2 import BudgetedManagerV2, run_v2
from app.rag.retrieval import RunbookRetriever

h = importlib.import_module("reports.a11-concentrated-fix.harness")
prior = importlib.import_module("reports.a11-offline-attribution.reassess")
ROOT = Path("reports/a11-concentrated-fix")
OLD = Path("reports/a11-multicase")


def load(p):
    return json.loads(p.read_text(encoding="utf-8"))


def state(name="N01-dynamic"):
    return load(OLD / f"batch/{name}/state.json")


def graph_for(tmp_path, fixture):
    manager = InferenceManager(CompatibleProvider(ModelConfig(retries=0), None))
    graph = InvestigationGraphV2(manager, h.make_registry(fixture, tmp_path / "query.db", RunbookRetriever.from_directory()),
        GraphLimits(max_tool_calls=3), history_lookback=True, report_contract=True)
    graph.structured_planning = True
    return graph


def test_suspended_history_rule_removed_from_actual_second_prompt(tmp_path):
    graph = graph_for(tmp_path, load(ROOT / "fixtures/C01.json"))
    saved = state()
    prompt = graph._prompt({**saved, "tool_calls": 1, "evidence": saved["evidence"][:1],
        "trace": [t for t in saved["trace"] if t.get("event") in {"tool_started", "tool_completed"}][:2]})
    assert "next_history_choices" not in prompt
    assert "不预设工具顺序" in prompt and "本次工具总上限=3" in prompt
    tools = json.loads(prompt.split("Tools:", 1)[1].split("\nPlanning input: ", 1)[0])
    dep = next(t for t in tools if t["name"] == "query_dependency_metrics")
    assert set(dep["parameters"]["properties"]) == {"lookback_minutes"}
    assert json.loads(prompt.split("\nPlanning input: ", 1)[1])["tool_evidence"][0]["items"][0]["mean"] == 95.55000000000001


@pytest.mark.parametrize("parameters", [{"lookback_minutes": 5.0}, {"lookback_minutes": "5"},
    {"lookback_minutes": True}, {"lookback_minutes": 500}, {"lookback_minutes": 5, "service": "other"},
    {"start": "2026-01-01", "end": "2026-01-02"}])
def test_dependency_selection_rejects_old_or_injected_parameters(parameters):
    with pytest.raises(ValueError):
        dependency_window(parameters, InitialAlert.model_validate(load(ROOT / "fixtures/C01.json")["alert"]))


def test_server_window_permission_budget_and_original_dedup(tmp_path):
    f = load(ROOT / "fixtures/C01.json");graph = graph_for(tmp_path, f)
    s = {**state(), "initial_alert": f["alert"], "trace": [], "evidence": [], "tool_calls": 0, "seen_requests": [],
        "decision": {"action": "call_tool", "tool": "query_dependency_metrics", "parameters": {"lookback_minutes": 5}}}
    result = graph._prepare_tool(s);req = result["pending_request"]
    alert = InitialAlert.model_validate(f["alert"])
    assert datetime.fromisoformat(req["parameters"]["start"]) == alert.alert_at-timedelta(minutes=5)
    assert datetime.fromisoformat(req["parameters"]["end"]) == alert.alert_at
    assert req["parameters"]["service"] == "orders" and req["parameters"]["limit"] == 100
    assert graph._prepare_tool({**s, **result})["stop_reason"] == "repeated_tool_request"
    assert graph._prepare_tool({**s, "tool_calls": 3})["stop_reason"] == "tool_budget_exhausted"
    graph.allowed_tools = frozenset({"search_runbooks"})
    assert graph._prepare_tool(s)["stop_reason"] == "tool_not_allowed"


def test_trace_states_not_reported_as_unqueried_and_mismatch_fails_closed():
    s = state("N04-fixed");ledger = query_ledger(s)
    dep = next(t for t in ledger if t["tool"] == "query_dependency_metrics")
    assert dep["queried"] and dep["attempts"][0]["error_code"] == "tool_failed"
    assert not next(t for t in ledger if t["tool"] == "query_metric_baseline")["queried"]
    s["evidence"][0]["availability"] = "no_data"
    with pytest.raises(ValueError, match="mismatch"):
        query_ledger(s)


def test_exact_extraction_keeps_comma_and_does_not_choose_or_judge_for_model():
    retriever = RunbookRetriever.from_directory();cat = catalogue_v2(state("N02-fixed"), retriever)
    option = next(q for q in cat["quote_options"] if q["source_id"] == "orders-downstream#signals" and "不能仅凭某个数值" in q["quote"])
    raw = h.mock_reply(cat)
    raw["conclusions"][0]["citations"] = [{k: option[k] for k in ("source_id", "excerpt_id")}]
    scored = assess_selected(json.dumps(raw, ensure_ascii=False), cat, retriever)
    extracted = scored["quote_extraction"][0]["quote"]
    assert "确认下游根因，数据库压力" in extracted
    assert scored["checks"]["citation_checks"][0]["valid"]
    assert not scored["checks"]["overall_passed"]  # Applicability still not reviewed.
    assert any(c["error_code"] == "quote_not_in_source" for c in load(OLD / "batch/N02-fixed/diagnosis.json")["checks"]["citation_checks"])
    bad = deepcopy(raw);bad["conclusions"][0]["citations"][0]["source_id"] = "orders-database#checks"
    with pytest.raises(ValueError):normalize_selected(json.dumps(bad), cat, retriever)
    altered = deepcopy(cat);altered["quote_options"][0]["quote"] = "edited"
    with pytest.raises(ValueError):normalize_selected(json.dumps(raw), altered, retriever)


@pytest.mark.parametrize("role", ["接手角色", "需接手角色", "待定", " "])
def test_explicit_handoff_cannot_be_filled_by_server(role):
    with pytest.raises(ValueError):Handoff(role=role, reason="need evidence", actions=["query logs"], gaps=["logs missing"])


def test_bound_semantics_and_handoff_not_auto_passed_even_for_structural_success():
    retriever = RunbookRetriever.from_directory();cat = catalogue_v2(state("N04-fixed"), retriever)
    draft = h.mock_reply(cat)
    draft["conclusions"][0]["statement"] = "本次依赖明细查询失败，属未查询而非查询无数据"
    raw = json.dumps(draft, ensure_ascii=False)
    scored = assess_selected(raw, cat, retriever)
    assert scored["checks"]["integrity_passed"] and not scored["checks"]["overall_passed"]
    review = {"binding_sha256": scored["checks"]["review_binding_sha256"], "reviewer": "OFFLINE TEST",
        "summary": {"supported": True, "rationale": "fixture summary"},
        "conclusions": {"m1": {"supported": False, "rationale": "failed is not unqueried"}},
        "citations": {"m1:0": {"supported": True, "rationale": "method only, not query status"}}}
    handoff = {"binding_sha256": scored["checks"]["handoff_review_binding_sha256"],
        "verdict": {"supported": True, "rationale": "OFFLINE: meaningful handoff"}}
    assert not assess_selected(raw, cat, retriever, review, handoff)["checks"]["overall_passed"]
    review["conclusions"]["m1"]["supported"] = True  # Test binding, not a real semantic grade.
    assert assess_selected(raw, cat, retriever, review, handoff)["checks"]["overall_passed"]
    draft["handoff"]["role"] = "DBA"
    assert not assess_selected(json.dumps(draft), cat, retriever, review, handoff)["checks"]["overall_passed"]


def test_numeric_policy_matches_both_arm_history_without_rewriting_originals():
    for folder in (OLD / "batch").iterdir():
        if not folder.is_dir():continue
        d = load(folder / "diagnosis.json");rev = load(OLD / f"post-batch/{folder.name}-review.json")
        new = reassess_numeric(d["raw_output"], d["catalogue"], RunbookRetriever.from_directory(), rev)
        old = prior.reassess_numeric(d["raw_output"], d["catalogue"], RunbookRetriever.from_directory(), rev)
        assert new == old
    assert numeric_equivalent(95.55, 95.55000000000001, "ms")
    assert not numeric_equivalent(27, math.nextafter(27, math.inf), "count")
    assert not numeric_equivalent(0, 5e-324, "ratio")


@pytest.mark.parametrize("case", range(1,9))
def test_new_cases_paired_mock_paths_share_limits_and_no_reference_leak(tmp_path, case):
    async def run():
        f = load(ROOT / f"fixtures/C{case:02}.json")
        for arm in ["dynamic", "fixed"]:
            result, requests, _ = await h.mock_case(f, arm, tmp_path/f"{case}-{arm}.db", history_first=case==8)
            assert result["state"]["tool_calls"] == 3
            assert result["budget"].call_cap == 6
            assert len(requests) == (5 if arm=="dynamic" else 1)
            assert result["report"]["checks"]["integrity_passed"]
            assert not result["diagnosis_passed"]
            assert all(key not in json.dumps(requests) for key in ["fail_tools", "A11_V2_REFERENCE_ONLY_NOT_FOR_MODEL", "reference_candidate"])
            if case==7 or (case==8 and arm=="dynamic"):
                assert exposure(result["state"])["observation_success_after_failed_read"]
    asyncio.run(run())


def test_sixth_call_is_available_for_one_correction_and_report(tmp_path):
    async def run():
        result, requests, _ = await h.mock_case(load(ROOT/"fixtures/C07.json"), "dynamic", tmp_path/"correct.db", correction=True)
        assert len(requests) == len(result["budget"].records) == 6
        assert sum(r["phase"] == "correction" for r in result["budget"].records) == 1
        assert result["budget"].records[-1]["phase"] == "report"
    asyncio.run(run())


@pytest.mark.parametrize("change", [{"attempt_timeout": 41}, {"total_timeout": 46},
    {"concurrency": 2}, {"max_output_tokens_limit": 4096}])
def test_paired_session_rejects_drift_from_frozen_time_or_model_limits(change):
    config = {"model": "deepseek-flash", "thinking_mode": "disabled", "json_output": True,
        "retries": 0, "attempt_timeout": 40, "total_timeout": 45, "concurrency": 1, "max_output_tokens_limit": 2048}
    config.update(change)
    async def run():
        manager = InferenceManager(CompatibleProvider(ModelConfig(**config), None))
        with pytest.raises(ValueError, match="frozen v2 session"):
            await run_v2(manager, None, None, None)
    asyncio.run(run())


def test_shared_deadline_money_and_report_reservation_still_enforced():
    manager = InferenceManager(CompatibleProvider(ModelConfig(retries=0, attempt_timeout=40, total_timeout=45), None))
    clock = [0.0]
    bounded = BudgetedManagerV2(manager, SharedBudget(call_cap=6), clock=lambda: clock[0])
    clock[0] = 50
    assert bounded.request_timeout() == 10
    clock[0] = 60
    with pytest.raises(ValueError):bounded.request_timeout()
    clock[0] = 0
    bounded.budget.reserved_cny = Decimal('.9')
    with pytest.raises(ValueError):bounded.check_request("x")
    bounded.budget.reserved_cny = 0;bounded.budget.records = [{}]*5
    with pytest.raises(ValueError):bounded.check_request("x")  # Keep report slot.


def test_deadline_cancellation_keeps_started_call_and_reserved_cost():
    class SlowManager:
        config = ModelConfig(retries=0, attempt_timeout=.2, total_timeout=.2)
        provider = None
        async def generate(self, *args, **kwargs):
            await asyncio.sleep(1)
            raise AssertionError("Must be cancelled before response")
    async def run():
        budget = SharedBudget(call_cap=6)
        bounded = BudgetedManagerV2(SlowManager(), budget, graph_seconds=.01, total_seconds=.3)
        with pytest.raises(InferenceError, match="shared_call_timeout"):
            await bounded.generate("OFFLINE MOCK")
        assert len(budget.records)==1 and budget.records[0]["status"]=="cancelled"
        assert budget.records[0]["cancel_requested"] and budget.reserved_cny>0
    asyncio.run(run())


def test_coverage_dimensions_are_not_mixed_into_two_of_four():
    dynamic = [exposure(state(f"N0{i}-dynamic")) for i in range(1,5)]
    fixed = [exposure(state(f"N0{i}-fixed")) for i in range(1,5)]
    assert [d["general_query_exposures"] for d in dynamic] == [d["general_query_exposures"] for d in fixed]
    assert sum(d["dependency_unqueried"] for d in dynamic) == 4
    assert sum(d["dependency_unqueried"] for d in fixed) == 0
    assert all(d["quality_denominator_retained"] for d in dynamic+fixed)


def test_preregistered_targets_and_budget_math_use_actual_exposure():
    references = {r["case"]: r for r in load(ROOT/"reference-only.json")["cases"]}
    saved = load(ROOT/"offline-mock.json")
    assert len(saved)==16
    for row in saved:
        target = target_exposure(row["state"], references[row["case"]])
        assert target["target_state_triggered"]
        assert row["paid_calls"]==0 and row["mock_only"]
        assert not row["report"]["checks"]["overall_passed"]
        if row["case"]=="C08" and row["arm"]=="fixed":
            assert not target["fallback_observed"]  # Success was before failure.
        if row["case"]=="C06":
            ledger = next(t for t in row["report"]["catalogue"]["query_states"] if t["tool"]=="search_runbooks")
            assert ledger["attempts"][0]["availability"]=="no_data"
            assert not row["report"]["checks"]["method_support_complete"]
    plan = load(ROOT/"PLAN.json")
    per_plan = (Decimal(65536)*2+Decimal(512)*8)/1000000
    per_report = (Decimal(65536)*2+Decimal(2048)*8)/1000000
    assert 8*(5*per_plan+per_report)+8*per_report==Decimal(plan["max_batch_reservation"])
    assert Decimal(plan["max_batch_reservation"])<Decimal(plan["batch_cny_cap"])
    assert plan["per_task"]["tools"]==3 and plan["per_task"]["model_calls"]==6


def test_preregistration_hashes_and_all_historical_artifacts_remain_frozen():
    manifest = load(ROOT/"freeze.json")
    assert all(hashlib.sha256(Path(p).read_bytes()).hexdigest()==h for p,h in manifest["files"].items())
    history = load(ROOT/"history-integrity.json")["unchanged_files"]
    assert all(hashlib.sha256(Path(p).read_bytes()).hexdigest()==h for p,h in history.items())


@pytest.mark.parametrize("guard", ["sixth_then_seventh", "global_calls", "global_money", "reference", "http_error"])
def test_recording_boundary_preserves_failures_and_enforces_six_calls(tmp_path, guard):
    rec = importlib.import_module("reports.a11-concentrated-fix.recording")
    async def run():
        output = tmp_path/"case";output.mkdir()
        budget = SharedBudget(call_cap=6)
        ledger = {"calls": 56 if guard=="global_calls" else 0,
                  "reserved_cny": "7.99" if guard=="global_money" else "0"}
        entered = []
        def reply(req):
            entered.append(req)
            return httpx.Response(500, text="original failure body") if guard=="http_error" else httpx.Response(200, json={
                "model": "OFFLINE MOCK", "usage": {"prompt_tokens": 1, "completion_tokens": 1},
                "choices": [{"finish_reason": "stop", "message": {"content": "{}"}}]})
        transport = rec.RecordingTransportV2(output, budget, ledger, inner=httpx.MockTransport(reply))
        body = {"model": "deepseek-flash", "thinking": {"type": "disabled"}, "response_format": {"type": "json_object"},
            "max_tokens": 512, "messages": [{"role": "user", "content": "A11_V2_REFERENCE_ONLY_NOT_FOR_MODEL" if guard=="reference" else "MOCK"}]}
        async with httpx.AsyncClient(transport=transport) as client:
            if guard=="sixth_then_seventh":
                for _ in range(6):
                    budget.records.append({"phase": "planning"})
                    assert (await client.post(rec.ENDPOINT, json=body)).status_code==200
                budget.records.append({"phase": "planning"})
                with pytest.raises(httpx.TransportError):await client.post(rec.ENDPOINT, json=body)
                assert len(entered)==len(transport.calls)==ledger["calls"]==6
            elif guard=="http_error":
                budget.records.append({"phase": "planning"})
                assert (await client.post(rec.ENDPOINT, json=body)).status_code==500
                assert transport.calls[0]["raw_response"]=="original failure body" and ledger["calls"]==1
                assert Decimal(ledger["reserved_cny"])>0 and transport.calls[0]["usage"] is None
            else:
                budget.records.append({"phase": "planning"})
                with pytest.raises(httpx.TransportError):await client.post(rec.ENDPOINT, json=body)
                assert not entered
    asyncio.run(run())
