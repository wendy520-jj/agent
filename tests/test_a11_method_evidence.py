"""Independent offline controls. No provider, repaired real answer or semantic score."""
import asyncio
import importlib
import json
from copy import deepcopy

import pytest

m = importlib.import_module("reports.a11-method-evidence.replay")
r = m.report


def test_reproducible_input_and_unchanged_observations():
    result = asyncio.run(m.prepare())
    assert result == m.load(m.ROOT / "results.json")
    prior = m.load(m.PREV / "catalogue.json")
    current = result["catalogue"]
    for key in ("service", "event_id", "alert_at", "facts", "comparison_options", "query_states"):
        assert current[key] == prior[key]
    assert result["new_sources"] == result["old_sources"][:2] + ["orders-downstream#checks"]
    assert result["old_sources"][-1] == "orders-downstream#limits"
    assert len(result["cases"]) == 12
    assert all(row["after_ok"] for row in result["cases"])
    assert result["model_score"] is None


@pytest.mark.parametrize("query", ["依赖延迟", "dependency latency", "dependency timeout count", "依赖超时次数"])
def test_metric_aliases_reach_method(query):
    assert not m.AliasRunbookRetriever.from_directory().search("orders", query)
    assert m.index().search("orders", query, 1)[0]["source_id"] == "orders-downstream#checks"
    assert not m.index().search("payments", query)


@pytest.mark.parametrize("version", [1, 2])
def test_real_negative_controls_stay_failed(version):
    prior = m.load(m.PREV / "catalogue.json")
    raw = (m.PREV / f"live/answer-{version}.txt").read_text(encoding="utf-8")
    saved = m.load(m.PREV / f"live/review-{version}.json")
    old = r.assess(raw, prior, m.AliasRunbookRetriever.from_directory(), saved["review"])
    assert old["axes"] == saved["axes"]
    assert old["axes"]["method_citation_support"] == "failed"
    assert not old["axes"]["fully_qualified"]
    current = m.load(m.ROOT / "results.json")["catalogue"]
    stale = r.assess(raw, current, m.index(), saved["review"])
    assert not stale["review_complete"]
    assert any(i["code"] == "unknown_quote" for i in stale["checks"]["issues"])


def test_authored_method_exact_span_never_grants_semantic_credit():
    cat = m.load(m.ROOT / "results.json")["catalogue"]
    quote = next(q for q in cat["quote_options"] if q["source_id"] == "orders-downstream#checks"
                 and q["start"] == 0 and q["quote"].count("。") == 1)
    assert "按时间对齐" in quote["quote"]
    method = {"kind": "method", "conclusion_id": "example", "statement": "同窗核对依赖耗时与超时次数，按时间对齐订单总延迟。",
              "citations": [{k: quote[k] for k in ("source_id", "excerpt_id")}]}
    for claim in (method["statement"], "只要时间重合就可以确认下游故障。"):
        draft = {"conclusions": [{**method, "statement": claim}],
                 "handoff": {"role": "订单服务值班SRE", "actions": ["核对同一请求的调用链。"]}}
        result = r.assess(json.dumps(draft), cat, m.index())
        assert not result["checks"]["issues"]
        assert result["checks"]["quote_extraction"][0]["quote"] == quote["quote"]
        assert result["axes"]["method_citation_support"] == "pending_review"
        assert not result["axes"]["fully_qualified"]


def test_mismatched_snapshot_and_forged_quote_are_rejected():
    cat = m.load(m.ROOT / "results.json")["catalogue"]
    with pytest.raises(ValueError):
        r.source_check(cat, m.AliasRunbookRetriever.from_directory())
    altered = deepcopy(cat)
    altered["quote_options"][-1]["quote"] += "伪造"
    with pytest.raises(ValueError):
        r.source_check(altered, m.index())
