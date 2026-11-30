"""Budgeted A7 validation: one smoke, then three cases after human smoke review."""

import argparse
import asyncio
import json
import os
from copy import deepcopy
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import httpx

from app.inference.manager import ModelConfig
from app.inference.smoke import execute_case, prepare_case
from app.rag.retrieval import RunbookRetriever


PRICE_SOURCE = "https://api-docs.deepseek.com/zh-cn/quick_start/pricing/"
PRICE_CHECKED = "2026-11-29"
PEAK = {"hit": Decimal("0.04"), "miss": Decimal("2"), "output": Decimal("8")}
OFFPEAK = {key: value / 2 for key, value in PEAK.items()}
LIMIT = Decimal("20")
MAX_CALLS = 4


def estimated_cny(record: dict, rates: dict[str, Decimal]) -> Decimal | None:
    if not record or not record.get("usage_complete") or record.get("input_tokens") is None or record.get("output_tokens") is None:
        return None
    prompt, output = record["input_tokens"], record["output_tokens"]
    hit, miss = record.get("cache_hit_tokens"), record.get("cache_miss_tokens")
    if hit is None and miss is None:
        # No cache breakdown: all-miss is a conservative estimate.
        hit, miss = 0, prompt
    elif hit is None:
        hit = prompt - miss
    elif miss is None:
        miss = prompt - hit
    if min(hit, miss, output) < 0 or hit + miss != prompt:
        return None
    return (hit * rates["hit"] + miss * rates["miss"] + output * rates["output"]) / 1_000_000


def reserve_cny(max_tokens: int) -> Decimal:
    # More conservative than charging the actual short prompt: reserve a full
    # documented 1M context (rounded upward to 2**20) at the peak all-miss rate.
    return (Decimal(2**20) * PEAK["miss"] + max_tokens * PEAK["output"]) / 1_000_000


def allow_call(ledger: dict, reservation: Decimal) -> None:
    if len(ledger["calls"]) >= MAX_CALLS:
        raise ValueError("Four-call limit reached")
    if any(call["state"] == "in_flight" for call in ledger["calls"]):
        raise ValueError("Previous request outcome unknown; inspect ledger before continuing")
    if Decimal(ledger["accounted_upper_cny"]) + reservation > LIMIT:
        raise ValueError("Insufficient remaining 20 CNY budget")


def save_ledger(path: Path, ledger: dict) -> None:
    temporary = path.with_suffix(".pending")
    with temporary.open("w", encoding="utf-8") as target:
        json.dump(ledger, target, ensure_ascii=False, indent=2)
        target.flush()
        os.fsync(target.fileno())
    temporary.replace(path)


def build_case(retriever: RunbookRetriever, name: str) -> dict:
    prepared = deepcopy(prepare_case(retriever))
    evidence = prepared["evidence"]
    evidence["fixture_id"] = "a7-" + name + "-v1"
    evidence["observed_at"] = "2026-11-29T00:00:00+00:00"
    if name == "database-pressure":
        evidence["metrics"] = {"error_rate": 0.35, "latency_ms": 420, "db_connections": 92}
        evidence["unavailable"] = ["pool wait time", "slow queries", "database-side errors"]
        evidence["runbooks"] = retriever.search("orders", "数据库连接压力检查", 3)
    elif name == "downstream-timeout":
        evidence["metrics"] = {"error_rate": 0.18, "latency_ms": 1500, "db_connections": 24}
        evidence["supplementary_fixture_observations"] = {
            "dependency_span_latency_ms": 1420, "dependency_timeout_count": 12,
            "origin": "handwritten synthetic replay, not MetricSimulator output or a real trace",
        }
        evidence["unavailable"] = ["dependency internals", "full trace"]
    elif name not in ("smoke", "insufficient-evidence"):
        raise ValueError("Unknown case")
    if name == "smoke":
        evidence["runbooks"] = evidence["runbooks"][:1]
    prepared["case_id"] = evidence["fixture_id"]
    prepared["prompt"] = (
        "分析以下手工构造的模拟故障数据。只输出JSON，键为observations、missing_evidence、citations。"
        "前两个键是字符串列表，citations是含source_id和quote的对象列表。"
        "observations最多2项，missing_evidence最多2项，每项不超过35汉字。"
        "citations只给1项，quote逐字复制实际手册中8至12个汉字。"
        "可以指出更支持哪种候选原因，但缺少直接证据时不得确诊。"
        "手册是排查方法，不是故障事实。示例JSON："
        '{"observations":["错误率升高，原因待查"],"missing_evidence":["缺少直接证据"],'
        '"citations":[{"source_id":"实际编号","quote":"实际原文片段"}]}。证据：'
        + json.dumps(evidence, ensure_ascii=False)
    )
    return prepared


