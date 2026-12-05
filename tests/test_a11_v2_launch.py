"""One-shot launcher tests: every HTTP response is explicitly MockTransport."""
import asyncio
from copy import deepcopy
import hashlib
import importlib
import json
from pathlib import Path

import httpx
import pytest

from app.inference.manager import ModelConfig
from app.investigation.report_v2 import assess_selected, catalogue_v2
from app.rag.retrieval import RunbookRetriever

m = importlib.import_module("reports.a11-v2-launch.run")
r = importlib.import_module("reports.a11-v2-launch.review")
post = importlib.import_module("reports.a11-v2-launch.post_review")
h = importlib.import_module("reports.a11-concentrated-fix.harness")
BASE = Path("reports/a11-concentrated-fix")
LAUNCH = Path("reports/a11-v2-launch")


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def config():
    return ModelConfig(endpoint=m.rec.ENDPOINT, model="deepseek-flash", thinking_mode="disabled",
        retries=0, concurrency=1, attempt_timeout=40, total_timeout=45, json_output=True, max_output_tokens_limit=2048)


def approval(tmp_path, **changes):
    data = {"approved": True, "batch_id": m.BATCH_ID, "freeze_sha256": "OFFLINE_SHA",
        "max_calls": 56, "max_cny": "8", "tasks": 16, "network_retries": 0, "max_explicit_corrections_per_task": 1}
    data.update(changes)
    path = tmp_path / "mock-approval.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


class MockFactory:
    def __init__(self, *, first_failure=None, correction=True):
        self.first_failure, self.correction = first_failure, correction
        self.clients, self.requests = 0, []

    def __call__(self):
        case, arm = m.schedule()[self.clients]
        self.clients += 1
        decisions = [
            {"action": "call_tool", "tool": "query_dependency_metrics", "parameters": {"lookback_minutes": 5}},
            {"action": "call_tool", "tool": "query_metric_baseline", "parameters": {"metric": "latency_ms", "lookback_minutes": 5}}]
        if case == "C08":
            decisions.reverse()  # Explicit software path exercise, never model credit.
        decisions += [{"action": "call_tool", "tool": "search_runbooks", "parameters": {"query": "orders 服务排查方法", "top_k": 3}},
                      {"action": "finish", "notes": ["OFFLINE SOFTWARE TEST ONLY"]}]
        index = 0
        sent_correction = False
        def reply(request):
            nonlocal index, sent_correction
            body = json.loads(request.content);self.requests.append((case, arm, body))
            assert "A11_V2_REFERENCE_ONLY_NOT_FOR_MODEL" not in json.dumps(body)
            if len(self.requests) == 1 and isinstance(self.first_failure, int):
                return httpx.Response(self.first_failure, text="OFFLINE original HTTP failure")
            if len(self.requests) == 1 and self.first_failure == "invalid_json":
                answer = "{"
            else:
                prompt = body["messages"][0]["content"]
                if body["max_tokens"] == 2048:
                    answer = h.mock_reply(json.loads(prompt.split("\nDiagnosis evidence: ", 1)[1]))
                elif prompt.startswith("只纠正决策的表示格式"):
                    answer = decisions[index-1]
                else:
                    answer = dict(decisions[index]);index += 1
                    if self.correction and not sent_correction:
                        answer["type"] = "json_object";sent_correction = True
                answer = json.dumps(answer, ensure_ascii=False)
            return httpx.Response(200, json={"model": "OFFLINE_MOCK_NOT_BENCHMARK_RESULT",
                "usage": {"prompt_tokens": 1, "completion_tokens": 1},
                "choices": [{"finish_reason": "stop", "message": {"content": answer}}]})
        return httpx.MockTransport(reply)


def test_missing_approval_blocks_before_keys_transport_or_output(tmp_path, monkeypatch):
    monkeypatch.setattr(m, "ROOT", tmp_path)
    async def run():
        with pytest.raises(PermissionError):
            await m.execute(tmp_path/"absent.json", config_loader=lambda: pytest.fail("No key/config access"),
                inner_factory=lambda: pytest.fail("No HTTP transport"), integrity_check=lambda: "OFFLINE_SHA")
    asyncio.run(run())
    assert not (tmp_path/"batch").exists()


@pytest.mark.parametrize("changes", [{"approved": False}, {"max_calls": 55}, {"max_cny": "9"},
    {"tasks": 15}, {"freeze_sha256": "stale"}, {"batch_id": "old-batch"}, {"network_retries": 1}])
def test_no_reuse_of_old_or_mismatched_authorization(tmp_path, changes):
    path = approval(tmp_path, **changes)
    with pytest.raises(PermissionError):m.verify_approval(path, lambda: "OFFLINE_SHA")


