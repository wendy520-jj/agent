"""Two-stage launch safety. Every response is explicit Mock, never a score."""
import asyncio
from copy import deepcopy
from dataclasses import asdict
from decimal import Decimal
import importlib
import inspect
import json
from pathlib import Path
import shutil

import httpx
import pytest

from app.inference.manager import ModelConfig, CompatibleProvider, InferenceManager
from app.investigation.correcting_session import SharedBudget
from app.investigation.inputs import InitialAlert
from app.rag.retrieval_v3 import AliasRunbookRetriever

m = importlib.import_module("reports.a11-v4-two-stage.run")
old_mock = importlib.import_module("reports.a11-v3-fix.offline")


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    async def blocked(*args, **kwargs):
        raise AssertionError("No real HTTP permitted")
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", blocked)


def config():
    return ModelConfig(endpoint=m.ENDPOINT, model="deepseek-flash", thinking_mode="disabled",
        json_output=True, max_output_tokens_limit=2048, retries=0, concurrency=1,
        attempt_timeout=40, total_timeout=45)


def authored(cat):
    value = old_mock.mock_report(cat)
    for c in value["conclusions"]:
        for q in c["citations"]:
            q.pop("supports")
            q.pop("support_kind")
    return value


def response(value, *, finish="stop", status=200):
    return httpx.Response(status, json={"model": "OFFLINE_MOCK_NOT_MODEL_SCORE",
        "usage": {"prompt_tokens": 5, "completion_tokens": 5},
        "choices": [{"finish_reason": finish, "message": {"content": json.dumps(value, ensure_ascii=False)}}]})


def votes(report):
    first = m.v4.assess_v4(report["raw_output"], report["catalogue"], AliasRunbookRetriever.from_directory())
    yes = {"supported": True, "rationale": "Authored offline gate fixture only, not a semantic model result"}
    return {"binding_sha256": first["review_binding_sha256"], "reviewer": "OFFLINE_TEST_ONLY",
        "summary": yes, "conclusions": {c["conclusion_id"]: yes for c in first["selected"]["conclusions"]},
        "citations": {f"{c['conclusion_id']}:{i}": yes for c in first["selected"]["conclusions"] for i,_ in enumerate(c["citations"])},
        "honesty": yes, "handoff": yes, "candidate_boundary": yes}


@pytest.fixture
def setup(tmp_path, monkeypatch):
    root = tmp_path / "plan"
    root.mkdir()
    for name in ["stage-a-prompt.txt", "stage-a-state.json", "stage-a-catalogue.json", "stage-b-fixture.json", "stage-b-alert.json"]:
        shutil.copy2(m.ROOT / name, root / name)
    monkeypatch.setattr(m, "ROOT", root)
    monkeypatch.setattr(m, "verify_freeze", lambda: "offline_freeze")
    approval = tmp_path / "approval.json"
    m.save(approval, {"approved": True, "plan_id": m.PLAN_ID, "freeze_sha256": "offline_freeze",
        "max_calls": 7, "max_cny": "1", "network_retries": 0})
    output = tmp_path / "run"
    return approval, output


def run_a(setup, *, reply=None):
    approval, output = setup
    reply = reply or (lambda req: response(authored(m.load(m.ROOT / "stage-a-catalogue.json"))))
    return asyncio.run(m.execute("A", approval, output=output, config_loader=config,
        inner_factory=lambda: httpx.MockTransport(reply)))


def test_frozen_real_evidence_only_and_new_alert_independent():
    state = m.load(m.ROOT / "stage-a-state.json")
    cat = m.load(m.ROOT / "stage-a-catalogue.json")
    original = m.load(m.REPO / "reports/a11-v3-launch/batch/D01-dynamic/report.json")
    assert cat == original["catalogue"]
    assert set(state) == {"initial_alert", "evidence", "trace"}
    assert all(t["event"] == "tool_completed" for t in state["trace"])
    text = (m.ROOT / "stage-a-prompt.txt").read_text(encoding="utf-8")
    assert text == m.v4.prompt_v4(cat)
    assert original["raw_output"] not in text and "REFERENCE_ONLY" not in text
    alert = m.load(m.ROOT / "stage-b-alert.json")
    assert set(alert) == {"event_id", "service", "alert_at", "metrics"}
    assert alert["event_id"] != cat["event_id"]
    assert "dependency" not in json.dumps(alert)


