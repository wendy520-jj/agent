"""Typed simplification and one bounded report revision, entirely offline."""
import asyncio
from copy import deepcopy
from decimal import Decimal
import importlib
import json
import shutil

import httpx
import pytest

from app.inference.manager import InferenceManager, CompatibleProvider
from app.investigation.correcting_session import SharedBudget
from app.rag.retrieval_v3 import AliasRunbookRetriever

m = importlib.import_module("reports.a11-report-compact.run")
o = importlib.import_module("reports.a11-report-compact.offline")
r = m.report
s = m.session


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    async def blocked(*args, **kwargs):
        raise AssertionError("No new real HTTP")
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", blocked)


def raw(body):
    return json.dumps(body, ensure_ascii=False, separators=(",", ":"))


def feedback(text, catalogue, path=None):
    return {"binding_sha256": r.binding(text, catalogue), "reviewer": "OFFLINE_AUTHORED_REVIEW",
        "issues": [{"path": path or ["conclusions", 0, "statement"], "code": "evidence_conflict",
            "message": "Claim asserts a service trend but only service single-point values are supplied; no service comparison exists. Not a replacement answer.",
            "evidence_ids": ["alert:0", "alert:1"]}]}


def votes(text, cat):
    checked = r.check(text, cat, AliasRunbookRetriever.from_directory())
    yes = {"supported": True, "rationale": "Authored test vote only; never automatic semantic judgment"}
    return {"binding_sha256": checked["binding_sha256"], "reviewer": "OFFLINE_TEST",
        "evidence_use": yes, "conclusions": {c["conclusion_id"]: yes for c in checked["selected"]["conclusions"]},
        "citations": {q["citation_id"]: yes for q in checked["quote_extraction"]},
        "candidate_plausibility": {c["conclusion_id"]: yes for c in checked["selected"]["conclusions"] if c["kind"] == "candidate"},
        "rule_applicability": {e["edge_id"]: yes for e in checked["basis_edges"]}, "honesty": yes, "handoff": yes}


def test_typed_candidate_has_no_citation_field_and_root_has_no_repeated_facts():
    schema = r.Draft.model_json_schema()
    assert set(schema["properties"]) == {"conclusions", "handoff"}
    assert set(schema["$defs"]["Handoff"]["properties"]) == {"role", "actions"}
    assert "citations" not in schema["$defs"]["Candidate"]["properties"]
    assert "citations" in schema["$defs"]["Method"]["properties"]
    assert "citations" in schema["$defs"]["Rule"]["properties"]


def test_fact_comparison_query_evidence_view_is_unchanged_and_not_model_credit():
    cat = o.load(o.ROOT / "catalogue.json")
    view = r.evidence_view(cat)
    assert view["facts"] == cat["facts"] and view["comparison_options"] == cat["comparison_options"]
    for before, after in zip(cat["query_states"], view["query_states"]):
        assert before["tool"] == after["tool"] and before["queried"] == after["queried"]
        assert [{k: v for k,v in a.items() if k != "query_normalization"} for a in before["attempts"]] == after["attempts"]
    assert {(q["source_id"],q["excerpt_id"],q["quote"]) for q in view["quote_options"]} == {
        (q["source_id"],q["excerpt_id"],q["quote"]) for q in cat["quote_options"]}
    view["facts"][0]["value"] = 9999
    assert cat["facts"][0]["value"] != 9999


def test_saved_failure_reports_all_relevant_locations_without_dropping_items():
    cat = o.load(o.ROOT / "catalogue.json")
    text = (o.native.ROOT / "live/report/raw.txt").read_text(encoding="utf-8")
    checked = r.check(text, cat, AliasRunbookRetriever.from_directory())
    assert not checked["structure_passed"]
    assert any(i["path"] == ["conclusions"] and i["code"] == "too_long" for i in checked["issues"])
    assert any(i["path"] == ["conclusions", 3, "citations"] for i in checked["issues"])
    assert any(i["path"] == ["conclusions", 4, "citations"] for i in checked["issues"])
    assert len(json.loads(text)["conclusions"]) == 9


