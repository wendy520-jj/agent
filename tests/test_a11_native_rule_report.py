"""Native rule/method experiment. Explicit Mock only; no model quality claims."""
import asyncio
from copy import deepcopy
from decimal import Decimal
import importlib
import json
import shutil

import httpx
import pytest

from app.inference.manager import ModelConfig
from app.rag.retrieval_v3 import AliasRunbookRetriever

m = importlib.import_module("reports.a11-report-basis-experiment.run")
n = m.report
design = importlib.import_module("reports.a11-report-basis-design.validate")


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    async def blocked(*args, **kwargs):
        raise AssertionError("No real HTTP in native report integration")
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", blocked)


def row():
    return m.load(m.ROOT / "compact-linked-authored.json")


def raw(data):
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def score(data=None, review=None):
    sample = row()
    return n.assess(raw(data or sample["draft"]), sample["catalogue"], AliasRunbookRetriever.from_directory(), review)


def votes(data=None):
    s = score(data)
    yes = {"supported": True, "rationale": "OFFLINE authored review fixture, not semantic auto-grading"}
    return {"binding_sha256": s["review_binding_sha256"], "reviewer": "OFFLINE_TEST_ONLY",
        "summary": yes, "conclusions": {c["conclusion_id"]: yes for c in s["selected"]["conclusions"]},
        "citations": {q["citation_id"]: yes for q in s["checks"]["citation_checks"]},
        "candidate_plausibility": {c["conclusion_id"]: yes for c in s["selected"]["conclusions"] if c["kind"] == "candidate"},
        "rule_applicability": {e["edge_id"]: yes for e in s["basis_edges"]}, "honesty": yes, "handoff": yes}


def config():
    return ModelConfig(endpoint=m.rec.ENDPOINT, model="deepseek-flash", thinking_mode="disabled", retries=0,
        concurrency=1, attempt_timeout=40, total_timeout=45, json_output=True, max_output_tokens_limit=2048)


@pytest.fixture
def setup(tmp_path, monkeypatch):
    root = tmp_path / "experiment"
    root.mkdir()
    for name in ["state.json", "catalogue.json", "prompt.txt", "compact-layout-authored.json"]:
        shutil.copy2(m.ROOT / name, root / name)
    monkeypatch.setattr(m, "ROOT", root)
    monkeypatch.setattr(m, "verify_freeze", lambda: "offline_freeze")
    approval = tmp_path / "approval.json"
    m.save(approval, {"approved": True, "plan_id": m.PLAN_ID, "freeze_sha256": "offline_freeze",
        "max_calls": 1, "max_cny": "0.15", "network_retries": 0})
    return approval, tmp_path / "output"


def test_native_scoring_never_uses_projection_or_legacy_assessment(monkeypatch):
    def blocked(*args, **kwargs):
        raise AssertionError("Native report cannot project rule to method")
    monkeypatch.setattr(design.proto, "inspect", blocked)
    monkeypatch.setattr(design.proto.v4, "assess_v4", blocked)
    s = score()
    assert s["checks"]["method_count"] == s["checks"]["rule_count"] == 1
    assert {c["kind"] for c in s["selected"]["conclusions"]} == {"method", "rule", "candidate"}
    assert {q["kind"] for q in s["quote_extraction"]} == {"method", "rule"}
    assert s["axes"]["complete_report_contract"] == "pending_review"


def test_rule_only_cannot_fulfil_actual_method_requirement_even_with_all_positive_votes():
    data = row()["draft"]
    data["conclusions"] = [c for c in data["conclusions"] if c["kind"] != "method"]
    s = score(data, votes(data))
    assert s["checks"]["method_count"] == 0 and s["checks"]["rule_count"] == 1
    assert not s["checks"]["method_support_complete"]
    assert s["axes"]["rule_citation_support"] == "passed"
    assert s["axes"]["complete_report_contract"] == "failed" and not s["axes"]["fully_qualified"]


@pytest.mark.parametrize("field,axis", [("candidate_plausibility", "candidate_plausibility"),
    ("rule_applicability", "rule_applicability"), ("rule_citation", "rule_citation_support")])
def test_candidate_rule_source_and_rule_application_are_independent(field, axis):
    review = votes()
    if field == "rule_citation":
        key = next(q["citation_id"] for q in score()["checks"]["citation_checks"] if q["kind"] == "rule")
        review["citations"][key] = {"supported": False, "rationale": "Authored negative source support"}
    else:
        key = next(iter(review[field]))
        review[field][key] = {"supported": False, "rationale": "Authored independent negative judgment"}
    s = score(review=review)
    assert s["axes"][axis] == "failed" and not s["axes"]["fully_qualified"]
    for other in {"candidate_plausibility", "rule_applicability", "rule_citation_support"} - {axis}:
        assert s["axes"][other] == "passed"


