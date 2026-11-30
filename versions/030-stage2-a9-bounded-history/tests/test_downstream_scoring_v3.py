import json
from copy import deepcopy
from pathlib import Path

import pytest

from app.inference.downstream_contract_v3 import format_example, prepare_v3
from app.inference.downstream_scoring_v3 import assess_v3, frozen_retriever, main, observations_from_input
from app.rag.retrieval import RUNBOOK_DIR, RunbookRetriever


ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def case():
    original = json.loads((ROOT / "reports/a7-deepseek-20261129/downstream-timeout.json").read_text(encoding="utf-8"))
    evidence = deepcopy(original["evidence"])
    retriever = RunbookRetriever.from_directory()
    evidence["runbooks"] = retriever.search("orders", "下游超时 依赖调用耗时 超时次数 trace_id dependency span", 5)
    body = format_example()
    cite = {"source_id": "orders-downstream#checks", "quote": "检查故障时间窗内的依赖调用耗时、超时次数和依赖服务状态。"}
    body["citations"], body["citation_gaps"] = [cite], []
    body["candidate_causes"][0]["cause"] = "疑似下游超时"
    body["conclusions"][0]["statement"] = "输入记录订单指标和补充依赖观测，均为手工模拟回放。"
    body["conclusions"][1]["statement"] = "仅提出候选，尚未验证请求关联。"
    body["conclusions"][1]["gaps"] = ["缺少同一请求和时间窗关联。"]
    body["conclusions"][2].update(statement="继续检查依赖耗时、超时次数和依赖状态。",
                                 runbook_citations=[cite], gaps=[])
    body["conclusions"][3]["statement"] = "输入缺少依赖内部状态与完整调用链，本例尚未确诊。"
    body["diagnosis_summary"] = "已有部分依赖观测，可以提出候选，仍需关联调查；不是已确认根因。"
    return evidence, retriever, body


def assess(case, manual=None):
    evidence, retriever, body = case
    return assess_v3(json.dumps(body, ensure_ascii=False), evidence, retriever, manual)


def manual_for(report):
    # Controlled unit-test decisions; not scores for an actual model output.
    return {"binding_sha256": report["review_binding_sha256"], "summary_consistency_passed": True,
            "summary_rationale": "Unit-test fixture only: checks the independent semantic gate.",
            "conclusions": {row["conclusion_id"]: {"supported": True, "rationale": "Unit-test decision only."}
                            for row in report["conclusions"]}}


def test_observations_support_values_without_runbook_numeric_threshold(case):
    evidence, _, _ = case
    assert all("1420" not in hit["text"] and "1500" not in hit["text"] for hit in evidence["runbooks"])
    report = assess(case)
    assert report["structure"]["passed"]
    assert report["integrity_passed"]
    assert all(not f["runbook_required"] for f in report["content_checks"]["facts"])
    assert report["conclusions"][0]["observation_sources"]
    assert report["conclusions"][2]["runbook_source_checks"][0]["valid"]
    assert not report["overall_passed"]
    assert not report["manual_review_complete"]
    assert assess(case, manual_for(report))["overall_passed"]


@pytest.mark.parametrize("mutation", ["unknown_id", "wrong_value", "duplicate", "missing"])
def test_fact_integrity_uses_input_and_complete_coverage(case, mutation):
    facts = case[2]["observed_facts"]
    if mutation == "unknown_id":
        facts[0]["evidence_id"] = "metrics.invented"
    elif mutation == "wrong_value":
        facts[0]["value"] = 18
    elif mutation == "duplicate":
        facts[1] = deepcopy(facts[0])
    else:
        facts.pop()
    report = assess(case)
    assert report["structure"]["passed"]
    assert not report["integrity_passed"]
    assert not report["overall_passed"]


def test_expected_values_are_read_from_input_not_frozen_scenario(case):
    case[0]["metrics"]["latency_ms"] = 987
    assert not assess(case)["content_checks"]["fact_accuracy_passed"]
    case[2]["observed_facts"][1]["value"] = 987
    assert assess(case)["content_checks"]["fact_accuracy_passed"]


@pytest.mark.parametrize("value,unit", [("1500 ms", "ms"), ("1500", "ms"), (True, "ms"), (1500, "count")])
def test_strict_number_and_unit_fail_structure_independently(case, value, unit):
    case[2]["observed_facts"][1].update(value=value, unit=unit)
    report = assess(case)
    assert not report["structure"]["passed"]
    assert report["content_checks"] is None
    assert not report["overall_passed"]


@pytest.mark.parametrize("mutation", ["unknown", "not_reported", "duplicate", "bad_index", "different_sources"])
def test_candidate_references_must_point_to_valid_reported_facts(case, mutation):
    candidate = case[2]["candidate_causes"][0]
    if mutation == "unknown":
        candidate["supporting_evidence_ids"] = ["metrics.invented"]
    elif mutation == "not_reported":
        case[2]["observed_facts"].pop(0)
    elif mutation == "duplicate":
        candidate["supporting_evidence_ids"] *= 2
    elif mutation == "bad_index":
        case[2]["conclusions"][1]["candidate_index"] = 1
    else:
        case[2]["conclusions"][1]["observation_ids"] = ["metrics.latency_ms"]
    assert not assess(case)["integrity_passed"]


