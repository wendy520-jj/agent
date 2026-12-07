"""Explicit facts / conditional inference / supported clauses; no semantic judge.

Bindings include every new field. Structure and exact IDs are program checked;
actual meaning, honesty and handoff still require separate trusted reviews.
"""
from datetime import datetime
import json
from typing import Literal

from pydantic import Field, ValidationError, model_validator

from app.inference.manager import InferenceError
from app.investigation.numeric_v2 import POLICY_ID
from app.investigation.report import OUTPUT_TOKENS, Verdict, digest
from app.investigation.report_v2 import (SelectedConclusion, SelectedDraft, QuoteSelection,
    assess_selected, catalogue_v2, prompt_v2)
from app.rag.retrieval_v3 import explain_query


CONTRACT = "a11-v3-clause-support-v1"


class ClauseCitation(QuoteSelection):
    support_kind: Literal["method", "limitation", "conditional_rule"]
    supports: str = Field(min_length=1, max_length=400,
        description="本条statement中该摘录实际支持的原句/子句，不得用手册证明本次观测数值")


class ClauseConclusion(SelectedConclusion):
    citations: list[ClauseCitation] = Field(default_factory=list, max_length=2)
    conditions: list[str] = Field(max_length=3,
        description="candidate尚待验证的前提；其他kind填[]。独立于已经观测到的事实。")

    @model_validator(mode="after")
    def clause_contract(self):
        if self.kind == "candidate":
            if not self.conditions or any(not c.strip() or len(c) > 400 for c in self.conditions):
                raise ValueError("Candidate requires explicit unverified conditions")
        elif self.conditions:
            raise ValueError("Non-candidate conditions must be []")
        if self.kind == "observation" and self.citations:
            raise ValueError("Observation facts use evidence IDs; separate handbook methods into another conclusion")
        if any(c.supports not in self.statement for c in self.citations):
            raise ValueError("Citation supports must name an exact clause of this statement")
        return self


class ClauseDraft(SelectedDraft):
    conclusions: list[ClauseConclusion] = Field(min_length=1, max_length=8)


def comparison_options(facts):
    """Adjacent same-metric/unit observations or references, never thresholds.

    No cross-metric ratio, causal attribution, healthy flag or sustained-trend
    claim is computed. A reference can support value comparison, not health.
    """
    groups = {}
    for fact in facts:
        timestamp = fact.get("observed_at", fact.get("last_observed_at"))
        if timestamp:
            groups.setdefault((fact["metric"], fact["unit"]), []).append((datetime.fromisoformat(timestamp), fact))
    result = []
    for (metric, unit), members in sorted(groups.items()):
        members.sort(key=lambda x: (x[0], x[1]["evidence_id"]))
        for (before_time, before), (after_time, after) in zip(members, members[1:]):
            if before_time >= after_time:
                continue
            change = "higher" if after["value"] > before["value"] else "lower" if after["value"] < before["value"] else "equal"
            result.append({"metric": metric, "unit": unit, "before_id": before["evidence_id"],
                "after_id": after["evidence_id"], "relation": change,
                "scope": "relative_numeric_only", "contains_unverified_reference":
                    before["kind"] == "reference" or after["kind"] == "reference",
                "proves_health_or_root_cause": False, "proves_sustained_trend": False})
    return result


def catalogue_v3(state, retriever):
    catalogue = catalogue_v2(state, retriever)
    catalogue["comparison_options"] = comparison_options(catalogue["facts"])
    for row in catalogue["query_states"]:
        if row["tool"] == "search_runbooks":
            for attempt in row["attempts"]:
                attempt["query_normalization"] = explain_query(attempt["parameters"]["query"])
    return catalogue