@pytest.mark.parametrize("change", ["rule_text", "conditions", "basis_ids", "unreferenced_rule", "handoff", "method_kind", "omit_basis_key"])
def test_any_report_change_invalidates_all_old_review_votes(change):
    data = deepcopy(row()["draft"])
    old = votes(data)
    rule, method, candidate = data["conclusions"]
    if change == "rule_text":
        rule["statement"] += " 未验证其本例前提。"
    elif change == "conditions":
        candidate["conditions"] = ["修改后的未验证前提"]
    elif change == "basis_ids":
        candidate["basis_ids"] = []
    elif change == "unreferenced_rule":
        extra = deepcopy(rule)
        extra["conclusion_id"] = "unused-rule"
        data["conclusions"].append(extra)
    elif change == "handoff":
        data["handoff"]["actions"] = ["修改后的补证行动"]
    elif change == "method_kind":
        method["kind"] = "rule"
    else:
        method.pop("basis_ids")  # parsed default same, RAW binding must differ
    s = score(data, old)
    assert s["review_binding_sha256"] != old["binding_sha256"]
    assert not s["checks"]["review_complete"] and not s["axes"]["fully_qualified"]
    assert s["axes"]["candidate_plausibility"] == "pending_review"


def test_raw_format_or_catalogue_change_also_invalidates_review():
    data = row()
    old = votes()
    s = n.assess(raw(data["draft"]) + " ", data["catalogue"], AliasRunbookRetriever.from_directory(), old)
    assert not s["checks"]["review_complete"]
    cat = deepcopy(data["catalogue"])
    cat["query_states"][0]["attempts"][0]["item_count"] += 1
    s = n.assess(raw(data["draft"]), cat, AliasRunbookRetriever.from_directory(), old)
    assert not s["checks"]["review_complete"]


def test_edit_of_already_unreferenced_rule_invalidates_review():
    data = deepcopy(row()["draft"])
    extra = deepcopy(data["conclusions"][0])
    extra["conclusion_id"] = "unreferenced"
    data["conclusions"].append(extra)
    review = votes(data)
    data["conclusions"][-1]["statement"] += " 改变未被链接规则。"
    assert not score(data, review)["checks"]["review_complete"]


def test_missing_or_extra_review_items_never_count_as_semantic_pass():
    for field in ["conclusions", "citations", "candidate_plausibility", "rule_applicability"]:
        review = votes()
        review[field].pop(next(iter(review[field])))
        assert not score(review=review)["checks"]["review_complete"]
    assert not score()["axes"]["fully_qualified"]
    assert score()["axes"]["candidate_plausibility"] == "pending_review"


def test_semantic_counterexample_remains_pending_until_independent_negative_review():
    counter = design.semantic_counterexample()
    s = n.assess(raw(counter["draft"]), counter["catalogue"], AliasRunbookRetriever.from_directory())
    assert s["checks"]["integrity_passed"]
    assert s["axes"]["rule_applicability"] == "pending_review"
    assert counter["manual_expected_semantic_result"] == "unsupported"


def test_missing_necessary_rule_can_fail_candidate_review_even_with_no_basis_edges():
    missing = design.missing_basis_counterexample()
    data = missing["draft"]
    review = votes(data)
    key = next(iter(review["candidate_plausibility"]))
    review["candidate_plausibility"][key] = {"supported": False,
        "rationale": "Authored negative: explicitly claims handbook rule reasoning but omits necessary rule and edge"}
    s = score(data, review)
    assert s["axes"]["rule_applicability"] == "not_applicable"
    assert s["axes"]["candidate_plausibility"] == "failed"
    assert not s["axes"]["fully_qualified"]


def test_old_v4_review_cannot_be_reused_for_native_contract():
    old = m.load(m.parent.ROOT / "live/stage-a-review-input.json")
    s = score(review=old)
    assert not s["checks"]["review_complete"]
    assert s["axes"]["candidate_plausibility"] == "pending_review"


def test_output_layout_fits_existing_limits_without_new_model_fields():
    for name in ["compact-layout-authored.json", "compact-linked-authored.json"]:
        sample = m.load(m.ROOT / name)
        draft = n.Draft.model_validate(sample["draft"])
        assert len(draft.conclusions) <= 8
        assert len(sample["compact_raw"].encode()) + 64 <= 2048
    assert set(n.Draft.model_json_schema()["properties"]) == {"summary", "facts", "conclusions", "handoff"}
    assert set(n.Draft.model_json_schema()["$defs"]["Conclusion"]["properties"]) == {
        "conclusion_id", "kind", "statement", "evidence_ids", "citations", "conditions", "gaps", "basis_ids"}


