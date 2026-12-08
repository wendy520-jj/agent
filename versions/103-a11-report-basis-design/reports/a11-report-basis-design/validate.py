"""Existing raw positive/negative examples plus authored design counterexamples.

Manual labels are transcribed review fixtures, NOT predictions of this code.
Never generate model text or rewrite/regrade a historical report.
"""
from copy import deepcopy
import hashlib
import importlib
import json
from pathlib import Path

from app.rag.retrieval_v3 import AliasRunbookRetriever

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
proto = importlib.import_module("reports.a11-report-basis-design.prototype")
prior = importlib.import_module("reports.a11-v3-launch.post-batch.manual_reviews")
live = importlib.import_module("reports.a11-v4-two-stage.run")


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def historical_hashes():
    roots = [REPO / "reports/a11-v3-launch/batch", REPO / "reports/a11-v3-launch/post-batch",
        live.ROOT / "live"]
    return {p.relative_to(REPO).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for root in roots for p in sorted(root.rglob("*")) if p.is_file() and "__pycache__" not in p.parts}


def citation_pair(quote):
    return {k: quote[k] for k in ("source_id", "excerpt_id")}


def base_draft(catalogue):
    return {"summary": "人工设计示例：保留候选及证据缺口，不是模型新输出。",
        "facts": [{k: f[k] for k in ("evidence_id", "value", "unit")} for f in catalogue["facts"]],
        "conclusions": [], "handoff": {"role": "订单服务SRE", "reason": "根因尚未确认，需要补证。",
            "actions": ["核对同请求trace、正常对照及服务侧证据"], "gaps": ["缺少因果确认性证据"]}}


def item(name, kind, statement, *, evidence=None, citations=None, conditions=None, basis=None):
    return {"conclusion_id": name, "kind": kind, "statement": statement,
        "evidence_ids": evidence or [], "citations": citations or [],
        "conditions": conditions or [], "gaps": [] if kind in {"rule", "method"} else ["必要前提与因果证据仍待验证"],
        "basis_ids": basis or []}


def existing_positive():
    # D01-fixed/c4 was a manually citation-positive conditional claim; its OLD
    # whole-report structure score remains unchanged and is NOT called a pass.
    path = REPO / "reports/a11-v3-launch/batch/D01-fixed/report.json"
    original = load(path)
    claim = next(c for c in json.loads(original["raw_output"])["conclusions"] if c["conclusion_id"] == "c4")
    quotes = {(q["source_id"], q["excerpt_id"]): q for q in original["catalogue"]["quote_options"]}
    rule_quote, method_quote = [quotes[(x["source_id"], x["excerpt_id"])] for x in claim["citations"]]
    data = base_draft(original["catalogue"])
    data["conclusions"] = [
        item("r-service-signals", "rule", rule_quote["quote"], citations=[citation_pair(rule_quote)]),
        item("m-verify-reference", "method", method_quote["quote"], citations=[citation_pair(method_quote)]),
        item("h-downstream", "candidate", claim["statement"], evidence=claim["evidence_ids"],
            conditions=claim["conditions"], basis=["r-service-signals"])]
    return {"authored_design_example_not_model_output": True,
        "source": path.relative_to(REPO).as_posix(), "source_claim_id": "c4", "original_claim": claim,
        "catalogue": original["catalogue"], "draft": data,
        "manual_expected_relationship": "General rule retains service error-rate AND total-latency premise; candidate explicitly keeps these pending. Rule citation and candidate application each require separate review.",
        "historical_whole_report_score_not_changed": True}


def observation_driven_example():
    original = load(live.ROOT / "live/A/report.json")
    body = json.loads(original["raw_output"])
    data = base_draft(original["catalogue"])
    method = next(c for c in body["conclusions"] if c["kind"] == "method")
    data["conclusions"].append({**deepcopy(method), "basis_ids": []})
    candidates = [c for c in body["conclusions"] if c["kind"] == "candidate"]
    for c in candidates:
        # Explicit, human-authored layout example. Store old citation next to it
        # below; never use this draft as replacement or a new model grade.
        data["conclusions"].append({**deepcopy(c), "citations": [], "basis_ids": []})
    return {"authored_design_example_not_model_output": True, "catalogue": original["catalogue"],
        "original_candidates": candidates, "draft": data,
        "meaning": "Statements/evidence/conditions/gaps retained; candidate is a model hypothesis, not a handbook rule. Original bad citations remain in original_candidates and negative_controls.",
        "missing_rule_basis_policy": "Any hypothesis whose only justification actually depends on a specific handbook rule must add a separate rule plus a semantically valid basis edge; [] is not permission for unsupported stories."}