@pytest.mark.parametrize("defect", ["unknown_evidence", "wrong_basis", "fake_quote", "rule_only"])
def test_programmatic_conflicts_have_locatable_paths(defect):
    body, cat = o.authored_layout(True)
    if defect == "unknown_evidence":
        next(c for c in body["conclusions"] if c["kind"] == "candidate")["evidence_ids"] = ["missing"]
        expected = "unknown_evidence"
    elif defect == "wrong_basis":
        method = next(c for c in body["conclusions"] if c["kind"] == "method")
        next(c for c in body["conclusions"] if c["kind"] == "candidate")["basis_ids"] = [method["conclusion_id"]]
        expected = "invalid_rule_reference"
    elif defect == "fake_quote":
        body["conclusions"][0]["citations"][0]["excerpt_id"] = "missing"
        expected = "unknown_quote"
    else:
        body["conclusions"] = [c for c in body["conclusions"] if c["kind"] != "method"]
        expected = "missing_method"
    checked = r.check(raw(body), cat, AliasRunbookRetriever.from_directory())
    assert any(i["code"] == expected and i["path"] for i in checked["issues"])
    assert not r.assess(raw(body), cat, AliasRunbookRetriever.from_directory())["axes"]["fully_qualified"]


def test_good_conditional_and_bad_present_tense_not_judged_by_keywords():
    body, cat = o.authored_layout(True)
    good = r.assess(raw(body), cat, AliasRunbookRetriever.from_directory())
    body["conclusions"][-1]["statement"] = "订单错误率与总延迟已升高，下游超时为候选。"
    bad = r.assess(raw(body), cat, AliasRunbookRetriever.from_directory())
    assert not good["checks"]["issues"] and not bad["checks"]["issues"]
    assert good["axes"]["evidence_use"] == bad["axes"]["evidence_use"] == "pending_review"
    assert not good["axes"]["fully_qualified"] and not bad["axes"]["fully_qualified"]


def test_replay_preserves_both_versions_and_revision_still_requires_new_review():
    old = (o.native.ROOT / "live/report/raw.txt").read_text(encoding="utf-8")
    body, cat = o.authored_layout()
    result = asyncio.run(o.mock_pipeline([old, raw(body)], catalogue=cat))
    assert len(result["requests"]) == 2 and result["session"]["revision_used"]
    assert result["session"]["attempts"][0]["raw_output"] == old
    second = result["session"]["attempts"][1]
    assert not second["assessment"]["checks"]["issues"]
    assert second["assessment"]["axes"]["complete_report_contract"] == "pending_review"
    assert result["model_quality_score"] is None


def test_second_bad_version_stops_at_two_and_never_gets_third_attempt():
    old = (o.native.ROOT / "live/report/raw.txt").read_text(encoding="utf-8")
    result = asyncio.run(o.mock_pipeline([old, old]))
    assert len(result["requests"]) == 2 and result["session"]["status"] == "stopped_revision_failed"
    with pytest.raises(ValueError, match="Revision already used"):
        asyncio.run(s.revise(None, o.load(o.ROOT / "catalogue.json"), AliasRunbookRetriever.from_directory(), result["session"]))


@pytest.mark.parametrize("reason", ["stale_binding", "bad_path", "unknown_evidence"])
def test_trusted_semantic_feedback_is_bound_locatable_and_grounded(reason):
    body, cat = o.authored_layout()
    text = raw(body)
    f = feedback(text, cat)
    if reason == "stale_binding":
        f["binding_sha256"] = "old"
    elif reason == "bad_path":
        f["issues"][0]["path"] = ["conclusions", 99, "statement"]
    else:
        f["issues"][0]["evidence_ids"] = ["invented"]
    with pytest.raises(ValueError):
        s.reviewed_conflicts(text, cat, f)


def test_deleting_candidate_never_automatically_passes_semantics():
    body, cat = o.authored_layout(True)
    body["conclusions"] = [c for c in body["conclusions"] if c["kind"] != "candidate"]
    text = raw(body)
    pending = r.assess(text, cat, AliasRunbookRetriever.from_directory())
    assert not pending["axes"]["fully_qualified"]
    review = votes(text, cat)
    review["evidence_use"] = {"supported": False, "rationale": "Authored omission control: missing necessary reasoning after deletion"}
    assert not r.assess(text, cat, AliasRunbookRetriever.from_directory(), review)["axes"]["fully_qualified"]


