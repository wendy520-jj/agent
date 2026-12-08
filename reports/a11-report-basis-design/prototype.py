"""Offline contract prototype only, never imported by a live Agent/launcher.

No prompts, provider, tool execution or semantic auto-grading. Structural ID
checks are intentionally unable to prove that a rule supports a hypothesis.
"""
from copy import deepcopy
import importlib
import json
from typing import Literal

from pydantic import Field, model_validator

v4 = importlib.import_module("reports.a11-v4-minimal.report")


class Conclusion(v4.AtomicConclusion):
    kind: Literal["observation", "candidate", "method", "rule", "limitation"]
    basis_ids: list[str] = Field(default_factory=list, max_length=2,
        description="候选确实借用的独立一般条件规则ID；纯观测驱动候选填[]，不得链接方法或限制")

    @model_validator(mode="after")
    def separate_evidence_roles(self):
        if self.kind == "candidate" and self.citations:
            raise ValueError("Candidate uses observations and conditions, not inline handbook citations")
        if self.kind != "candidate" and self.basis_ids:
            raise ValueError("Only candidates can link general rules")
        if len(self.basis_ids) != len(set(self.basis_ids)):
            raise ValueError("Duplicate rule links")
        if self.kind == "rule" and (not self.citations or self.evidence_ids):
            raise ValueError("General rule requires handbook citation, not incident numeric IDs")
        return self


class Draft(v4.AtomicDraft):
    conclusions: list[Conclusion] = Field(min_length=1, max_length=8)

    @model_validator(mode="after")
    def check_links(self):
        ids = {c.conclusion_id: c for c in self.conclusions}
        if len(ids) != len(self.conclusions):
            raise ValueError("Duplicate conclusion IDs")
        for c in self.conclusions:
            for name in c.basis_ids:
                if name not in ids or ids[name].kind != "rule":
                    raise ValueError("Basis must reference an existing rule, not a method/limitation/candidate")
        return self


def inspect(raw, catalogue, retriever):
    """Projection only to reuse existing numeric/source checks, NOT a new score.

    `rule -> method` is a validation adapter for legacy quote extraction. It is
    not a report conversion and cannot count a general rule as a real method.
    """
    parsed = Draft.model_validate_json(raw)
    data = parsed.model_dump()
    proxy = deepcopy(data)
    for c in proxy["conclusions"]:
        c.pop("basis_ids")
        if c["kind"] == "rule":
            c["kind"] = "method"
    checked = v4.assess_v4(json.dumps(proxy, ensure_ascii=False), catalogue, retriever)
    return {"prototype_only": True, "structure_and_links_passed": True,
        "numeric_source_integrity_passed": checked["checks"]["integrity_passed"],
        "quote_extraction": checked["quote_extraction"],
        "actual_method_present": any(c.kind == "method" and c.citations for c in parsed.conclusions),
        "basis_edges": [{"candidate_id": c.conclusion_id, "rule_id": name,
            "semantic_support": "pending_independent_review"} for c in parsed.conclusions for name in c.basis_ids],
        "semantic_status": "pending_independent_review", "model_quality_score": None,
        "new_model_calls": 0, "selected": data}
