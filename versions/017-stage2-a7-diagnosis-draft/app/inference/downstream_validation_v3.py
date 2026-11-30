"""One authorized v3.1 request, after offline length and cumulative-cost checks."""

import argparse
import asyncio
import hashlib
import json
import math
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import httpx

from app.inference.deepseek_validation import LIMIT, OFFPEAK, PEAK, estimated_cny, reserve_cny, save_ledger
from app.inference.downstream_contract_v3 import DiagnosisV3, format_example
from app.inference.downstream_scoring_v3 import assess_v3
from app.inference.manager import CompatibleProvider, InferenceError, InferenceManager, ModelConfig
from app.rag.retrieval import RunbookRetriever


OUTPUT_LIMIT = 4096
OFFICIAL = {
    "checked": "2026-11-29",
    "pricing": "https://api-docs.deepseek.com/zh-cn/quick_start/pricing/",
    "token_estimation": "https://api-docs.deepseek.com/zh-cn/quick_start/token_usage/",
    "completion": "https://api-docs.deepseek.com/zh-cn/api/create-chat-completion/",
}


def complete_length_example(evidence: dict) -> dict:
    """Human-written length fixture, NEVER sent as a diagnosis or model result."""
    body = format_example()
    quote = {"source_id": "orders-downstream#checks", "quote": "检查故障时间窗内的依赖调用耗时、超时次数和依赖服务状态。"}
    source = next(r for r in evidence["runbooks"] if r["source_id"] == quote["source_id"])
    if quote["quote"] not in source["text"]:
        raise ValueError("Length fixture quote unavailable")
    body["citations"], body["citation_gaps"] = [quote], []
    body["candidate_causes"][0].update(cause="疑似下游超时", supporting_evidence_ids=[
        "supplementary_fixture_observations.dependency_span_latency_ms",
        "supplementary_fixture_observations.dependency_timeout_count"])
    body["diagnosis_summary"] = "已有订单及补充依赖观测，可提出下游超时候选；仍需时间窗、请求关联和依赖内部状态，尚未确诊。补充回放为手工合成。"
    body["conclusions"][0].update(statement="输入包含五项数值事实；订单与补充依赖数据均为模拟回放。")
    body["conclusions"][1].update(statement="补充依赖观测可用于候选调查，但没有证实同一请求的因果关系。",
        observation_ids=body["candidate_causes"][0]["supporting_evidence_ids"], gaps=["缺少请求关联与基线比较。"])
    body["conclusions"][2].update(statement="继续检查依赖耗时、超时次数及依赖状态，并关联故障请求。",
        runbook_citations=[quote], gaps=[])
    body["conclusions"][3].update(statement="输入明确缺少依赖内部状态与完整调用链，本例根因仍待验证。")
    DiagnosisV3.model_validate(body)
    return body


def rough_tokens(text: str) -> int:
    chinese = sum("\u4e00" <= ch <= "\u9fff" for ch in text)
    return math.ceil(chinese * 0.6 + (len(text) - chinese) * 0.3)