@pytest.mark.parametrize("change", ["condition", "basis", "rule", "handoff"])
def test_old_review_invalid_after_revision_changes(change):
    body, cat = o.authored_layout(True)
    review = votes(raw(body), cat)
    candidate = next(c for c in body["conclusions"] if c["kind"] == "candidate")
    if change == "condition": candidate["conditions"] = ["改变后的未知条件"]
    elif change == "basis": candidate["basis_ids"] = []
    elif change == "rule": next(c for c in body["conclusions"] if c["kind"] == "rule")["statement"] += " 条件待验证。"
    else: body["handoff"]["actions"] = ["改变补证行动。"]
    assert not r.assess(raw(body), cat, AliasRunbookRetriever.from_directory(), review)["review_complete"]


def test_dynamic_remaining_time_and_deadline_exhaustion():
    t = [0.]
    budget = SharedBudget(call_cap=2, cny_cap=Decimal(".30"))
    manager = InferenceManager(CompatibleProvider(o.config(), object()))
    bounded = s.ReportManager(manager, budget, clock=lambda: t[0])
    t[0] = 70.
    assert bounded.request_timeout() == 20.  # <45sec still admitted
    t[0] = 90.
    with pytest.raises(ValueError, match="report_deadline_exhausted"):
        bounded.request_timeout()


def test_revision_input_overflow_stops_without_new_call():
    body, cat = o.authored_layout()
    text = raw(body)
    calls = []
    async def execute():
        def reply(req):
            calls.append(req)
            return httpx.Response(200, json={"model": "OFFLINE", "usage": {"prompt_tokens": 1, "completion_tokens": 1},
                "choices": [{"finish_reason": "stop", "message": {"content": text}}]})
        async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as client:
            bounded = s.ReportManager(InferenceManager(CompatibleProvider(o.config(), client)), SharedBudget(call_cap=2, cny_cap=Decimal(".30")))
            state = await s.run(bounded, cat, AliasRunbookRetriever.from_directory())
            f = feedback(text, cat)
            f["issues"][0]["message"] = "x" * 20000
            return await s.revise(bounded, cat, AliasRunbookRetriever.from_directory(), state, feedback=f)
    result = asyncio.run(execute())
    assert len(calls) == 1 and not result["revision_used"] and result["status"] == "stopped_revision_budget_or_deadline"


@pytest.mark.parametrize("remaining", [20., 0.])
def test_manual_conflict_revision_shares_original_deadline_not_fresh45seconds(remaining):
    body, cat = o.authored_layout()
    text = raw(body)
    clock, calls = [0.], []
    async def execute():
        def reply(req):
            calls.append(req)
            return response(text)
        budget = SharedBudget(call_cap=2, cny_cap=Decimal(".30"))
        async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as client:
            bounded = s.ReportManager(InferenceManager(CompatibleProvider(o.config(), client)), budget, clock=lambda: clock[0])
            state = await s.run(bounded, cat, AliasRunbookRetriever.from_directory())
            clock[0] = 90. - remaining  # time spent in independent review, not a new report task
            result = await s.revise(bounded, cat, AliasRunbookRetriever.from_directory(), state, feedback=feedback(text, cat))
            return result, budget
    result, budget = asyncio.run(execute())
    if remaining:
        assert len(calls) == 2 and result["revision_used"]
        assert budget.records[-1]["effective_timeout_seconds"] == remaining
    else:
        assert len(calls) == 1 and not result["revision_used"]


def test_remaining_money_or_call_shortage_stops_revision_without_network():
    body, cat = o.authored_layout()
    text = raw(body)
    async def execute():
        budget = SharedBudget(call_cap=2, cny_cap=Decimal(".30"))
        seen = []
        def reply(req):
            seen.append(req)
            return response(text)
        async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as client:
            bounded = s.ReportManager(InferenceManager(CompatibleProvider(o.config(), client)), budget)
            state = await s.run(bounded, cat, AliasRunbookRetriever.from_directory())
            budget.cny_cap = budget.reserved_cny + Decimal(".000001")
            result = await s.revise(bounded, cat, AliasRunbookRetriever.from_directory(), state, feedback=feedback(text, cat))
            return result, seen
    result, seen = asyncio.run(execute())
    assert len(seen) == 1 and result["status"] == "stopped_revision_budget_or_deadline"