def negative_controls():
    rows = []
    for (name, key), reason in prior.BAD.items():
        path = REPO / "reports/a11-v3-launch/batch" / name / "report.json"
        report = load(path)
        cid, index = key.rsplit(":", 1)
        claim = next(c for c in json.loads(report["raw_output"])["conclusions"] if c["conclusion_id"] == cid)
        selected = claim["citations"][int(index)]
        quote = next(q for q in report["catalogue"]["quote_options"]
            if (q["source_id"], q["excerpt_id"]) == (selected["source_id"], selected["excerpt_id"]))
        rows.append({"source": path.relative_to(REPO).as_posix(), "citation_id": key,
            "original_statement": claim["statement"], "original_conditions": claim["conditions"],
            "original_citation": selected, "actual_quote": quote,
            "historical_manual_label": "unsupported", "manual_reason": reason,
            "labels_are_not_program_predictions": True})
    report = load(live.ROOT / "live/A/report.json")
    review = load(live.ROOT / "live/stage-a-review-input.json")
    for key, verdict in review["citations"].items():
        if verdict["supported"]:
            continue
        cid, index = key.rsplit(":", 1)
        claim = next(c for c in json.loads(report["raw_output"])["conclusions"] if c["conclusion_id"] == cid)
        selected = claim["citations"][int(index)]
        quote = next(q for q in report["catalogue"]["quote_options"]
            if (q["source_id"], q["excerpt_id"]) == (selected["source_id"], selected["excerpt_id"]))
        rows.append({"source": "reports/a11-v4-two-stage/live/A/report.json", "citation_id": key,
            "original_statement": claim["statement"], "original_conditions": claim["conditions"],
            "original_citation": selected, "actual_quote": quote,
            "historical_manual_label": "unsupported", "manual_reason": verdict["rationale"],
            "labels_are_not_program_predictions": True})
    return rows


def semantic_counterexample():
    # IDs and exact quote are correct, but candidate replaces SERVICE premises
    # with a DEPENDENCY premise. Structural checks cannot establish semantics.
    positive = existing_positive()
    data = deepcopy(positive["draft"])
    candidate = data["conclusions"][-1]
    candidate.update(statement="若依赖自身耗时相对既往升高，则下游超时为待验证候选。",
        conditions=["依赖自身耗时相对既往升高尚待验证"])
    return {"authored_negative_control_not_model_output": True, "catalogue": positive["catalogue"],
        "draft": data, "manual_expected_semantic_result": "unsupported",
        "reason": "借用D05/D07已确认的前提替换缺陷；rule为订单错误率与订单总延迟，candidate换成依赖自身耗时。合法ID及引用位置不证明规则应用正确。"}


def missing_basis_counterexample():
    positive = existing_positive()
    data = deepcopy(positive["draft"])
    data["conclusions"] = [c for c in data["conclusions"] if c["kind"] != "rule"]
    candidate = data["conclusions"][-1]
    candidate["basis_ids"] = []
    candidate["statement"] = "依据已检索手册的一般条件规则，" + candidate["statement"]
    return {"authored_negative_control_not_model_output": True, "catalogue": positive["catalogue"],
        "draft": data, "manual_expected_semantic_result": "missing_necessary_rule_basis",
        "reason": "显式声称依据手册的一般规则，却移除了独立rule及其链接；不能通过citations=[]洗白这项必要依据缺失。未归因手册且推断合理的观测驱动假设，不因此一律失败。"}


def run():
    before = historical_hashes()
    retriever = AliasRunbookRetriever.from_directory()
    positive = existing_positive()
    observation = observation_driven_example()
    counter = semantic_counterexample()
    missing = missing_basis_counterexample()
    for row in (positive, observation, counter, missing):
        row["offline_structural_inspection"] = proto.inspect(json.dumps(row["draft"], ensure_ascii=False), row["catalogue"], retriever)
    assert before == historical_hashes()
    return {"status": "offline_design_only_not_live_contract", "positive_rule_application": positive,
        "observation_driven_layout": observation, "semantic_counterexample": counter,
        "missing_basis_counterexample": missing,
        "negative_controls": negative_controls(), "historical_raw_hashes": before,
        "historical_scores_unchanged": True, "new_model_calls": 0,
        "not_a_model_quality_improvement": True, "current_frozen_runtime": live.verify_freeze()}


if __name__ == "__main__":
    result = run()
    with (HERE / "offline-results.json").open("x", encoding="utf-8") as handle:
        json.dump(result, handle, ensure_ascii=False, indent=2)
    print(json.dumps({"new_model_calls": 0, "negative_controls_retained": len(result["negative_controls"]),
        "semantic_counterexample_structure_passed": True, "model_quality_score": None}, indent=2))