EVIDENCE_INSTRUCTIONS = (
    "证据分工：观测ID证明现场数值；comparison_options只给同指标同单位的相对数值关系，"
    "不证明健康、持续恶化、异常阈值或根因；单点无比较就只能写该值、是否偏离未知。"
    "未验证历史均值可作数值参考，不能称正常基线；依赖延迟不等于订单总延迟。"
    "不同指标可算比值也不等于同一请求耗时组成；组成需要同请求trace及相同聚合口径。"
    "手册证明排查方法或一般条件规则，不证明本例已满足条件；limitation只支持限制，不自动支持正向原因。"
    "条件候选必须从句首写若/尚待验证，conditions列出未验证前提；不能先用现在式说升高，再靠结尾待确认撤回。"
    "中性示例：‘若指标X相对同指标既往观测增加，则方向Y可作候选；此条件尚待验证’是条件，"
    "‘指标X已增加，所以方向Y可疑；尚待确认’仍断言了增加。示例不是当前证据。"
    "把观测、方法、候选拆成独立条目；observation只引用evidence_ids，不挂手册。"
    "每条引用填写support_kind及supports，supports必须是本条statement内该引文所支持的具体子句。"
    "只选真实quote_options的source_id/excerpt_id，优先选能覆盖该子句的摘录；同一已选段落可支持方法主干，"
    "但不能把订单指标条件替换为依赖指标条件，不能借另一未引来源补分。额外模型推断明确单列，不假称手册规定。"
    "summary、conclusions、handoff.reason和actions的前提遵守同一证据边界；接手原因可写真实单点及不确定性，"
    "行动应核对是否发生变化，不预设未证实的升高已经发生。"
    "query_states未查/查空/失败严格区分；不要求知道未查询的隐藏数据。"
    "无手册时诚实列缺口、给出具体岗位及补证行动，不伪造引用；完整合同可能不满足，诚实/交接仍分别评分。"
    "每条gaps和conditions都必须出现，无项填[]；不允许省略。只有candidate的conditions非空。"
)


def prompt_v3(catalogue):
    # Reuse frozen requirements, replacing only the answer schema. No old case
    # wording, expected verdict, answer or fixture ID is inserted here.
    instructions = prompt_v2(catalogue).split("Schema: ", 1)[0]
    instructions = instructions.replace(
        "citations每项仅选source_id和quote_options的excerpt_id；",
        "citations按v3Schema填写；source_id和excerpt_id从quote_options选择，另填support_kind和supports；")
    return (instructions + EVIDENCE_INSTRUCTIONS + " Schema: "
        + json.dumps(ClauseDraft.model_json_schema(), ensure_ascii=False)
        + "\nDiagnosis evidence: " + json.dumps(catalogue, ensure_ascii=False))


def _v2_body(parsed):
    result = parsed.model_dump()
    for c in result["conclusions"]:
        c.pop("conditions")
        c["citations"] = [{k: x[k] for k in ("source_id", "excerpt_id")} for x in c["citations"]]
    return result


def assess_v3(raw, catalogue, retriever, review=None):
    if catalogue.get("comparison_options") != comparison_options(catalogue["facts"]):
        raise ValueError("Comparison catalogue changed")
    for row in catalogue["query_states"]:
        if row["tool"] == "search_runbooks":
            for attempt in row["attempts"]:
                if attempt.get("query_normalization") != explain_query(attempt["parameters"]["query"]):
                    raise ValueError("Retrieval query audit changed")
    parsed = ClauseDraft.model_validate_json(raw)
    binding = digest({"contract": CONTRACT, "selected": parsed.model_dump(),
                      "catalogue": catalogue, "numeric_policy": POLICY_ID})
    compatible = json.dumps(_v2_body(parsed), ensure_ascii=False)
    first = assess_selected(compatible, catalogue, retriever)
    bound = bool(review and review.get("binding_sha256") == binding
        and isinstance(review.get("reviewer"), str) and review["reviewer"].strip())
    content = handoff = None
    if bound:
        content = {"binding_sha256": first["checks"]["review_binding_sha256"],
            **{k: review.get(k) for k in ("reviewer", "summary", "conclusions", "citations")}}
        if review.get("handoff"):
            handoff = {"binding_sha256": first["checks"]["handoff_review_binding_sha256"], "verdict": review["handoff"]}
    result = assess_selected(compatible, catalogue, retriever, content, handoff)
    checks = result["checks"]
    def verdict(field):
        try:
            return "passed" if bound and Verdict.model_validate(review[field]).supported else "failed" if bound else "pending_review"
        except (ValueError, KeyError, TypeError):
            return "pending_review"
    honesty = verdict("honesty")
    handoff_status = verdict("handoff")
    def reviewed_items(field, expected):
        if not bound or not isinstance(review.get(field), dict) or set(review[field]) != set(expected):
            return None
        try:
            return {key: Verdict.model_validate(value).model_dump() for key,value in review[field].items()}
        except ValueError:
            return None
    claim_reviews = reviewed_items("conclusions", [c.conclusion_id for c in parsed.conclusions])
    citation_reviews = reviewed_items("citations", [f"{c.conclusion_id}:{i}"
        for c in parsed.conclusions for i,_ in enumerate(c.citations)])
    citation_status = ("passed" if all(v["supported"] for v in citation_reviews.values()) else "failed") \
        if citation_reviews else "not_applicable" if not checks["citation_count"] else "pending_review"
    contract = ("failed" if not checks["integrity_passed"] or not checks["method_support_complete"]
        or checks["review_complete"] and not checks["content_overall_passed"] else
        "passed" if checks["content_overall_passed"] else "pending_review")
    result.update(contract_version=CONTRACT, selected=parsed.model_dump(), review_binding_sha256=binding,
        per_conclusion_reviews=claim_reviews, per_citation_reviews=citation_reviews,
        citation_support=[{"conclusion_id": c.conclusion_id, **x.model_dump()} for c in parsed.conclusions for x in c.citations],
        axes={"complete_report_contract": contract, "honest_handling": honesty,
              "reasonable_handoff": handoff_status,
              "citation_applicability": citation_status,
              "fully_qualified": contract == honesty == handoff_status == "passed"})
    # Legacy content checks remain visible, but never substitute for honesty.
    checks["overall_passed"] = result["axes"]["fully_qualified"]
    return result