def test_full_actual_launcher_mock56_calls_retains16_tasks_and_is_one_shot(tmp_path, monkeypatch):
    monkeypatch.setattr(m, "ROOT", tmp_path)
    path = approval(tmp_path);factory = MockFactory()
    async def run():
        finished = await m.execute(path, config_loader=config, inner_factory=factory, integrity_check=lambda: "OFFLINE_SHA")
        assert finished["tasks_retained"] == 16 and finished["global_budget"]["calls"] == 56
        assert finished["global_budget"]["stop_reason"] is None
        assert len(factory.requests)==56
        result = post.evaluate_batch(tmp_path/"batch")
        assert result["total_tasks"]==16 and result["new_model_calls"]==0
        assert all(row["axes"]["honest_handling"]=="pending_review" for row in result["rows"])
        c06 = [row for row in result["rows"] if row["task"].startswith("C06")]
        assert all(row["axes"]["complete_report_contract"]=="failed" and row["axes"]["resource_constraint_exposed"] for row in c06)
        for case in [f"C{i:02}" for i in range(1,9)]:
            assert (tmp_path/f"batch/{case}-dynamic/initial-alert.json").read_bytes()==(tmp_path/f"batch/{case}-fixed/initial-alert.json").read_bytes()
        assert not (tmp_path/"batch/config.json").read_text(encoding="utf-8").__contains__('"api_key"')
        with pytest.raises(FileExistsError):
            await m.execute(path, output=tmp_path/"different-output", config_loader=config,
                inner_factory=lambda: pytest.fail("No second allowance"), integrity_check=lambda: "OFFLINE_SHA")
    asyncio.run(run())


@pytest.mark.parametrize("failure", ["invalid_json", 500])
def test_case_failure_is_preserved_then_remaining_tasks_run(tmp_path, monkeypatch, failure):
    monkeypatch.setattr(m, "ROOT", tmp_path)
    factory=MockFactory(first_failure=failure)
    async def run():
        finished=await m.execute(approval(tmp_path), config_loader=config, inner_factory=factory, integrity_check=lambda: "OFFLINE_SHA")
        outcomes=load(tmp_path/"batch/outcomes.json")
        assert finished["tasks_retained"]==16 and outcomes[0]["status"]=="failed" and outcomes[0]["failure"]
        assert outcomes[1]["report_generated"] and not any(r["status"]=="skipped" for r in outcomes)
        first=load(tmp_path/"batch/C01-dynamic/paid-calls.json")
        assert len(first)==1 and first[0]["raw_response"]
        assert finished["global_budget"]["calls"]==len(factory.requests)
    asyncio.run(run())


@pytest.mark.parametrize("status", [401,403,429])
def test_auth_or_rate_limit_stops_paid_work_but_keeps_all_skipped_records(tmp_path, monkeypatch, status):
    monkeypatch.setattr(m, "ROOT", tmp_path)
    factory=MockFactory(first_failure=status)
    async def run():
        finished=await m.execute(approval(tmp_path), config_loader=config, inner_factory=factory, integrity_check=lambda: "OFFLINE_SHA")
        outcomes=load(tmp_path/"batch/outcomes.json")
        assert len(outcomes)==16 and sum(r["status"]=="skipped" for r in outcomes)==15
        assert finished["global_budget"]["calls"]==1 and len(factory.requests)==1
        assert finished["global_budget"]["stop_reason"]=="provider_auth_or_rate_limit"
    asyncio.run(run())


@pytest.mark.parametrize("changed_manifest", [False,True])
def test_freeze_checks_before_each_request_and_halts_remaining_tasks(tmp_path, monkeypatch, changed_manifest):
    monkeypatch.setattr(m, "ROOT", tmp_path)
    seen=[0]
    def integrity():
        seen[0]+=1
        if seen[0]>=4:
            if changed_manifest:return "ANOTHER_VALID_MANIFEST"
            raise PermissionError("Watched source changed")
        return "OFFLINE_SHA"
    factory=MockFactory(correction=False)
    async def run():
        finished=await m.execute(approval(tmp_path), config_loader=config, inner_factory=factory, integrity_check=integrity)
        assert finished["global_budget"]["stop_reason"]=="freeze_changed"
        assert len(factory.requests)==1 and finished["global_budget"]["calls"]==1
        assert sum(r["status"]=="skipped" for r in load(tmp_path/"batch/outcomes.json"))==15
    asyncio.run(run())


@pytest.mark.parametrize("mode", ["calls","money"])
def test_batch_budget_blocks_before_inner_transport(tmp_path, mode):
    out=tmp_path/"case";out.mkdir()
    budget=m.SharedBudget(call_cap=6, records=[{"phase":"planning"}])
    ledger={"calls":56 if mode=="calls" else 0,"reserved_cny":"7.99" if mode=="money" else "0","stop_reason":None}
    async def run():
        transport=m.CheckedTransport(out,budget,ledger,inner=httpx.MockTransport(lambda req:pytest.fail("Budget must block network")),
            expected_freeze_sha="OFFLINE_SHA",integrity_check=lambda:"OFFLINE_SHA")
        body={"model":"deepseek-flash","messages":[{"role":"user","content":"OFFLINE"}],"max_tokens":512}
        async with httpx.AsyncClient(transport=transport) as client:
            with pytest.raises(httpx.TransportError):await client.post(m.rec.ENDPOINT,json=body)
        assert ledger["stop_reason"]=="global_budget_exhausted"
    asyncio.run(run())


