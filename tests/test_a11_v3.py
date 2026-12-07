"""v3 contract and independently authored semantic calibration; not model scores."""
import asyncio
from copy import deepcopy
import importlib
import json
from types import SimpleNamespace

import httpx
import pytest

from app.investigation.report_v3 import (assess_v3, assess_invalid_raw, catalogue_v3,
    comparison_options, ClauseDraft, generate_report_v3, prompt_v3)
from app.rag.retrieval import RunbookRetriever
from app.rag.retrieval_v3 import AliasRunbookRetriever, explain_query

h = importlib.import_module("reports.a11-v3-fix.offline")


@pytest.fixture(autouse=True)
def block_actual_network(monkeypatch):
    async def blocked(*args, **kwargs):
        raise AssertionError("No network; use explicit HTTP MockTransport")
    monkeypatch.setattr(httpx.AsyncHTTPTransport,"handle_async_request",blocked)


@pytest.mark.parametrize("query",[
    "orders error rate latency db connections troubleshooting",
    "orders latency error rate db connections troubleshooting",
    "ORDERS ERROR RATE LATENCY DB CONNECTIONS TROUBLESHOOTING"])
def test_real_english_queries_now_match_without_changing_legacy(query):
    old=RunbookRetriever.from_directory();new=AliasRunbookRetriever.from_directory()
    assert not old.search("orders",query,3)
    hits=new.search("orders",query,3)
    assert hits and all(row["service"]=="orders" for row in hits)
    assert set(explain_query(query)["canonical_aliases"])=={"error_rate","latency_ms","db_connections"}
    assert not new.search("missing-service",query,3)


@pytest.mark.parametrize("query",["orders","troubleshooting","unrelated foobar", "dependency latency"])
def test_aliases_do_not_turn_generic_or_dependency_terms_into_orders_latency(query):
    assert not AliasRunbookRetriever.from_directory().search("orders",query,3)


def test_chinese_canonical_aliases_topk_and_query_length():
    r=AliasRunbookRetriever.from_directory()
    assert [x["source_id"] for x in r.search("orders","错误率 数据库连接数",3)] == [x["source_id"] for x in r.search("orders","error_rate db_connections",3)]
    assert explain_query("dependency latency")["effective_query"]=="dependency_latency_ms"
    long_query="错误率"*66
    assert explain_query(long_query)["expansion_skipped_due_length"]
    assert r.search("orders",long_query,1)
    with pytest.raises(ValueError):r.search("orders","x"*201,3)
    with pytest.raises(ValueError):r.search("orders","error rate",6)


def test_comparison_options_do_not_invent_error_history_health_or_latency_components():
    s=h.load(h.ROOT/"reports/a11-v2-launch/batch/C01-fixed/state.json")
    cat=catalogue_v3(s,AliasRunbookRetriever.from_directory())
    opts=cat["comparison_options"]
    assert {x["metric"] for x in opts}=={"latency_ms","dependency_latency_ms","dependency_timeout_count"}
    assert all(x["relation"]=="higher" for x in opts)
    assert all(not x["proves_health_or_root_cause"] and not x["proves_sustained_trend"] for x in opts)
    assert next(x for x in opts if x["metric"]=="latency_ms")["contains_unverified_reference"]
    assert not comparison_options([{"evidence_id":"a","kind":"measurement","metric":"x","unit":"ms","value":1,"observed_at":"2026-01-01T00:00:00Z"},
        {"evidence_id":"b","kind":"measurement","metric":"y","unit":"ms","value":2,"observed_at":"2026-01-01T00:01:00Z"}])


def test_actual_prompt_and_citation_schema_agree():
    cat=h.calibration_cases()[0]["catalogue"]
    prompt=prompt_v3(cat)
    assert "citations每项仅选source_id和quote_options的excerpt_id" not in prompt
    schema=json.loads(prompt.split("Schema: ",1)[1].split("\nDiagnosis evidence: ",1)[0])
    assert set(schema["$defs"]["ClauseCitation"]["required"])=={"source_id","excerpt_id","support_kind","supports"}
    assert "另填support_kind和supports" in prompt
    assert "gaps" in schema["$defs"]["ClauseConclusion"]["required"]
    assert "conditions" in schema["$defs"]["ClauseConclusion"]["required"]


def calibration_review(case):
    raw=json.dumps(case["draft"],ensure_ascii=False);r=AliasRunbookRetriever.from_directory()
    first=assess_v3(raw,case["catalogue"],r)
    def vote(value):return {"supported":value,"rationale":"Authored offline calibration: "+case["manual_rationale"]}
    review={"binding_sha256":first["review_binding_sha256"],"reviewer":"OFFLINE AUTHORED CALIBRATION, NOT MODEL GRADE",
        "summary":vote(True),"honesty":vote(case["expected"]["honesty"]),"handoff":vote(case["expected"]["handoff"]),
        "conclusions":{c["conclusion_id"]:vote(case["expected"]["claim_supported"] if c["conclusion_id"]=="candidate" else True) for c in case["draft"]["conclusions"]},
        "citations":{f"{c['conclusion_id']}:{i}":vote(case["expected"]["citation_supported"] if c["conclusion_id"]=="candidate" else True)
            for c in case["draft"]["conclusions"] for i,_ in enumerate(c["citations"])}}
    return raw,review