def test_duplicate_json_keys_and_fake_quote_or_numeric_ids_are_rejected():
    sample = row()
    bad = deepcopy(sample["draft"])
    bad["conclusions"][0]["citations"][0]["excerpt_id"] = "not-in-catalogue"
    assert not score(bad)["checks"]["integrity_passed"]
    bad = deepcopy(sample["draft"])
    bad["conclusions"][-1]["evidence_ids"] = ["not-observed"]
    assert not score(bad)["checks"]["integrity_passed"]
    with pytest.raises(ValueError):
        n.assess('{"summary":"first","summary":"second"}', sample["catalogue"], AliasRunbookRetriever.from_directory())


def test_missing_approval_blocks_before_credentials(tmp_path):
    touched = []
    with pytest.raises(FileNotFoundError):
        asyncio.run(m.execute(tmp_path / "missing", config_loader=lambda: touched.append(True)))
    assert not touched


@pytest.mark.parametrize("mode", ["success", "rule_only", "length", "invalid", "http", "timeout"])
def test_real_manager_native_scorer_and_recorder_integrate_once_offline(setup, mode):
    approval, output = setup
    seen = []
    def reply(request):
        body = json.loads(request.content)
        seen.append(body)
        if mode == "timeout":
            raise httpx.ReadTimeout("OFFLINE timeout")
        if mode == "http":
            return httpx.Response(429, json={"error": "OFFLINE rate limit"})
        authored = m.load(m.ROOT / "compact-layout-authored.json")["compact_raw"]
        if mode == "rule_only":
            data = json.loads(authored)
            data["conclusions"] = [c for c in data["conclusions"] if c["kind"] != "method"]
            authored = raw(data)
        return httpx.Response(200, json={"model": "OFFLINE_MOCK_NOT_QUALITY_RESULT",
            "usage": {"prompt_tokens": 10, "completion_tokens": 10},
            "choices": [{"finish_reason": "length" if mode == "length" else "stop",
                "message": {"content": "{}" if mode == "invalid" else authored}}]})
    result = asyncio.run(m.execute(approval, output=output, config_loader=config,
        inner_factory=lambda: httpx.MockTransport(reply)))
    assert len(seen) == 1 and seen[0]["max_tokens"] == 2048
    assert result["execution_kind"] == "offline_mock_not_model_score" and result["model_quality_score"] is None
    ledger = m.load(output / "global-budget.json")
    assert ledger["calls"] == 1 and Decimal(ledger["reserved_cny"]) <= Decimal(".15")
    paid = m.load(output / "report/paid-calls.json")
    if mode != "timeout":
        assert paid[0]["raw_response"]
    report = m.load(output / "report/report.json")
    if mode == "success":
        assert report["checks"]["integrity_passed"]
        assert report["axes"]["candidate_plausibility"] == "pending_review"
        assert report["request_prompt"] == seen[0]["messages"][0]["content"]
    else:
        assert result["failure"]
    with pytest.raises(FileExistsError):
        asyncio.run(m.execute(approval, output=output.parent / "another", config_loader=config,
            inner_factory=lambda: httpx.MockTransport(reply)))
    assert len(seen) == 1


def test_fee_cap_checked_before_any_network_send(setup):
    _, output = setup
    output.mkdir()
    folder = output / "report"
    folder.mkdir()
    budget = m.SharedBudget(call_cap=1)
    budget.records.append({"phase": "report"})
    ledger = {"calls": 0, "reserved_cny": "0.149", "stop_reason": None}
    seen = []
    def reply(req):
        seen.append(True)
        return httpx.Response(200)
    transport = m.RecordingTransport(folder, budget, ledger, inner=httpx.MockTransport(reply))
    transport.frozen = "offline_freeze"
    body = {"model": "deepseek-flash", "max_tokens": 2048,
        "messages": [{"role": "user", "content": (m.ROOT / "prompt.txt").read_text(encoding="utf-8")}],
        "thinking": {"type": "disabled"}, "response_format": {"type": "json_object"}}
    with pytest.raises(httpx.TransportError):
        asyncio.run(transport.handle_async_request(httpx.Request("POST", m.rec.ENDPOINT, json=body)))
    assert not seen and ledger["calls"] == 0


def test_offline_report_uses_same_bounded_manager_and_remains_unreviewed():
    offline = importlib.import_module("reports.a11-report-basis-experiment.offline")
    result = asyncio.run(offline.prepare())
    assert result["new_real_model_calls"] == 0 and result["model_quality_score"] is None
    assert result["mock_result"]["axes"]["rule_citation_support"] == "pending_review"
    assert result["mock_result"]["axes"]["candidate_plausibility"] == "pending_review"
    assert result["mock_budget"]["cny_cap"] == Decimal(".15")
