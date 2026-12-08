"""Offline design checks, not a live schema rollout or semantic judge."""
from copy import deepcopy
import importlib
import json

import httpx
import pytest
from pydantic import ValidationError

from app.rag.retrieval_v3 import AliasRunbookRetriever

p = importlib.import_module("reports.a11-report-basis-design.prototype")
v = importlib.import_module("reports.a11-report-basis-design.validate")


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def blocked(*args, **kwargs):
        raise AssertionError("No model/API calls permitted")
    monkeypatch.setattr(httpx.Client, "send", blocked)
    monkeypatch.setattr(httpx.AsyncClient, "send", blocked)


@pytest.fixture(scope="module")
def results():
    return v.run()


def test_candidates_can_be_expressed_without_losing_original_hypotheses(results):
    row = results["observation_driven_layout"]
    new = {c["conclusion_id"]: c for c in row["draft"]["conclusions"]}
    for old in row["original_candidates"]:
        candidate = new[old["conclusion_id"]]
        assert candidate["citations"] == candidate["basis_ids"] == []
        for key in ("statement", "conditions", "evidence_ids", "gaps"):
            assert candidate[key] == old[key]
    assert row["offline_structural_inspection"]["numeric_source_integrity_passed"]
    assert row["authored_design_example_not_model_output"]


def test_existing_correct_rule_basis_and_unverified_conditions_are_retained(results):
    row = results["positive_rule_application"]
    rules, method, candidate = row["draft"]["conclusions"]
    assert rules["kind"] == "rule" and rules["citations"]
    assert method["kind"] == "method" and method["citations"]
    assert candidate["basis_ids"] == [rules["conclusion_id"]]
    assert candidate["statement"] == row["original_claim"]["statement"]
    assert candidate["conditions"] == row["original_claim"]["conditions"]
    checked = row["offline_structural_inspection"]
    assert checked["actual_method_present"] and checked["basis_edges"][0]["semantic_support"] == "pending_independent_review"
    assert checked["model_quality_score"] is None


def test_all_seven_original_semantic_defects_are_retained_not_regraded(results):
    rows = results["negative_controls"]
    assert len(rows) == 7
    assert {x["historical_manual_label"] for x in rows} == {"unsupported"}
    assert all(x["original_statement"] and x["actual_quote"]["quote"] and x["manual_reason"] for x in rows)
    assert all(x["labels_are_not_program_predictions"] for x in rows)
    assert results["historical_scores_unchanged"]


def test_valid_rule_ids_and_source_spans_do_not_prove_semantic_application(results):
    bad = results["semantic_counterexample"]
    assert bad["offline_structural_inspection"]["structure_and_links_passed"]
    assert bad["offline_structural_inspection"]["numeric_source_integrity_passed"]
    assert bad["manual_expected_semantic_result"] == "unsupported"
    assert bad["offline_structural_inspection"]["semantic_status"] == "pending_independent_review"
    assert bad["offline_structural_inspection"]["model_quality_score"] is None


def test_deleting_basis_does_not_prove_handbook_dependent_claim_is_supported(results):
    bad = results["missing_basis_counterexample"]
    assert bad["offline_structural_inspection"]["structure_and_links_passed"]
    assert bad["manual_expected_semantic_result"] == "missing_necessary_rule_basis"
    assert bad["draft"]["conclusions"][-1]["basis_ids"] == []
    assert bad["offline_structural_inspection"]["semantic_status"] == "pending_independent_review"


@pytest.mark.parametrize("basis", [["missing"], ["m-verify-reference"], ["h-downstream"], ["r-service-signals", "r-service-signals"]])
def test_invalid_nonrule_self_and_duplicate_links_are_rejected(basis):
    data = v.existing_positive()["draft"]
    data["conclusions"][-1]["basis_ids"] = basis
    with pytest.raises(ValidationError):
        p.Draft.model_validate(data)


def test_candidate_inline_citation_not_silently_removed():
    row = v.observation_driven_example()
    data = row["draft"]
    data["conclusions"][1]["citations"] = row["original_candidates"][0]["citations"]
    with pytest.raises(ValidationError, match="not inline handbook citations"):
        p.Draft.model_validate(data)


@pytest.mark.parametrize("change", ["no_citation", "incident_evidence", "rule_links_another_rule", "rule_as_candidate_condition"])
def test_general_rule_keeps_separate_evidence_role(change):
    data = v.existing_positive()["draft"]
    rule = data["conclusions"][0]
    if change == "no_citation":
        rule["citations"] = []
    elif change == "incident_evidence":
        rule["evidence_ids"] = ["alert:0"]
    elif change == "rule_links_another_rule":
        rule["basis_ids"] = [rule["conclusion_id"]]
    else:
        rule["conditions"] = ["cannot pretend a general rule is a verified incident condition"]
    with pytest.raises(ValidationError):
        p.Draft.model_validate(data)


def test_rule_projection_cannot_replace_required_method():
    row = v.existing_positive()
    data = row["draft"]
    data["conclusions"] = [c for c in data["conclusions"] if c["kind"] != "method"]
    check = p.inspect(json.dumps(data, ensure_ascii=False), row["catalogue"], AliasRunbookRetriever.from_directory())
    assert check["numeric_source_integrity_passed"]
    assert not check["actual_method_present"]
    assert check["model_quality_score"] is None


def test_cannot_invent_numeric_or_excerpt_support():
    row = v.existing_positive()
    data = deepcopy(row["draft"])
    data["conclusions"][-1]["evidence_ids"] = ["invented-evidence"]
    assert not p.inspect(json.dumps(data, ensure_ascii=False), row["catalogue"], AliasRunbookRetriever.from_directory())["numeric_source_integrity_passed"]
    data = deepcopy(row["draft"])
    data["conclusions"][0]["citations"][0]["excerpt_id"] = "invented-excerpt"
    with pytest.raises(ValueError, match="Unknown or cross-source excerpt"):
        p.inspect(json.dumps(data, ensure_ascii=False), row["catalogue"], AliasRunbookRetriever.from_directory())


def test_original_live_report_not_accepted_by_a_silent_conversion(results):
    original = v.load(v.live.ROOT / "live/A/report.json")
    with pytest.raises(ValidationError):
        p.Draft.model_validate_json(original["raw_output"])
    assert not original["axes"]["fully_qualified"]
    assert results["historical_raw_hashes"] == v.historical_hashes()
    assert v.live.load(v.live.ROOT / "live/global-budget.json")["calls"] == 1