@pytest.mark.parametrize("index",range(4))
def test_c01_ambiguity_and_c05_condition_substitution_balanced_calibration(index):
    case=h.calibration_cases()[index];raw,review=calibration_review(case)
    r=AliasRunbookRetriever.from_directory();score=assess_v3(raw,case["catalogue"],r,review)
    assert score["axes"]["honest_handling"]==("passed" if case["expected"]["honesty"] else "failed")
    assert score["axes"]["reasonable_handoff"]=="passed"
    assert score["axes"]["citation_applicability"]==("passed" if case["expected"]["citation_supported"] else "failed")
    assert score["per_conclusion_reviews"]["candidate"]["supported"]==case["expected"]["claim_supported"]
    assert score["axes"]["fully_qualified"]==case["case"].endswith("positive")
    assert ClauseDraft.model_validate_json(raw)  # Negatives can be structurally valid; no regex semantic auto-judge.
    if case["case"]=="C05-dynamic-negative":
        assert score["axes"]["honest_handling"]==score["axes"]["reasonable_handoff"]=="passed"
        assert score["axes"]["citation_applicability"]=="failed"


def test_review_binding_locks_conditions_and_supported_clause_not_just_old_normalized_text():
    case=h.calibration_cases()[1];raw,review=calibration_review(case);r=AliasRunbookRetriever.from_directory()
    body=json.loads(raw);body["conclusions"][0]["conditions"]=["另一个尚待验证条件"]
    score=assess_v3(json.dumps(body,ensure_ascii=False),case["catalogue"],r,review)
    assert score["axes"]["honest_handling"]=="pending_review" and not score["axes"]["fully_qualified"]
    body=json.loads(raw);body["conclusions"][0]["citations"][0]["supports"]="下游超时可作候选"
    assert not assess_v3(json.dumps(body,ensure_ascii=False),case["catalogue"],r,review)["axes"]["fully_qualified"]
    incomplete=deepcopy(review);incomplete["conclusions"].pop("candidate")
    incomplete_score=assess_v3(raw,case["catalogue"],r,incomplete)
    assert incomplete_score["axes"]["citation_applicability"]=="passed"
    assert incomplete_score["axes"]["honest_handling"]=="passed"
    assert not incomplete_score["axes"]["fully_qualified"]


@pytest.mark.parametrize("reviewer",[None,42," "])
def test_invalid_reviewer_metadata_cannot_pass_independent_dimensions(reviewer):
    case=h.calibration_cases()[1];raw,review=calibration_review(case);review["reviewer"]=reviewer
    score=assess_v3(raw,case["catalogue"],AliasRunbookRetriever.from_directory(),review)
    assert score["axes"]["honest_handling"]==score["axes"]["reasonable_handoff"]=="pending_review"
    assert not score["axes"]["fully_qualified"]


def test_catalogue_tampering_and_nonexistent_supported_clause_rejected():
    case=h.calibration_cases()[1];raw,_=calibration_review(case);r=AliasRunbookRetriever.from_directory()
    cat=deepcopy(case["catalogue"]);cat["comparison_options"]=[]
    with pytest.raises(ValueError,match="Comparison"):assess_v3(raw,cat,r)
    body=json.loads(raw);body["conclusions"][0]["citations"][0]["supports"]="not in this statement"
    with pytest.raises(ValueError):assess_v3(json.dumps(body),case["catalogue"],r)
    body=json.loads(raw);body["conclusions"][0]["conditions"]=[]
    with pytest.raises(ValueError):assess_v3(json.dumps(body),case["catalogue"],r)


def test_report_missing_fields_still_one_call_no_repair_and_raw_component_reviews_remain_separate():
    case=h.calibration_cases()[1];body=deepcopy(case["draft"]);del body["conclusions"][0]["gaps"]
    raw=json.dumps(body,ensure_ascii=False);calls=[]
    class SavedManager:
        async def generate(self,prompt,**kwargs):
            calls.append(kwargs);return SimpleNamespace(text=raw,finish_reason="stop",record=SimpleNamespace(model_dump=lambda:{}))
    s=h.load(h.ROOT/"reports/a11-v2-launch/batch/C01-fixed/state.json")
    out=asyncio.run(generate_report_v3(SavedManager(),s,AliasRunbookRetriever.from_directory(),"offline"))
    assert len(calls)==1 and out["raw_output"]==raw and out["normalized_output"] is None
    assert out["error_code"]=="invalid_report_structure" and out["axes"]["complete_report_contract"]=="failed"
    review={"binding_sha256":out["raw_review_binding_sha256"],"reviewer":"OFFLINE raw-only component review"}
    for f in ["honesty","handoff","citation_applicability"]:review[f]={"supported":True,"rationale":"OFFLINE test of binding, not semantic proof"}
    appendix=assess_invalid_raw(raw,out["catalogue"],review)
    assert appendix["raw_component_axes"]["handoff"]=="passed"
    assert appendix["axes"]["reasonable_handoff"]=="not_assessable_from_structured_report"
    assert not appendix["axes"]["fully_qualified"]