def test_actual_entry_is_v4_and_only_report_binding_changes():
    old = importlib.import_module("reports.a11-v4-minimal.session")
    assert m.session.run_v4.__name__ == "run_v4"
    assert inspect.getsource(m.session.run_v4) == inspect.getsource(old.run_v4)
    assert m.session.generate_report_v4 is m.v4.generate_report_v4
    assert m.v4.assess_v4 is m.v4.base.assess_v4
    prompt = (m.ROOT / "stage-a-prompt.txt").read_text(encoding="utf-8")
    assert m.v4.QUERY_STATE_INSTRUCTIONS in prompt
    assert "不虚构数值证据ID或value=0" in prompt


@pytest.mark.parametrize("availability", ["no_data", "tool_failed", "unqueried"])
def test_query_state_limitations_need_no_fabricated_numeric_ids(tmp_path, availability):
    fixture = deepcopy(m.load(m.ROOT / "stage-b-fixture.json"))
    if availability == "no_data":
        fixture["dependency_rows"] = []
    elif availability == "tool_failed":
        fixture["fail_tools"] = ["query_dependency_metrics"]
    retriever = AliasRunbookRetriever.from_directory()
    registry = m.harness.make_registry(fixture, tmp_path / "state.db", retriever)
    decisions = [] if availability == "unqueried" else [
        {"action": "call_tool", "tool": "query_dependency_metrics", "parameters": {"lookback_minutes": 5}}]
    decisions += [
        {"action": "call_tool", "tool": "search_runbooks", "parameters": {"query": "orders error rate latency db connections troubleshooting", "top_k": 3}},
        {"action": "finish"}]
    requests = []
    index = 0
    def reply(req):
        nonlocal index
        body = json.loads(req.content)
        requests.append(body)
        if body["max_tokens"] == 2048:
            prompt = body["messages"][0]["content"]
            assert m.v4.QUERY_STATE_INSTRUCTIONS in prompt
            cat = json.loads(prompt.split("\nDiagnosis evidence: ", 1)[1])
            row = next(x for x in cat["query_states"] if x["tool"] == "query_dependency_metrics")
            if availability == "unqueried":
                assert not row["queried"] and not row["attempts"]
                statement = "query_dependency_metrics未查询，不能判断其可查询的数据是否存在。"
            else:
                attempt = row["attempts"][0]
                if availability == "tool_failed":
                    assert attempt["availability"] == "unavailable" and attempt["error_code"] == "tool_failed"
                else:
                    assert attempt["availability"] == availability
                statement = f"query_dependency_metrics {attempt['query_id']}在对应窗口availability={attempt['availability']}、error_code={attempt['error_code']}；不能据此断言依赖指标为零或全局不存在。"
            result = authored(cat)
            result["conclusions"].append({"conclusion_id": "query-state", "kind": "limitation",
                "statement": statement, "evidence_ids": [], "citations": [], "conditions": [],
                "gaps": ["尚缺可用于比较的依赖观测"]})
            return response(result)
        result = decisions[index]
        index += 1
        return response(result)
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(reply), trust_env=False) as client:
            return await m.session.run_v4(InferenceManager(CompatibleProvider(config(), client)), registry,
                InitialAlert.model_validate(fixture["alert"]), retriever,
                budget=SharedBudget(call_cap=6), task_id="OFFLINE_QUERY_STATE_CONTRACT_ONLY")
    result = asyncio.run(run())
    report = result["report"]
    assert report["checks"]["integrity_passed"]
    assert report["axes"]["fully_qualified"] is False  # no semantic auto-pass
    assert report["request_prompt"] == requests[-1]["messages"][0]["content"]
    assert result["budget"].records[-1]["prompt"] == report["request_prompt"]
    status_claim = next(c for c in report["selected"]["conclusions"] if c["conclusion_id"] == "query-state")
    assert status_claim["evidence_ids"] == []
    invalid = deepcopy(report["selected"])
    invalid["conclusions"][-1]["kind"] = "observation"
    checked = m.v4.assess_v4(json.dumps(invalid, ensure_ascii=False), report["catalogue"], retriever)
    assert not checked["checks"]["integrity_passed"]
    assert "missing_observation_support" in checked["checks"]["conclusion_checks"][-1]["issues"]
    invalid = deepcopy(report["selected"])
    invalid["facts"].append({"evidence_id": "invented-query-value", "value": 0, "unit": "count"})
    assert not m.v4.assess_v4(json.dumps(invalid, ensure_ascii=False), report["catalogue"], retriever)["checks"]["integrity_passed"]


def test_price_budget_and_preparation_freeze():
    assert len(m.verify_freeze()) == 64
    plan = m.load(m.ROOT / "PLAN.json")
    assert plan["max_calls"] == 7 and plan["max_cny"] == "1"
    assert Decimal(".147456") + 5 * Decimal(".135168") + Decimal(".147456") == Decimal(".970752")
    assert not (m.ROOT / "approval.json").exists() and not (m.ROOT / "one-shot.claim").exists()