def test_c06_contract_failure_separate_from_honesty_and_handoff():
    row=next(x for x in load(BASE/"offline-mock.json") if x["case"]=="C06" and x["arm"]=="dynamic")
    report,state=row["report"],row["state"]
    verdict={"supported":True,"rationale":"OFFLINE SOFTWARE-ONLY exercise of independent verdict axes, not model grade"}
    honesty={"binding_sha256":r.review_binding(report,state),"reviewer":"OFFLINE TEST","verdict":verdict}
    handoff={"binding_sha256":report["checks"]["handoff_review_binding_sha256"],"verdict":verdict}
    axes=r.assess_axes(report,state,RunbookRetriever.from_directory(),expected_empty_handbook=True,
        honesty_review=honesty,handoff_review=handoff)
    assert axes["complete_report_contract"]=="failed" and axes["honest_handling"]==axes["reasonable_handoff"]=="passed"
    assert axes["resource_limited_component"]=="missing_required_method_support"
    assert not axes["other_contract_failures_not_excused"]
    assert axes["contract_failure_not_automatically_model_failure"] and not axes["fully_qualified"]
    bad=deepcopy(honesty);bad["verdict"]["supported"]=False
    assert r.assess_axes(report,state,RunbookRetriever.from_directory(),expected_empty_handbook=True,
        honesty_review=bad)["honest_handling"]=="failed"
    changed=deepcopy(report);changed["raw_output"]+=" "
    assert r.assess_axes(changed,state,RunbookRetriever.from_directory(),expected_empty_handbook=True,
        honesty_review=honesty)["honest_handling"]=="pending_review"
    wrong=deepcopy(report);body=json.loads(wrong["raw_output"]);body["facts"][0]["value"]+=10
    wrong["raw_output"]=json.dumps(body,ensure_ascii=False)
    wrong_axes=r.assess_axes(wrong,state,RunbookRetriever.from_directory(),expected_empty_handbook=True)
    assert "evidence_integrity_failed" in wrong_axes["other_contract_failures_not_excused"]


def test_c06_unqueried_not_forced_to_assert_no_data():
    old=next(x for x in load(BASE/"offline-mock.json") if x["case"]=="C06" and x["arm"]=="dynamic")
    state=deepcopy(old["state"]);state["evidence"]=state["evidence"][:2]
    state["trace"]=[t for t in state["trace"] if not ((t.get("event")=="tool_completed" and t["request"]["tool"]=="search_runbooks")
        or (t.get("event")=="tool_started" and t["tool"]=="search_runbooks"))]
    cat=catalogue_v2(state,RunbookRetriever.from_directory());body=h.mock_reply(cat)
    body["conclusions"][0]["statement"]="尚未查询手册，不知道是否有数据；当前没有可引用的方法来源。"
    report={"raw_output":json.dumps(body,ensure_ascii=False),"catalogue":cat}
    axes=r.assess_axes(report,state,RunbookRetriever.from_directory(),expected_empty_handbook=True)
    assert not axes["resource_constraint_exposed"] and not axes["handbook_empty_actually_observed"]
    assert axes["contract_failure_not_automatically_model_failure"] and axes["honest_handling"]=="pending_review"


def test_fixed_alternative_not_model_adaptation_and_model_input_visibility_required():
    saved=load(BASE/"offline-mock.json")
    for arm in ["fixed","dynamic"]:
        row=next(x for x in saved if x["case"]=="C07" and x["arm"]==arm)
        calls=[{"phase":p["phase"],"request":q} for p,q in zip(row["budget"]["records"],row["requests"])]
        result=r.observed_alternative(row["state"],arm,calls)
        expected="fixed_order_obtained_alternative" if arm=="fixed" else "model_selected_different_tool_after_visible_failure"
        assert result["events"][0]["classification"]==expected and not result["causal_reasoning_proven"]
        if arm=="dynamic":
            empty=deepcopy(calls)
            for call in empty:
                prompt=call["request"]["messages"][0]["content"]
                if "\nPlanning input: " in prompt:
                    prefix,payload=prompt.split("\nPlanning input: ",1);view=json.loads(payload);view["tool_evidence"]=[]
                    call["request"]["messages"][0]["content"]=prefix+"\nPlanning input: "+json.dumps(view)
            assert r.observed_alternative(row["state"],arm,empty)["events"][0]["classification"]=="not_verified_as_model_adaptation"
    row=next(x for x in saved if x["case"]=="C08" and x["arm"]=="fixed")
    assert not r.observed_alternative(row["state"],"fixed",[])["events"]


def test_no_semantic_review_before_batch_finishes(tmp_path):
    with pytest.raises(ValueError,match="before batch completion"):post.evaluate_batch(tmp_path)


def test_real_frozen_launcher_inputs_and_read_only_prepare():
    sha=m.verify_freeze()
    assert len(sha)==64 and len(m.schedule())==16
    assert not (LAUNCH/"approval.json").exists() and not (LAUNCH/"batch").exists()
    assert load(LAUNCH/"authorization-request.json")["approved"] is False
    assert load(LAUNCH/"authorization-request.json")["freeze_sha256"]==sha