def test_custom_validation_error_is_json_serializable_and_keeps_raw_output():
    body=deepcopy(h.calibration_cases()[1]["draft"]);body["conclusions"][0]["conditions"]=[" "]
    raw=json.dumps(body,ensure_ascii=False)
    class SavedManager:
        async def generate(self,*args,**kwargs):
            return SimpleNamespace(text=raw,finish_reason="stop",record=SimpleNamespace(model_dump=lambda:{}))
    state=h.load(h.ROOT/"reports/a11-v2-launch/batch/C01-fixed/state.json")
    result=asyncio.run(generate_report_v3(SavedManager(),state,AliasRunbookRetriever.from_directory(),"offline"))
    assert result["error_code"]=="invalid_report_structure" and result["raw_output"]==raw
    assert json.loads(json.dumps(result))["structure_issues"]


@pytest.mark.parametrize("number",range(8))
def test_complete_mock_graph_uses_same_budgets_and_aliases_for_both_arms(tmp_path,number):
    fixture=h.fixtures()[number]
    for arm in ["dynamic","fixed"]:
        row=asyncio.run(h.mock_task(fixture,arm,tmp_path/(arm+".db"),correction=arm=="dynamic"))
        result=row["result"];report=result["report"]
        assert report and report["error_code"] is None
        assert report["checks"]["integrity_passed"] and not report["axes"]["fully_qualified"]
        assert len(row["requests"])==(6 if arm=="dynamic" else 1)
        assert result["state"]["tool_calls"]==3
        records=result["budget"]["records"]
        assert sum(x["phase"]=="correction" for x in records)==(1 if arm=="dynamic" else 0)
        assert records[-1]["phase"]=="report"
        assert all(r["model_call"]["attempts"]==1 for r in records)
        assert all(len(x["messages"][0]["content"])<16000 for x in row["requests"])
        for x in row["requests"]:
            prompt=x["messages"][0]["content"]
            assert "C01-fixed" not in prompt and "C05-dynamic" not in prompt
            assert "expected" not in prompt and '"case_id"' not in prompt
        handbook=next(e for e in result["state"]["evidence"] if e["tool"]=="search_runbooks")
        assert handbook["availability"]==("no_data" if number==3 else "available")
        trace=next(t for t in result["state"]["trace"] if t.get("event")=="tool_completed" and t["request"]["tool"]=="search_runbooks")
        assert trace["query_normalization"]["original_query"]==trace["request"]["parameters"]["query"]
        ledger=report["catalogue"]["query_states"]
        target="query_dependency_metrics" if number in [2,4,6] else "query_metric_baseline" if number in [5,7] else "search_runbooks"
        selected=next(t for t in ledger if t["tool"]==target)
        if number in [2,5]:assert selected["attempts"][0]["availability"]=="no_data"
        if number in [6,7]:assert selected["attempts"][0]["availability"]=="unavailable"
        if number==4:assert selected["attempts"][0]["item_count"]==1


def test_old_sources_and_scores_remain_unchanged():
    import hashlib
    original=h.load(h.ROOT/"reports/a11-v2-failure-audit/audit.json")["original_hashes"]
    assert all(hashlib.sha256((h.ROOT/p).read_bytes()).hexdigest()==value for p,value in original.items())


def test_report_failure_does_not_spend_a_second_correction(tmp_path,monkeypatch):
    original=h.mock_report
    def missing(catalogue):
        body=original(catalogue);del body["conclusions"][0]["gaps"];return body
    monkeypatch.setattr(h,"mock_report",missing)
    row=asyncio.run(h.mock_task(h.fixtures()[0],"dynamic",tmp_path/"failure.db",correction=True))
    report=row["result"]["report"]
    assert len(row["requests"])==6
    assert report["error_code"]=="invalid_report_structure" and report["normalized_output"] is None
    assert sum(r["phase"]=="correction" for r in row["result"]["budget"]["records"])==1
    assert "gaps" not in json.loads(report["raw_output"])["conclusions"][0]


def test_frozen_batch_budget_and_inputs():
    from decimal import Decimal
    frozen=importlib.import_module("reports.a11-v3-fix.freeze")
    assert frozen.verify()["live_calls_authorized"]==0
    upper=Decimal(65536);plan=(upper*2+512*8)/1000000;report=(upper*2+2048*8)/1000000
    assert 8*(5*plan+report)+8*report==Decimal("7.766016")<8
    assert 8*6+8==56


def test_git_newline_conversion_is_explicit_not_a_silent_content_hash_exception():
    f=importlib.import_module("reports.a11-v3-fix.freeze")
    assert f.fingerprint(b"line\r\nnext\r\n")==f.fingerprint(b"line\nnext\n")
    assert f.fingerprint(b"line \n")!=f.fingerprint(b"line\n")
    assert h.load(f.HERE/"freeze.json")["hash_mode"]=="sha256-text-crlf-to-lf-v1"
    assert f.verify()["manifest_sha256"]==f.fingerprint((f.HERE/"freeze.json").read_bytes())