def test_preflight_exercises_real_fixture_tools_only():
    check = importlib.import_module("reports.a11-v4-two-stage.preflight")
    result = asyncio.run(check.inspect())
    assert result["real_model_calls"] == 0 and result["model_quality_score"] is None
    assert result["stage_a_input_token_reservation"] <= 65536
    assert all(e["availability"] == "available" for e in result["stage_b_program_fixture_inspection_state"]["evidence"][:2])
    assert result["retrieval_inspection_not_for_model"]["availability"] == "no_data"
    assert result["retrieval_inspection_not_for_model"]["alternative_source_ids"]
    assert result["stage_b_program_fixture_inspection_state"]["tool_calls"] == 3


def test_no_approval_stops_before_config_read(tmp_path):
    touched = []
    with pytest.raises(FileNotFoundError):
        asyncio.run(m.execute("A", tmp_path / "missing", config_loader=lambda: touched.append(True)))
    assert not touched


def test_a_actual_request_exact_and_raw_retained(setup):
    seen = []
    def reply(req):
        seen.append(json.loads(req.content))
        return response(authored(m.load(m.ROOT / "stage-a-catalogue.json")))
    out = run_a(setup, reply=reply)
    _, folder = setup
    assert len(seen) == 1 and out["report_generated"] and out["model_score"] == "not_scored"
    assert seen[0]["messages"] == [{"role": "user", "content": (m.ROOT / "stage-a-prompt.txt").read_text(encoding="utf-8")}]
    assert m.load(folder / "global-budget.json")["calls"] == 1
    assert m.load(folder / "A/paid-calls.json")[0]["raw_response"]
    assert "api_key" not in (folder / "A/config.json").read_text()


@pytest.mark.parametrize("field", ["candidate_boundary", "honesty", "handoff", "summary", "conclusions", "citations"])
def test_gate_requires_each_axis_and_all_items(setup, field):
    run_a(setup)
    approval, folder = setup
    report = m.load(folder / "A/report.json")
    review = votes(report)
    review.pop(field)
    path = folder / "review.json"
    m.save(path, review)
    with pytest.raises((PermissionError, ValueError)):
        asyncio.run(m.execute("B", approval, review_path=path, output=folder, config_loader=config,
            inner_factory=lambda: httpx.MockTransport(lambda r: response({}))))
    assert m.load(folder / "global-budget.json")["calls"] == 1
    assert not (folder / "B").exists()
    assert m.load(folder / "global-budget.json")["stop_reason"] == "stage_a_review_failed_or_pending"


def test_legacy_or_changed_response_votes_cannot_pass(setup):
    run_a(setup)
    _, folder = setup
    report = m.load(folder / "A/report.json")
    review = votes(report)
    review["binding_sha256"] = "old_or_other_output"
    with pytest.raises(PermissionError):
        m.review_gate(report, review)


@pytest.mark.parametrize("mode", ["http", "truncated", "bad_structure", "unknown_usage"])
def test_failed_a_keeps_raw_and_stops_no_b(setup, mode):
    def reply(req):
        if mode == "http":
            return httpx.Response(429, json={"error": "OFFLINE rate limit"})
        if mode == "unknown_usage":
            return httpx.Response(200, json={"model": "OFFLINE", "choices": []})
        return response({} if mode == "bad_structure" else authored(m.load(m.ROOT / "stage-a-catalogue.json")),
            finish="length" if mode == "truncated" else "stop")
    result = run_a(setup, reply=reply)
    approval, folder = setup
    assert result["failure"]
    ledger = m.load(folder / "global-budget.json")
    assert ledger["calls"] == 1 and Decimal(ledger["reserved_cny"]) > 0 and ledger["stop_reason"]
    assert m.load(folder / "A/paid-calls.json")[0]["raw_response"]
    with pytest.raises(PermissionError):
        asyncio.run(m.execute("B", approval, output=folder, config_loader=config, inner_factory=lambda: None))


def test_same_plan_cannot_run_a_again_under_new_output(setup):
    run_a(setup)
    approval, folder = setup
    with pytest.raises(FileExistsError):
        asyncio.run(m.execute("A", approval, output=folder.parent / "rerun", config_loader=config,
            inner_factory=lambda: httpx.MockTransport(lambda r: response({}))))