@pytest.mark.parametrize("mutation", ["unknown_observation", "observed_as_missing", "fake_quote", "wrong_service", "stale_revision", "unretrieved", "method_gap"])
def test_conclusion_source_checks_and_explicit_method_gap(case, mutation):
    evidence, _, body = case
    if mutation == "unknown_observation":
        body["conclusions"][0]["observation_ids"] = ["invented"]
    elif mutation == "observed_as_missing":
        body["conclusions"][3]["missing_evidence_ids"] = ["metrics.latency_ms"]
    elif mutation == "fake_quote":
        body["conclusions"][2]["runbook_citations"][0]["quote"] = "立即确认根因。"
    elif mutation == "wrong_service":
        evidence["service"] = "payments"
    elif mutation == "stale_revision":
        next(r for r in evidence["runbooks"] if r["source_id"] == "orders-downstream#checks")["revision"] = "old"
    elif mutation == "unretrieved":
        evidence["runbooks"] = [r for r in evidence["runbooks"] if r["source_id"] != "orders-downstream#checks"]
    else:
        body["conclusions"][2].update(runbook_citations=[], gaps=["没有适用的方法依据。"])
    assert not assess(case)["integrity_passed"]


@pytest.mark.parametrize("mutation", ["missing_fact_conclusion", "missing_candidate_conclusion", "missing_limit", "duplicate_id"])
def test_every_reported_conclusion_has_individual_coverage(case, mutation):
    rows = case[2]["conclusions"]
    if mutation == "missing_fact_conclusion":
        rows.pop(0)
    elif mutation == "missing_candidate_conclusion":
        rows.pop(1)
    elif mutation == "missing_limit":
        rows.pop(3)
    else:
        rows[1]["conclusion_id"] = rows[0]["conclusion_id"]
    assert not assess(case)["integrity_passed"]


def test_valid_quote_is_not_semantic_entailment_and_review_is_bound_to_output(case):
    report = assess(case)
    manual = manual_for(report)
    manual["conclusions"]["C1"] = {"supported": False, "rationale": "This controlled counterexample overclaims causality."}
    assert not assess(case, manual)["overall_passed"]
    manual = manual_for(report)
    case[2]["diagnosis_summary"] = "完全没有任何下游观测。"
    changed = assess(case, manual)
    assert not changed["manual_review_complete"]
    assert not changed["overall_passed"]


def test_frozen_corpus_replay_keeps_original_quotes_after_current_corpus_changes(case):
    evidence = json.loads((ROOT / "reports/a7-deepseek-20261129/downstream-timeout.json").read_text(encoding="utf-8"))["evidence"]
    frozen = frozen_retriever(evidence)
    assert frozen.resolve("orders-downstream#signals", "orders").revision == "1"
    assert case[1].resolve("orders-downstream#signals", "orders").revision == "2"
    evidence["runbooks"][0]["text"] += "tampered"
    with pytest.raises(ValueError, match="hash mismatch"):
        frozen_retriever(evidence)


def test_active_runbooks_do_not_contain_simulator_centers():
    for path in RUNBOOK_DIR.glob("*.md"):
        text = path.read_text(encoding="utf-8")
        assert "中心" not in text
        assert all(number not in text for number in ("1500", "0.18", "92", "大于40"))
    # Actual recovery rules are policy, not copied fault centers.
    assert "0.03" in (RUNBOOK_DIR / "orders-downstream.md").read_text(encoding="utf-8")


def test_preparation_and_scoring_do_not_use_network(case, monkeypatch):
    import socket
    def forbidden(*args, **kwargs):
        raise AssertionError("Offline contract must not open sockets")
    monkeypatch.setattr(socket.socket, "connect", forbidden)
    prepared = prepare_v3({"evidence": case[0]})
    assert "不要求手册包含本次回放的具体数值或阈值" in prepared["prompt"]
    assert prepared["executed"] is False
    assert assess(case)["integrity_passed"]


@pytest.mark.parametrize("bad", [True, "1500", float("nan")])
def test_invalid_input_values_are_not_silently_normalized(case, bad):
    case[0]["metrics"]["latency_ms"] = bad
    with pytest.raises(ValueError, match="non-numeric"):
        observations_from_input(case[0])


def test_offline_report_refreshes_only_runbooks_and_refuses_overwrite(tmp_path, monkeypatch):
    destination = tmp_path / "offline"
    originals = {p: p.read_bytes() for p in (ROOT / "reports").rglob("*") if p.is_file()}
    monkeypatch.chdir(ROOT)
    monkeypatch.setattr("sys.argv", ["offline-contract", "--output", str(destination)])
    main()
    report = json.loads((destination / "contract-report.json").read_text(encoding="utf-8"))
    prepared = json.loads((destination / "prepared-prompt-v3.json").read_text(encoding="utf-8"))
    assert report["real_api_calls"] == 0
    assert report["v3_model_output"] is None
    assert report["v3_model_passed"] is None
    original = json.loads((ROOT / "reports/a7-deepseek-20261129/downstream-timeout.json").read_text(encoding="utf-8"))["evidence"]
    assert {k: v for k, v in prepared["evidence"].items() if k != "runbooks"} == {k: v for k, v in original.items() if k != "runbooks"}
    assert all(hit["revision"] == "2" for hit in prepared["evidence"]["runbooks"])
    assert all(p.read_bytes() == data for p, data in originals.items())
    before = {p.name: p.read_bytes() for p in destination.iterdir()}
    with pytest.raises(FileExistsError):
        main()
    assert {p.name: p.read_bytes() for p in destination.iterdir()} == before
