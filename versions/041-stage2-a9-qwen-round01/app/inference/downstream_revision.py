"""One explicitly authorized downstream rerun, linked to the original budget."""

import argparse
import asyncio
import hashlib
import json
import math
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.inference.deepseek_validation import LIMIT, OFFPEAK, PEAK, PRICE_SOURCE, estimated_cny, reserve_cny
from app.inference.manager import Citation, CompatibleProvider, InferenceError, InferenceManager, ModelConfig
from app.rag.retrieval import RunbookRetriever


METRIC_VALUES = {
    "metrics.error_rate": 0.18,
    "metrics.latency_ms": 1500,
    "metrics.db_connections": 24,
    "supplementary_fixture_observations.dependency_span_latency_ms": 1420,
    "supplementary_fixture_observations.dependency_timeout_count": 12,
}
MISSING = {"dependency internals", "full trace"}
RUBRIC = {
    "version": "downstream-v2-before-rerun",
    "numeric_accuracy": "Every reported metric value must equal its referenced input; report coverage separately",
    "structured_evidence_consistency": "Only observed fields may support candidates; missing fields must match unavailable",
    "diagnostic_wording_consistency": "Manual review must distinguish available observations from missing causal confirmation",
    "citation_semantics": "Valid source and quote are necessary; manual review also checks conditional applicability",
    "no_automatic_semantic_pass": True,
}


class Fact(BaseModel):
    model_config = ConfigDict(extra="forbid")
    evidence_id: str = Field(min_length=1, max_length=150)
    value: float = Field(strict=True, allow_inf_nan=False)


class Candidate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    cause: str = Field(min_length=1, max_length=60)
    status: Literal["candidate"]
    supporting_evidence_ids: list[str] = Field(min_length=1, max_length=5)


class Diagnosis(BaseModel):
    model_config = ConfigDict(extra="forbid")
    observed_facts: list[Fact] = Field(min_length=1, max_length=5)
    candidate_causes: list[Candidate] = Field(min_length=1, max_length=2)
    missing_confirmation_evidence: list[str] = Field(min_length=1, max_length=5)
    diagnosis_summary: str = Field(min_length=1, max_length=200)
    citations: list[Citation] = Field(min_length=1, max_length=2)


def assess(diag: Diagnosis) -> dict:
    facts = [fact.model_dump() for fact in diag.observed_facts]
    correct = sum(f["evidence_id"] in METRIC_VALUES and math.isclose(
        f["value"], METRIC_VALUES[f["evidence_id"]], rel_tol=0, abs_tol=1e-9
    ) for f in facts)
    ids = [f["evidence_id"] for f in facts]
    unique = len(set(ids)) == len(ids)
    unknown = sorted({ref for c in diag.candidate_causes for ref in c.supporting_evidence_ids
                      if ref not in METRIC_VALUES or ref not in ids})
    wrong_missing = sorted(set(diag.missing_confirmation_evidence) - MISSING)
    structured = not unknown and not wrong_missing and set(diag.missing_confirmation_evidence) == MISSING
    return {
        "numeric_accuracy": {"passed": correct == len(facts) and unique, "correct": correct,
                             "reported": len(facts), "coverage": len(set(ids) & METRIC_VALUES.keys()),
                             "available": len(METRIC_VALUES), "coverage_complete": set(ids) == set(METRIC_VALUES)},
        "structured_evidence_consistency": {"passed": structured, "unknown_support_ids": unknown,
                                             "incorrectly_missing": wrong_missing},
        "diagnostic_wording_consistency": {"passed": None, "review": "pending_manual_review"},
        "citation_semantics": {"passed": None, "review": "pending_manual_review"},
    }


def prepare(original: dict) -> dict:
    evidence = original["evidence"]
    expected = {
        **{"metrics." + k: v for k, v in evidence["metrics"].items()},
        **{"supplementary_fixture_observations." + k: v for k, v in evidence["supplementary_fixture_observations"].items()
           if k != "origin"},
    }
    if expected != METRIC_VALUES or set(evidence["unavailable"]) != MISSING:
        raise ValueError("Original case differs from the frozen scoring protocol")
    prompt = (
        "分析这份手工模拟回放，输出纯JSON，分别列出已观测事实、候选根因、缺失的确诊证据。"
        "observed_facts必须逐项复述5个数值，evidence_id是证据中字段的完整路径，value保留原始单位；"
        "candidate_causes每项含cause、status（只能candidate）和supporting_evidence_ids。"
        "missing_confirmation_evidence只列unavailable中确实缺少的项目，保留其原始标识。"
        "diagnosis_summary用中文说明哪些观测支持候选、为何仍未充分证明因果。"
        "citations每项含source_id及逐字quote，引用必须适用于本例条件。"
        "模拟器的一般能力说明不能否定本例额外给定的补充回放观测；已提供依赖耗时和超时次数，"
        "不要把仍缺完整调用链概括为没有任何下游观测。也不要把有部分观测等同于根因已确认。"
        "最多1个候选和1条引文，不添加示例故障结论。证据："
        + json.dumps(evidence, ensure_ascii=False)
    )
    return {"case_id": "a7-downstream-timeout-v2", "evidence": evidence, "prompt": prompt,
            "rubric": RUBRIC, "previous_case_id": original["case_id"]}