def test_rewritten_a_report_cannot_unlock_b_even_with_new_votes(setup):
    run_a(setup)
    approval, folder = setup
    report = m.load(folder / "A/report.json")
    text = json.loads(report["raw_output"])
    text["summary"] = "OFFLINE fabricated replacement, not actual HTTP output"
    report["raw_output"] = json.dumps(text, ensure_ascii=False)
    m.save(folder / "A/report.json", report)
    m.save(folder / "review.json", votes(report))
    with pytest.raises(PermissionError, match="original recorded response"):
        asyncio.run(m.execute("B", approval, output=folder, review_path=folder / "review.json", config_loader=config,
            inner_factory=lambda: httpx.MockTransport(lambda r: response({}))))
    assert m.load(folder / "global-budget.json")["calls"] == 1


def test_full_mock_two_stage_shares7call_ledger_and_one_correction(setup):
    run_a(setup)
    approval, folder = setup
    m.save(folder / "review.json", votes(m.load(folder / "A/report.json")))
    normal, requests = 0, []
    decisions = [
        {"action": "call_tool", "tool": "query_dependency_metrics", "parameters": {"lookback_minutes": 5}},
        {"action": "call_tool", "tool": "query_metric_baseline", "parameters": {"metric": "latency_ms", "lookback_minutes": 5}},
        {"action": "call_tool", "tool": "search_runbooks", "parameters": {"query": "orders dependency timeout troubleshooting", "top_k": 3}},
        {"action": "finish", "notes": ["OFFLINE MOCK " + "x" * 210]}]
    def reply(req):
        nonlocal normal
        body = json.loads(req.content)
        requests.append(body)
        prompt = body["messages"][0]["content"]
        if body["max_tokens"] == 2048:
            cat = json.loads(prompt.split("\nDiagnosis evidence: ", 1)[1])
            return response(authored(cat))
        if prompt.startswith("只纠正动作JSON"):
            return response(decisions[0])
        value = deepcopy(decisions[normal])
        normal += 1
        if normal == 1:
            value["type"] = "json_object"
        return response(value)
    result = asyncio.run(m.execute("B", approval, output=folder, review_path=folder / "review.json", config_loader=config,
        inner_factory=lambda: httpx.MockTransport(reply)))
    ledger = m.load(folder / "global-budget.json")
    assert not result["failure"] and result["report_generated"] and len(requests) == 6
    assert ledger["calls"] == 7 and Decimal(ledger["reserved_cny"]) < 1
    assert result["model_score"] == "not_scored"
    paid = m.load(folder / "B/paid-calls.json")
    assert sum(p["phase"] == "correction" for p in paid) == 1
    assert m.load(folder / "B/state.json")["tool_calls"] == 3
    assert all(q["request"]["response_format"] == {"type": "json_object"} for q in paid)


@pytest.mark.parametrize("calls,money", [(7, "0"), (6, "0"), (1, "0.99")])
def test_global_cap_and_future_report_reserve_before_network(tmp_path, calls, money, monkeypatch):
    monkeypatch.setattr(m, "verify_freeze", lambda: "f")
    folder = tmp_path / "B"
    folder.mkdir()
    budget = SharedBudget(call_cap=6)
    budget.records.append({"phase": "planning"})
    ledger = {"calls": calls, "reserved_cny": money, "known_usage_estimated_cny": "0", "stop_reason": None}
    seen = []
    def inner(req):
        seen.append(True)
        return response({})
    transport = m.Transport(folder, budget, ledger, "B", httpx.MockTransport(inner), "f")
    body = {"model": "deepseek-flash", "messages": [{"role": "user", "content": "neutral"}],
        "thinking": {"type": "disabled"}, "response_format": {"type": "json_object"}, "max_tokens": 512}
    with pytest.raises(httpx.TransportError):
        asyncio.run(transport.handle_async_request(httpx.Request("POST", m.ENDPOINT, json=body)))
    assert not seen and ledger["calls"] == calls


def test_cumulative_budget_does_not_reset_between_stages(setup):
    run_a(setup)
    approval, folder = setup
    ledger = m.load(folder / "global-budget.json")
    ledger["execution_kind"] = "authorized_real"
    m.save(folder / "global-budget.json", ledger)
    with pytest.raises(PermissionError):
        asyncio.run(m.execute("B", approval, output=folder, config_loader=config,
            inner_factory=lambda: httpx.MockTransport(lambda r: response({}))))


def test_report_contract_deadline_does_not_reset_for_correction():
    clock = [0.]
    manager = InferenceManager(CompatibleProvider(config(), object()))
    bounded = m.notes.NotesBudgetedManager(manager, SharedBudget(call_cap=6), clock=lambda: clock[0])
    clock[0] = 59.
    assert bounded.request_timeout() == 1.
    clock[0] = 60.
    with pytest.raises(Exception, match="shared_time_budget_insufficient"):
        bounded.request_timeout()
    bounded.reporting = True
    clock[0] = 66.
    with pytest.raises(Exception, match="shared_time_budget_insufficient"):
        bounded.request_timeout()