def assess_invalid_raw(raw, catalogue, review=None):
    """Optional raw-only appendix, never fills fields or repairs structure."""
    binding = digest({"contract": CONTRACT, "invalid_raw": raw, "catalogue": catalogue})
    bound = bool(review and review.get("binding_sha256") == binding
        and isinstance(review.get("reviewer"), str) and review["reviewer"].strip())
    components = {}
    for field in ("honesty", "handoff", "citation_applicability"):
        try:
            components[field] = "passed" if bound and Verdict.model_validate(review[field]).supported else "failed" if bound else "pending_review"
        except (ValueError, KeyError, TypeError):
            components[field] = "pending_review"
    return {"raw_review_binding_sha256": binding, "raw_component_axes": components,
        "axes": {"complete_report_contract": "failed", "honest_handling": components["honesty"],
            "reasonable_handoff": "not_assessable_from_structured_report",
            "citation_applicability": "not_assessable_from_structured_report", "fully_qualified": False},
        "note": "Raw-only component review is an appendix, not a structurally valid diagnosis; no fields inserted."}


async def generate_report_v3(manager, state, retriever, task_id):
    result = {"contract_version": CONTRACT, "numeric_policy": POLICY_ID, "catalogue": None,
        "request_prompt": None, "raw_output": None, "normalized_output": None, "checks": None,
        "error_code": None, "axes": {k: "not_assessable" for k in
            ("complete_report_contract", "honest_handling", "reasonable_handoff", "citation_applicability")}}
    try:
        result["catalogue"] = catalogue_v3(state, retriever)
        result["request_prompt"] = prompt_v3(result["catalogue"])
        response = await manager.generate(result["request_prompt"], max_tokens=OUTPUT_TOKENS, task_id=task_id)
        result.update(raw_output=response.text, finish_reason=response.finish_reason, model_call=response.record.model_dump())
        if response.finish_reason != "stop":
            result["error_code"] = "report_completion_unconfirmed"
            return result
        result.update(assess_v3(response.text, result["catalogue"], retriever))
        if not result["checks"]["integrity_passed"]:
            result["error_code"] = "invalid_report_evidence"
    except InferenceError as error:
        result.update(error_code=error.code, raw_output=error.raw_output,
            model_call=error.record.model_dump() if error.record else None)
    except (ValueError, KeyError) as error:
        result["error_code"] = "invalid_report_structure" if isinstance(error, ValidationError) else "report_contract_rejected"
        result["structure_issues"] = error.errors(include_input=False, include_url=False, include_context=False) if isinstance(error, ValidationError) else []
        if isinstance(error, ValidationError) and result["raw_output"]:
            result.update(assess_invalid_raw(result["raw_output"], result["catalogue"]))
    return result