def preflight(root: Path) -> dict:
    paths = [root / "reports/a7-v3-evidence-contract/prepared-prompt-v3.json",
             root / "reports/a7-deepseek-20261129/ledger.json",
             root / "reports/a7-downstream-revision-v2/ledger-v2.json",
             root / "reports/a7-downstream-revision-v2/request-response-v2.json"]
    prepared, base, prior, v2 = [json.loads(p.read_text(encoding="utf-8")) for p in paths]
    if (len(base["calls"]) != 4 or any(c["state"] != "completed" for c in base["calls"])
            or prior["state"] != "completed" or prior["new_request_limit"] != 1):
        raise ValueError("Historical budget contains incomplete/unknown requests")
    if prior["parent_ledger_sha256"] != hashlib.sha256(paths[1].read_bytes()).hexdigest():
        raise ValueError("Parent ledger hash mismatch")
    prior_upper = Decimal(prior["accounted_upper_cny"])
    if prior_upper != Decimal(base["accounted_upper_cny"]) + Decimal(prior["new_accounted_upper_cny"]):
        raise ValueError("Cumulative budget chain mismatch")
    new_prior = estimated_cny(v2["call_record"], PEAK)
    if new_prior is None or new_prior != Decimal(prior["new_accounted_upper_cny"]):
        raise ValueError("Prior usage and ledger mismatch")
    sample = complete_length_example(prepared["evidence"])
    sample_text = json.dumps(sample, ensure_ascii=False, separators=(",", ":"))
    # No tokenizer download or extra model request. Cross-check the official
    # heuristic against the saved v2 response's measured tokens/UTF-8 bytes.
    v2_ratio = v2["call_record"]["output_tokens"] / len(v2["raw_output"].encode())
    calibrated = math.ceil(len(sample_text.encode()) * v2_ratio)
    rough = rough_tokens(sample_text)
    buffered = math.ceil(max(calibrated, rough) * 2 + 256)
    if OUTPUT_LIMIT < buffered:
        raise ValueError("Output limit cannot cover the buffered full-length fixture")
    prompt = prepared["prompt"] + "。必须完整报告五项事实，结论可按事实、候选、方法、限制分组，逐条给来源和缺口。用简洁JSON，不省略必需字段。"
    if len(prompt) > 16000:
        raise ValueError("Prompt exceeds Manager input character limit")
    reservation = reserve_cny(OUTPUT_LIMIT)
    if Decimal(prior["budget_cny"]) != LIMIT or prior_upper + reservation > LIMIT:
        raise ValueError("Insufficient cumulative 20 CNY budget")
    return {"protocol": "v3.1-one-real-call", "output_limit": OUTPUT_LIMIT,
            "evidence": prepared["evidence"], "prompt": prompt,
            "history_sha256": {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest() for p in paths},
            "length_example_not_model_output": sample,
            "token_estimate": {"method": "Official approximate character ratios + saved v2 usage/byte calibration; not exact tokenization",
                               "sample_chars": len(sample_text), "sample_utf8_bytes": len(sample_text.encode()),
                               "character_estimate": rough, "v2_calibrated_estimate": calibrated,
                               "buffered_target": buffered, "request_prompt_estimate": rough_tokens(prompt),
                               "exact_tokenizer_available": False, "actual_usage_authoritative": True},
            "budget": {"limit_cny": str(LIMIT), "previous_peak_upper_cny": str(prior_upper),
                       "reservation_peak_cny": str(reservation), "reserved_cumulative_cny": str(prior_upper + reservation),
                       "remaining_after_reservation_cny": str(LIMIT - prior_upper - reservation),
                       "reservation_policy": "2**20 input tokens, all cache-miss, peak price, plus full output cap"},
            "sources": OFFICIAL}


class RecordingProvider(CompatibleProvider):
    """Retain model text before the Manager classifies length/format errors."""
    last_reply = None

    async def complete(self, prompt: str, max_tokens: int):
        self.last_reply = await super().complete(prompt, max_tokens)
        return self.last_reply