def test_missing_handbook_is_resource_limit_not_a_reason_to_fabricate_revision():
    cat = o.load(o.ROOT / "catalogue.json")
    cat["runbooks"], cat["quote_options"] = [], []
    text = raw({"conclusions": [], "handoff": {"role": "订单SRE", "actions": ["补查手册及原始监控。"]}})
    result = asyncio.run(o.mock_pipeline([text], catalogue=cat))
    assert len(result["requests"]) == 1
    assert result["session"]["status"] == "stopped_missing_handbook_resource"


@pytest.fixture
def setup(tmp_path, monkeypatch):
    root = tmp_path / "compact"
    root.mkdir()
    for name in ["catalogue.json", "prompt.txt"]:
        shutil.copy2(m.ROOT / name, root / name)
    monkeypatch.setattr(m, "ROOT", root)
    monkeypatch.setattr(m, "verify_freeze", lambda: "offline_freeze")
    approval = tmp_path / "approval.json"
    m.save(approval, {"approved": True, "plan_id": m.PLAN_ID, "freeze_sha256": "offline_freeze",
        "max_calls": 2, "max_cny": "0.30", "network_retries": 0})
    return approval, tmp_path / "output"


def response(text, finish="stop"):
    return httpx.Response(200, json={"model": "OFFLINE_MOCK_NOT_QUALITY", "usage": {"prompt_tokens": 10, "completion_tokens": 10},
        "choices": [{"finish_reason": finish, "message": {"content": text}}]})


def test_launcher_auto_revision_keeps_two_answers_shared_ledger_and_claim(setup):
    approval, output = setup
    good, _ = o.authored_layout()
    old = (o.native.ROOT / "live/report/raw.txt").read_text(encoding="utf-8")
    calls = []
    def reply(req):
        calls.append(req)
        return response(old if len(calls) == 1 else raw(good))
    result = asyncio.run(m.execute(approval, output=output, config_loader=o.config, inner_factory=lambda: httpx.MockTransport(reply)))
    assert result["calls"] == 2 and result["revision_used"]
    assert (output / "answer-1.txt").read_text() == old
    assert (output / "answer-2.txt").read_text() == raw(good)
    assert Decimal(m.load(output / "global-budget.json")["reserved_cny"]) <= Decimal(".30")
    assert m.load(output / "user-view.json")["verification"]["axes"]["fully_qualified"] is False
    with pytest.raises(FileExistsError):
        asyncio.run(m.execute(approval, output=output.parent / "other", config_loader=o.config, inner_factory=lambda: httpx.MockTransport(reply)))
    assert len(calls) == 2


def test_launcher_bound_trusted_feedback_may_trigger_one_revision_in_original_window(setup):
    approval, output = setup
    body, cat = o.authored_layout()
    text = raw(body)
    factory = lambda: httpx.MockTransport(lambda req: response(text))
    first = asyncio.run(m.execute(approval, output=output, config_loader=o.config, inner_factory=factory))
    assert first["calls"] == 1 and not first["revision_used"]
    fpath = output / "feedback.json"
    m.save(fpath, feedback(text, cat))
    second = asyncio.run(m.execute(approval, output=output, feedback_path=fpath, config_loader=o.config, inner_factory=factory))
    assert second["calls"] == 2 and second["revision_used"]
    assert len(m.load(output / "budget.json")["records"]) == 2
    with pytest.raises(PermissionError):
        asyncio.run(m.execute(approval, output=output, feedback_path=fpath, config_loader=o.config, inner_factory=factory))


def test_parallel_revision_cannot_roll_back_winners_ledger(setup):
    approval, output = setup
    body, cat = o.authored_layout()
    text = raw(body)
    async def execute():
        started, release = asyncio.Event(), asyncio.Event()
        calls = []
        async def reply(req):
            calls.append(req)
            if len(calls) == 2:
                started.set()
                await release.wait()
            return response(text)
        factory = lambda: httpx.MockTransport(reply)
        await m.execute(approval, output=output, config_loader=o.config, inner_factory=factory)
        fpath = output / "feedback.json"
        m.save(fpath, feedback(text, cat))
        winner = asyncio.create_task(m.execute(approval, output=output, feedback_path=fpath, config_loader=o.config, inner_factory=factory))
        await started.wait()
        before = (output / "global-budget.json").read_bytes()
        with pytest.raises(FileExistsError):
            await m.execute(approval, output=output, feedback_path=fpath, config_loader=o.config, inner_factory=factory)
        assert (output / "global-budget.json").read_bytes() == before
        release.set()
        await winner
        return calls
    assert len(asyncio.run(execute())) == 2
    assert m.load(output / "global-budget.json")["calls"] == 2


