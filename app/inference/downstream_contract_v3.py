"""Offline-only successor contract; historical v2 requests remain unchanged."""

import json
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.inference.downstream_revision import Diagnosis, Fact, METRIC_VALUES
from app.inference.manager import Citation


METRIC_UNITS = {
    "metrics.error_rate": "ratio",
    "metrics.latency_ms": "ms",
    "metrics.db_connections": "count",
    "supplementary_fixture_observations.dependency_span_latency_ms": "ms",
    "supplementary_fixture_observations.dependency_timeout_count": "count",
}


class FactV3(Fact):
    unit: Literal["ratio", "ms", "count"]

    @model_validator(mode="after")
    def correct_unit(self):
        expected = METRIC_UNITS.get(self.evidence_id)
        if expected is not None and self.unit != expected:
            raise ValueError("Unit does not match referenced evidence")
        return self


class ConclusionV3(BaseModel):
    """References are validated automatically; semantic entailment needs review."""

    model_config = ConfigDict(extra="forbid")
    conclusion_id: str = Field(min_length=1, max_length=60)
    kind: Literal["observation", "candidate", "method", "limitation"]
    statement: str = Field(min_length=1, max_length=500)
    observation_ids: list[str] = Field(default_factory=list, max_length=5)
    missing_evidence_ids: list[str] = Field(default_factory=list, max_length=5)
    runbook_citations: list[Citation] = Field(default_factory=list, max_length=2)
    candidate_index: int | None = Field(default=None, ge=0, le=1, strict=True)
    gaps: list[str] = Field(max_length=5)


class DiagnosisV3(Diagnosis):
    observed_facts: list[FactV3] = Field(min_length=1, max_length=5)
    citations: list[Citation] = Field(default_factory=list, max_length=2)
    citation_gaps: list[str] = Field(default_factory=list, max_length=5)
    conclusions: list[ConclusionV3] = Field(min_length=1, max_length=10)

    @model_validator(mode="after")
    def missing_citations_are_explicit(self):
        if not self.citations and not self.citation_gaps:
            raise ValueError("No citations requires explicit unsupported conclusions")
        return self


def format_example() -> dict:
    example = {
        "observed_facts": [{"evidence_id": key, "value": value, "unit": METRIC_UNITS[key]}
                           for key, value in METRIC_VALUES.items()],
        "candidate_causes": [{"cause": "此处填写由证据支持的候选", "status": "candidate",
                              "supporting_evidence_ids": ["metrics.error_rate"]}],
        "missing_confirmation_evidence": ["dependency internals", "full trace"],
        "diagnosis_summary": "此处解释已知事实、候选依据与确诊限制，不复制占位结论。",
        "citations": [],
        "citation_gaps": ["若缺少支持某个具体结论的手册，列明该结论；不得伪造或硬换引文。"],
        "conclusions": [
            {"conclusion_id": "F1", "kind": "observation", "statement": "此处复述观测事实，数值以输入为准。",
             "observation_ids": list(METRIC_VALUES), "gaps": []},
            {"conclusion_id": "C1", "kind": "candidate", "statement": "此处解释候选依据与尚缺的因果关联。",
             "candidate_index": 0, "observation_ids": ["metrics.error_rate"],
             "gaps": ["示例占位，不预设候选已获语义支持。"]},
            {"conclusion_id": "M1", "kind": "method", "statement": "此处填写手册支持的排查方法。",
             "gaps": ["示例没有引文，实际输出应引用适用段落或说明方法依据缺口。"]},
            {"conclusion_id": "L1", "kind": "limitation", "statement": "此处解释尚缺的确诊证据。",
             "missing_evidence_ids": ["dependency internals", "full trace"], "gaps": ["仍缺因果关联验证。"]},
        ],
    }
    # The prompt example is checked by the exact same schema as future output.
    DiagnosisV3.model_validate(example)
    return example


def prepare_v3(original: dict) -> dict:
    example = format_example()
    prompt = (
        "分析手工模拟回放，分别列出已观测事实、候选根因和缺失的确诊证据，输出纯JSON。"
        "严格遵守附带schema：value必须是JSON number，禁止字符串数字、布尔值和带单位字符串；"
        "例如value为1500而unit为ms，禁止value为1500 ms。单位独立放unit。"
        "错误率value为0.18且unit为ratio，不得写18；耗时用ms，连接数和次数用count。"
        "候选只能标candidate，缺失项不得包含已提供的依赖耗时和超时次数。"
        "事实ID、JSON数值和unit必须逐项与输入一致，候选supporting_evidence_ids必须引用已报告的有效事实ID。"
        "conclusions逐条列出每个事实、候选、排查方法与确诊限制的支持来源和gaps；"
        "观测记录支持数值事实，手册支持排查方法，两者职责不同；不要求手册包含本次回放的具体数值或阈值。"
        "observation_ids引用观测字段，missing_evidence_ids只能引用unavailable；"
        "候选结论用candidate_index对应candidate_causes的零起始序号，不能遗漏候选或摘要中的独立结论。"
        "引用有效不等于证明因果；部分依赖观测仍需核对时间窗、请求关联、基线和依赖内部状态。"
        "引文必须支持具体结论，核对条件在本例是否成立。已有部分依赖观测时，"
        "不能用没有依赖明细时的条件句证明本例缺少全部依赖证据。"
        "仅对需要方法依据但没有适用手册的结论列citation_gaps；数值事实不因手册没有该数值而扣分。"
        "如确实缺少方法依据，说明缺少支持该结论的手册引用；"
        "不得换一个仅相关的段落硬凑。示例只解释格式，不是预设故障结论。"
        "格式示例：" + json.dumps(example, ensure_ascii=False)
        + "。输出schema：" + json.dumps(DiagnosisV3.model_json_schema(), ensure_ascii=False)
        + "。证据：" + json.dumps(original["evidence"], ensure_ascii=False)
    )
    return {"case_id": "a7-downstream-timeout-v3-offline", "schema_version": "downstream-evidence-v3.1",
            "executed": False, "evidence": original["evidence"], "prompt": prompt,
            "format_example": example, "output_schema": DiagnosisV3.model_json_schema()}