async def run_once(config: ModelConfig, root: Path, directory: Path,
                   transport: httpx.AsyncBaseTransport | None = None) -> dict:
    url = httpx.URL(config.endpoint)
    if (url.scheme != "https" or url.host != "api.deepseek.com" or url.path != "/chat/completions"
            or config.model != "deepseek-flash" or not config.api_key.get_secret_value()):
        raise ValueError("Use the authorized official endpoint, model and configured key")
    plan = preflight(root)
    # No file or network side effects before configuration, size and budget pass.
    directory.mkdir(parents=True, exist_ok=False)
    config = config.model_copy(update={"thinking_mode": "disabled", "json_output": True,
        "retries": 0, "concurrency": 1, "attempt_timeout": 60, "total_timeout": 65,
        "max_output_tokens_limit": OUTPUT_LIMIT, "input_usd_per_million": None, "output_usd_per_million": None})
    ledger = {"state": "in_flight", "new_request_limit": 1, "reserved_requests": 1,
              "started_at": datetime.now(UTC).isoformat(), **plan["budget"],
              "history_sha256": plan["history_sha256"], "accounted_upper_cny": plan["budget"]["reserved_cumulative_cny"]}
    save_ledger(directory / "ledger-v3.json", ledger)
    (directory / "preflight.json").write_text(json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf-8")
    report = {"case_id": "a7-downstream-v3.1-real", "executed": True, "retry_limit": 0,
              "request_body": {"model": config.model, "messages": [{"role": "user", "content": plan["prompt"]}],
                               "max_tokens": OUTPUT_LIMIT, "temperature": 0, "thinking": {"type": "disabled"},
                               "response_format": {"type": "json_object"}},
              "evidence": plan["evidence"], "raw_output": None, "finish_reason": None,
              "call_record": None, "error_code": None, "assessment": None,
              "config": config.model_dump(mode="json", exclude={"api_key"})}
    async with httpx.AsyncClient(transport=transport, trust_env=False) as client:
        provider = RecordingProvider(config, client)
        manager = InferenceManager(provider)
        try:
            result = await manager.generate(plan["prompt"], max_tokens=OUTPUT_LIMIT)
        except InferenceError as error:
            report["error_code"] = error.code
            report["call_record"] = error.record.model_dump() if error.record else None
        else:
            report["call_record"] = result.record.model_dump()
        if provider.last_reply is not None:
            reply = provider.last_reply
            report["raw_output"], report["finish_reason"] = reply.text, reply.finish_reason
            (directory / "response-raw.txt").write_bytes(reply.text.encode("utf-8"))
            (directory / "provider-reply.json").write_text(reply.model_dump_json(indent=2), encoding="utf-8")
            if report["error_code"] is None and reply.finish_reason == "stop":
                report["assessment"] = assess_v3(reply.text, plan["evidence"], RunbookRetriever.from_directory())
                if not report["assessment"]["structure"]["passed"]:
                    report["error_code"] = "invalid_model_output"
            elif report["error_code"] is None:
                report["error_code"] = "unconfirmed_completion"
    upper = estimated_cny(report["call_record"], PEAK)
    offpeak = estimated_cny(report["call_record"], OFFPEAK)
    ledger.update(state="completed" if upper is not None else "usage_unknown_stop",
                  new_accounted_upper_cny=str(upper) if upper is not None else ledger["reservation_peak_cny"],
                  accounted_upper_cny=str(Decimal(ledger["previous_peak_upper_cny"]) +
                                         (upper if upper is not None else Decimal(ledger["reservation_peak_cny"]))),
                  error_code=report["error_code"])
    report["cost_cny"] = {"peak_upper_estimate": str(upper) if upper is not None else None,
                          "offpeak_estimate": str(offpeak) if offpeak is not None else None,
                          "billing_statement_amount": None, "price_source": OFFICIAL["pricing"]}
    (directory / "request-response-v3.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    save_ledger(directory / "ledger-v3.json", ledger)
    if any(hashlib.sha256((root / p).read_bytes()).hexdigest() != sha for p, sha in plan["history_sha256"].items()):
        raise RuntimeError("Historical input changed; no additional request is permitted")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", action="store_true")
    args = parser.parse_args()
    root = Path.cwd()
    if args.execute:
        report = asyncio.run(run_once(ModelConfig.from_env(), root, root / "reports/a7-v3-real-validation"))
        print(json.dumps({"error_code": report["error_code"], "finish_reason": report["finish_reason"],
                          "call_record": report["call_record"], "cost_cny": report["cost_cny"]}, ensure_ascii=False))
    else:
        plan = preflight(root)
        output = root / "reports/a7-v3-length-preflight.json"
        with output.open("x", encoding="utf-8") as target:
            json.dump(plan, target, ensure_ascii=False, indent=2)
        print(json.dumps({"output": str(output), "token_estimate": plan["token_estimate"],
                          "output_limit": plan["output_limit"], "budget": plan["budget"]}, ensure_ascii=False))


if __name__ == "__main__":
    main()