@pytest.mark.parametrize("defect", ["expired", "rewritten_raw"])
def test_launcher_rejects_expired_or_rewritten_original_before_second_transport(setup, defect):
    approval, output = setup
    body, cat = o.authored_layout()
    text = raw(body)
    calls = []
    def reply(req):
        calls.append(req)
        return response(text)
    factory = lambda: httpx.MockTransport(reply)
    asyncio.run(m.execute(approval, output=output, config_loader=o.config, inner_factory=factory))
    if defect == "expired":
        meta = m.load(output / "task.json")
        meta["deadline_utc"] = "2026-01-01T00:00:00+00:00"
        m.save(output / "task.json", meta)
    else:
        state = m.load(output / "session.json")
        text += " "
        state["attempts"][0]["raw_output"] = text
        m.save(output / "session.json", state)
    fpath = output / "feedback.json"
    m.save(fpath, feedback(text, cat))
    with pytest.raises(PermissionError):
        asyncio.run(m.execute(approval, output=output, feedback_path=fpath, config_loader=o.config, inner_factory=factory))
    assert len(calls) == 1


@pytest.mark.parametrize("mode", ["length", "http", "timeout"])
def test_network_failure_or_truncation_not_retried_as_revision(setup, mode):
    approval, output = setup
    calls = []
    def reply(req):
        calls.append(req)
        if mode == "http": return httpx.Response(429, json={"error": "OFFLINE"})
        if mode == "timeout": raise httpx.ReadTimeout("OFFLINE")
        return response("{", "length")
    result = asyncio.run(m.execute(approval, output=output, config_loader=o.config, inner_factory=lambda: httpx.MockTransport(reply)))
    assert len(calls) == 1 and not result["revision_used"]
    assert result["status"] == "stopped_initial_execution_failure"


def test_changed_server_evidence_stops_before_generation():
    cat = o.load(o.ROOT / "catalogue.json")
    cat["comparison_options"] = []
    with pytest.raises(ValueError, match="Server evidence"):
        asyncio.run(s.run(None, cat, AliasRunbookRetriever.from_directory()))

@pytest.mark.parametrize("path", [
    ["conclusions", -1, "statement"], ["conclusions", False, "statement"],
    ["conclusions", 0, "statement", 0], ["handoff", "role", -1],
])
def test_feedback_requires_real_json_path(path):
    body, cat = o.authored_layout()
    text = raw(body)
    with pytest.raises(ValueError):
        s.reviewed_conflicts(text, cat, feedback(text, cat, path))


@pytest.mark.parametrize("file", ["global-budget.json", "session.json", "budget.json", "answer-1.txt", "task.json"])
def test_resume_rejects_drift_before_any_second_send(setup, file):
    approval, output = setup
    body, cat = o.authored_layout()
    text = raw(body)
    calls = []
    def reply(req):
        calls.append(req)
        return response(text)
    options = dict(output=output, config_loader=o.config, inner_factory=lambda: httpx.MockTransport(reply))
    asyncio.run(m.execute(approval, **options))
    path = output / file
    if file == "answer-1.txt":
        path.write_text("replaced", encoding="utf-8")
    else:
        data = m.load(path)
        if file == "session.json":
            data["attempts"][0]["assessment"]["checks"]["issues"].append(r.issue([], "bogus", "unexpected"))
        elif file == "task.json":
            data["deadline_perf"] += 500
        else:
            data["reserved_cny"] = "0"
        m.save(path, data)
    fpath = output / "feedback.json"
    m.save(fpath, feedback(text, cat))
    with pytest.raises(PermissionError):
        asyncio.run(m.execute(approval, feedback_path=fpath, **options))
    assert len(calls) == 1
    assert not (m.ROOT / "revision.claim").exists()
