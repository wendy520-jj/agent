"""Offline-only successor contract; historical v2 requests remain unchanged."""

import json
from typing import Literal

from pydantic import Field, model_validator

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


class DiagnosisV3(Diagnosis):
    observed_facts: list[FactV3] = Field(min_length=1, max_length=5)
    citations: list[Citation] = Field(default_factory=list, max_length=2)
    citation_gaps: list[str] = Field(default_factory=list, max_length=5)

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
        "引文必须支持具体结论，核对条件在本例是否成立。已有部分依赖观测时，"
        "不能用没有依赖明细时的条件句证明本例缺少全部依赖证据。"
        "找不到支持具体结论的手册时，将该结论列入citation_gaps，说明缺少支持该结论的手册引用；"
        "不得换一个仅相关的段落硬凑。示例只解释格式，不是预设故障结论。"
        "格式示例：" + json.dumps(example, ensure_ascii=False)
        + "。输出schema：" + json.dumps(DiagnosisV3.model_json_schema(), ensure_ascii=False)
        + "。证据：" + json.dumps(original["evidence"], ensure_ascii=False)
    )
    return {"case_id": "a7-downstream-timeout-v3-offline", "schema_version": "downstream-units-v3",
            "executed": False, "evidence": original["evidence"], "prompt": prompt,
            "format_example": example, "output_schema": DiagnosisV3.model_json_schema()}