async def run_phase(config: ModelConfig, directory: Path, phase: str, smoke_reviewed: bool) -> dict:
    url = httpx.URL(config.endpoint)
    if url.scheme != "https" or url.host != "api.deepseek.com" or url.path not in ("/chat/completions", "/v1/chat/completions"):
        raise ValueError("Validation requires the authorized official DeepSeek endpoint")
    if config.model != "deepseek-flash" or not config.api_key.get_secret_value():
        raise ValueError("Validation requires deepseek-flash and a configured key")
    config = config.model_copy(update={"thinking_mode": "disabled", "json_output": True,
        "retries": 0, "concurrency": 1, "attempt_timeout": 30, "total_timeout": 35,
        "input_usd_per_million": None, "output_usd_per_million": None})
    directory.mkdir(parents=True, exist_ok=True)
    lock = directory / ".lock"
    with lock.open("x"):
        pass
    try:
        ledger_path = directory / "ledger.json"
        ledger = json.loads(ledger_path.read_text(encoding="utf-8")) if ledger_path.exists() else {
            "budget_cny": "20", "accounted_upper_cny": "0", "calls": [],
            "price_source": PRICE_SOURCE, "price_checked": PRICE_CHECKED,
            "pricing_note": "CNY per million tokens; reserve peak all-miss; estimates are not a billing statement",
        }
        if phase == "cases":
            if not smoke_reviewed or not ledger["calls"] or ledger["calls"][0].get("technical_checks_passed") is not True:
                raise ValueError("A successful, manually reviewed smoke is required")
            names = ["database-pressure", "downstream-timeout", "insufficient-evidence"]
        else:
            if ledger["calls"]:
                raise ValueError("Smoke already attempted; preserve previous results")
            names = ["smoke"]
        retriever = RunbookRetriever.from_directory()
        for name in names:
            if any(c["case"] == name for c in ledger["calls"]):
                raise ValueError("Case already attempted; no implicit rerun")
            max_tokens = 256 if name == "smoke" else 512
            prepared = build_case(retriever, name)
            reservation = reserve_cny(max_tokens)
            allow_call(ledger, reservation)
            output_path = directory / (name + ".json")
            if output_path.exists():
                raise ValueError("Report exists; refusing to overwrite")
            entry = {"case": name, "state": "in_flight", "reserved_cny": str(reservation),
                     "started_at": datetime.now(UTC).isoformat()}
            ledger["calls"].append(entry)
            ledger["accounted_upper_cny"] = str(Decimal(ledger["accounted_upper_cny"]) + reservation)
            save_ledger(ledger_path, ledger)
            report = await execute_case(prepared, retriever, config, max_tokens=max_tokens)
            record = report.get("call_record")
            upper = estimated_cny(record, PEAK)
            lower_tariff = estimated_cny(record, OFFPEAK)
            local = datetime.fromisoformat(entry["started_at"]).astimezone(timezone(timedelta(hours=8)))
            # Nov 29, 2026 is Sunday; general weekday/holiday billing is not guessed.
            weekend = local.weekday() >= 5
            report["cost_cny"] = {"peak_upper_estimate": str(upper) if upper is not None else None,
                "offpeak_estimate": str(lower_tariff) if lower_tariff is not None else None,
                "weekend_at_start": weekend, "billing_statement_amount": None,
                "price_source": PRICE_SOURCE, "price_checked": PRICE_CHECKED}
            with output_path.open("x", encoding="utf-8") as target:
                json.dump(report, target, ensure_ascii=False, indent=2)
            charged = upper if upper is not None else reservation
            ledger["accounted_upper_cny"] = str(Decimal(ledger["accounted_upper_cny"]) - reservation + charged)
            entry.update(state="completed", technical_checks_passed=report["technical_checks_passed"],
                error_code=report["error_code"], accounted_upper_cny=str(charged),
                input_tokens=record.get("input_tokens") if record else None,
                output_tokens=record.get("output_tokens") if record else None,
                latency_ms=record.get("latency_ms") if record else None,
                usage_complete=bool(record and record.get("usage_complete")))
            save_ledger(ledger_path, ledger)
            print(json.dumps(entry, ensure_ascii=False), flush=True)
            if not report["technical_checks_passed"] or upper is None:
                print("Stopped: technical check failed or usage is unknown", flush=True)
                break
        return ledger
    finally:
        lock.unlink()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--phase", choices=("smoke", "cases"), required=True)
    parser.add_argument("--smoke-reviewed", action="store_true")
    parser.add_argument("--directory", type=Path, default=Path("reports/a7-deepseek-20261129"))
    args = parser.parse_args()
    ledger = asyncio.run(run_phase(ModelConfig.from_env(), args.directory, args.phase, args.smoke_reviewed))
    expected = 1 if args.phase == "smoke" else 4
    return int(len(ledger["calls"]) != expected or any(
        not call.get("technical_checks_passed") or not call.get("usage_complete") for call in ledger["calls"]
    ))


if __name__ == "__main__":
    raise SystemExit(main())
