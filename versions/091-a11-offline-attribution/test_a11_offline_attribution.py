"""No inference: exercise frozen evidence, coverage and symmetric numeric policy."""
from copy import deepcopy
import importlib
import json
import math

import pytest

from app.rag.retrieval import RunbookRetriever

m = importlib.import_module("reports.a11-offline-attribution.reassess")


@pytest.mark.parametrize("a,b,unit,expected", [
    (95.55, 95.55000000000001, "ms", True),
    (95.55000000000001, 95.55, "ms", True),
    (95.55, math.nextafter(math.nextafter(95.55, math.inf), math.inf), "ms", False),
    (95.55, 95.55001, "ms", False),
    (0.16, 16, "ratio", False),
    (0, 5e-324, "ms", False),
    (0, 0, "ratio", True),
    (27, math.nextafter(27, math.inf), "count", False),
    (27, 27.0, "count", True),
    (float("nan"), 1, "ms", False),
    (float("inf"), 1, "ms", False),
    ("95.55", 95.55, "ms", False),
    (True, 1, "count", False),
    (-1, -1, "ms", False),
    # At a power-of-two boundary max(ulp(a), ulp(b)) is too permissive.
    (math.nextafter(math.nextafter(1.0, 0), 0), 1.0, "ms", False),
    (math.nextafter(1.0, 0), 1.0, "ms", True),
])
def test_one_adjacent_step_not_business_rounding(a, b, unit, expected):
    assert m.numeric_equivalent(a, b, unit) is expected


def test_symmetric_rescore_changes_only_one_fact_without_turning_failure_into_pass():
    result, scores = m.build()
    assert result == m.load(m.OUT / "analysis.json")
    assert scores == m.load(m.OUT / "numeric-rescore.json")
    assert result["new_model_calls"] == 0
    assert len(result["cases"]) == 8
    changed = [r["run"] for r in result["cases"] if any(
        a["original_passed"] != a["numeric_equivalence_passed"] for a in r["numeric_audit"])]
    assert changed == ["N01-dynamic"]
    d, f = result["aggregates"]["dynamic"], result["aggregates"]["fixed"]
    assert (d["original_fact_passed"], d["proposed_fact_passed"], d["fact_total"]) == (13, 14, 14)
    assert (f["original_fact_passed"], f["proposed_fact_passed"], f["fact_total"]) == (17, 17, 17)
    assert (d["original_task_passed"], d["proposed_task_passed"], f["proposed_task_passed"]) == (1, 1, 0)
    for pair in scores.values():
        old, new = pair["original"], pair["numeric_equivalence_proposal"]
        for key in ["parsed", "citation_checks", "source_snapshot_valid", "review_binding_sha256",
                    "review_complete", "method_support_complete", "conclusion_semantic_passed", "citation_semantic_passed"]:
            assert new[key] == old[key]
        assert new["overall_passed"] == old["overall_passed"]


def test_fixture_label_is_not_evidence_of_model_target_coverage():
    result, _ = m.build()
    rows = {r["run"]: r for r in result["cases"]}
    for n in ["N01-dynamic", "N03-dynamic"]:
        assert rows[n]["target_coverage"] == "unverified"
        assert rows[n]["dependency_state_seen"] == "unqueried"
        assert rows[n]["quality_result_retained_regardless_of_coverage"]
    for n in ["N01-fixed", "N02-dynamic", "N02-fixed", "N03-fixed", "N04-dynamic", "N04-fixed"]:
        assert rows[n]["target_triggered"]
    assert result["aggregates"]["dynamic"]["target_state_coverage"] == 2
    assert result["aggregates"]["dynamic"]["dependency_target_state_coverage"] == 0
    for row in result["cases"]:
        assert row["actual_report_catalogue_equals_saved"]
        assert row["report_seen_outcomes"][0]["availability"] == row["visible_observation_states"][0]["availability"]


@pytest.mark.parametrize("mutation", ["unit", "unknown_id", "duplicate_id", "bad_structure", "review_binding"])
def test_numeric_proposal_never_bypasses_other_guards(mutation):
    folder = m.OLD / "batch/N01-dynamic"
    diagnosis = m.load(folder / "diagnosis.json")
    review = deepcopy(m.load(m.OLD / "post-batch/N01-dynamic-review.json"))
    body = json.loads(diagnosis["raw_output"])
    if mutation == "unit":
        body["facts"][-1]["unit"] = "ratio"
    elif mutation == "unknown_id":
        body["facts"][-1]["evidence_id"] = "nonexistent"
    elif mutation == "duplicate_id":
        body["facts"].append(deepcopy(body["facts"][0]))
    elif mutation == "bad_structure":
        body["facts"][-1]["value"] = "95.55 ms"
    else:
        review["binding_sha256"] = "0" * 64
    _, proposed, _ = m.reassess_numeric(json.dumps(body, ensure_ascii=False), diagnosis["catalogue"],
                                      RunbookRetriever.from_directory(), review)
    assert not proposed["overall_passed"]
    if mutation == "bad_structure":
        assert not proposed["structure_passed"]
    elif mutation == "review_binding":
        assert not proposed["review_complete"]
    else:
        assert not proposed["integrity_passed"]