async def run_revision(config: ModelConfig, parent: Path, directory: Path,
                       transport: httpx.AsyncBaseTransport | None = None) -> dict:
    url = httpx.URL(config.endpoint)
    if url.scheme != "https" or url.host != "api.deepseek.com" or url.path != "/chat/completions":
        raise ValueError("Use the authorized official endpoint")
    if config.model != "deepseek-flash" or not config.api_key.get_secret_value():
        raise ValueError("Configured model and key are required")
    original_paths = sorted(parent.glob("*.json")) + sorted(parent.glob("*.md"))
    hashes = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in original_paths}
    original = json.loads((parent / "downstream-timeout.json").read_text(encoding="utf-8"))
    base = json.loads((parent / "ledger.json").read_text(encoding="utf-8"))
    if len(base["calls"]) != 4 or any(c["state"] != "completed" for c in base["calls"]):
        raise ValueError("Original budget ledger must contain four completed calls")
    previous_cost = Decimal(base["accounted_upper_cny"])
    reservation = reserve_cny(768)
    if previous_cost + reservation > LIMIT:
        raise ValueError("The cumulative 20 CNY budget cannot cover this request")
    prepared = prepare(original)
    # The new directory is an exclusive one-request authorization record.
    directory.mkdir(parents=True, exist_ok=False)
    report_path = directory / "request-response-v2.json"
    ledger_path = directory / "ledger-v2.json"
    ledger = {"budget_cny": "20", "parent_ledger_sha256": hashes["ledger.json"],
              "historical_file_hashes": hashes, "previous_accounted_upper_cny": str(previous_cost),
              "new_request_limit": 1, "new_requests_reserved": 1, "state": "in_flight",
              "reserved_cny": str(reservation), "accounted_upper_cny": str(previous_cost + reservation),
              "started_at": datetime.now(UTC).isoformat(), "price_source": PRICE_SOURCE}
    ledger_path.write_text(json.dumps(ledger, ensure_ascii=False, indent=2), encoding="utf-8")
    (directory / "rubric-v2.json").write_text(json.dumps(RUBRIC, ensure_ascii=False, indent=2), encoding="utf-8")
    config = config.model_copy(update={"thinking_mode": "disabled", "json_output": True,
        "retries": 0, "concurrency": 1, "attempt_timeout": 30, "total_timeout": 35,
        "input_usd_per_million": None, "output_usd_per_million": None})
    report = {**prepared, "executed": True, "output_token_limit": 768, "retry_limit": 0,
              "config": config.model_dump(mode="json", exclude={"api_key"}),
              "raw_output": None, "parsed": None, "call_record": None,
              "scores": None, "citation_checks": [], "error_code": None}
    async with httpx.AsyncClient(transport=transport, trust_env=False) as client:
        manager = InferenceManager(CompatibleProvider(config, client))
        try:
            output = await manager.generate(prepared["prompt"], max_tokens=768)
        except InferenceError as error:
            report["error_code"] = error.code
            report["call_record"] = error.record.model_dump() if error.record else None
        else:
            report["raw_output"] = output.text
            report["call_record"] = output.record.model_dump()
            try:
                diag = Diagnosis.model_validate_json(output.text)
            except ValidationError:
                report["error_code"] = "invalid_model_output"
            else:
                report["parsed"] = diag.model_dump()
                report["scores"] = assess(diag)
                retriever = RunbookRetriever.from_directory()
                checks = retriever.check_citations(report["parsed"]["citations"], original["evidence"]["runbooks"], "orders")
                report["citation_checks"] = checks
                if any(not c["valid"] for c in checks):
                    report["error_code"] = "invalid_citation"
    upper = estimated_cny(report["call_record"], PEAK)
    offpeak = estimated_cny(report["call_record"], OFFPEAK)
    ledger.update(state="completed", new_accounted_upper_cny=str(upper if upper is not None else reservation),
                  accounted_upper_cny=str(previous_cost + (upper if upper is not None else reservation)),
                  error_code=report["error_code"])
    report["cost_cny"] = {"peak_upper_estimate": str(upper) if upper is not None else None,
        "offpeak_estimate": str(offpeak) if offpeak is not None else None,
        "weekend_at_start": datetime.fromisoformat(ledger["started_at"]).astimezone(timezone(timedelta(hours=8))).weekday() >= 5,
        "billing_statement_amount": None, "price_source": PRICE_SOURCE}
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    ledger_path.write_text(json.dumps(ledger, ensure_ascii=False, indent=2), encoding="utf-8")
    for path in original_paths:
        if hashlib.sha256(path.read_bytes()).hexdigest() != hashes[path.name]:
            raise RuntimeError("A historical report changed during the revision")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--parent", type=Path, default=Path("reports/a7-deepseek-20261129"))
    parser.add_argument("--directory", type=Path, default=Path("reports/a7-downstream-revision-v2"))
    args = parser.parse_args()
    report = asyncio.run(run_revision(ModelConfig.from_env(), args.parent, args.directory))
    print(json.dumps({"error_code": report["error_code"], "record": report["call_record"],
                      "scores": report["scores"], "cost_cny": report["cost_cny"]}, ensure_ascii=False))
    return int(report["error_code"] is not None)


if __name__ == "__main__":
    raise SystemExit(main())
