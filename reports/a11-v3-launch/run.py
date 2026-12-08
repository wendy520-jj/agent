"""One-shot frozen16-task launch. Default CLI is read-only preparation.

No reference answers or semantic reviews are loaded by execute(). A new
response-bound user approval is required before credentials or HTTP setup.
"""
import argparse
import asyncio
from dataclasses import asdict
from datetime import datetime, UTC
from decimal import Decimal
import hashlib
import importlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

import httpx

from app.inference.manager import CompatibleProvider, InferenceManager, ModelConfig
from app.investigation.correcting_session import SharedBudget
from app.investigation.inputs import InitialAlert
from app.investigation.session_v3 import run_v3
from app.rag.retrieval_v3 import AliasRunbookRetriever

ROOT = Path(__file__).resolve().parent
REPO = ROOT.parents[1]
DATA = REPO / "reports/a11-v3-fix"
BATCH_ID = "a11-v3-2f979b5-paired-001"
SCHEDULE_PATH = ROOT / "PLAN.json"
CORE_FREEZE_SHA = "99fc7c1af73bea00dc6ef9b59452f5e1b737e85e859a7c8d6748402b3bfd9910"
core = importlib.import_module("reports.a11-v3-fix.freeze")
rec = importlib.import_module("reports.a11-concentrated-fix.recording")
fixtures = importlib.import_module("reports.a11-concentrated-fix.harness")
legacy = importlib.import_module("reports.final-five-call-acceptance.run")


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def save(path, value):
    rec.save(path, value)


def verify_freeze():
    if core.verify()["manifest_sha256"] != CORE_FREEZE_SHA:
        raise PermissionError("Frozen2f979b5 core changed")
    path = ROOT / "freeze.json"
    frozen = load(path)
    if frozen["core_freeze_sha256"] != CORE_FREEZE_SHA:
        raise PermissionError("Wrong core manifest")
    for name, expected in frozen["files"].items():
        if core.fingerprint((REPO / name).read_bytes()) != expected:
            raise PermissionError("Frozen launch files changed: " + name)
    return core.fingerprint(path.read_bytes())


def schedule():
    return [(row["case"], arm) for row in load(SCHEDULE_PATH)["schedule"] for arm in row["arms"]]


def verify_approval(path, integrity_check=verify_freeze):
    freeze_sha = integrity_check()
    if not path.exists():
        raise PermissionError("This one-shot56-call/8CNY batch has no new user approval")
    approval = load(path)
    if not (approval.get("approved") is True and approval.get("batch_id") == BATCH_ID
        and approval.get("freeze_sha256") == freeze_sha and approval.get("max_calls") == 56
        and approval.get("max_cny") == "8" and approval.get("tasks") == 16
        and approval.get("network_retries") == 0 and approval.get("max_explicit_corrections_per_task") == 1):
        raise PermissionError("Approval does not match this frozen one-shot batch")
    return freeze_sha


def load_config():
    price = load(ROOT / "price-check.json")
    if (Decimal(price["peak_cache_miss_input_cny_per_million"]) > 2
            or Decimal(price["peak_output_cny_per_million"]) > 8):
        raise ValueError("Tariff exceeds frozen reservation; stop for new approval")
    if legacy.setting("AIOPS_LLM_ENDPOINT") != rec.ENDPOINT or legacy.setting("AIOPS_LLM_MODEL") != "deepseek-flash":
        raise ValueError("Configured endpoint/model mismatch")
    config = ModelConfig(endpoint=rec.ENDPOINT, model="deepseek-flash", api_key=legacy.setting("AIOPS_LLM_API_KEY"),
        thinking_mode="disabled", retries=0, concurrency=1, attempt_timeout=40, total_timeout=45,
        json_output=True, max_output_tokens_limit=2048)
    if not config.api_key.get_secret_value():
        raise ValueError("Missing API credential")
    return config


class CheckedTransport(rec.RecordingTransportV2):
    def __init__(self, *args, expected_freeze_sha, integrity_check=verify_freeze, **kwargs):
        super().__init__(*args, **kwargs)
        self.integrity_check = integrity_check
        self.expected_freeze_sha = expected_freeze_sha

    async def handle_async_request(self, request):
        try:
            if self.integrity_check() != self.expected_freeze_sha:
                raise PermissionError("Freeze manifest itself changed")
        except Exception:
            self.global_ledger["stop_reason"] = "freeze_changed"
            save(self.output.parent / "global-budget.json", self.global_ledger)
            raise httpx.TransportError("Frozen batch changed before request") from None
        body = json.loads(await request.aread())
        upper = len(json.dumps(body.get("messages", []), ensure_ascii=False).encode()) + 16384
        reserve = (Decimal(upper)*2 + Decimal(body.get("max_tokens", 0))*8)/1000000
        g = self.global_ledger
        if g["calls"] >= 56 or Decimal(g["reserved_cny"])+reserve > 8:
            g["stop_reason"] = "global_budget_exhausted"
            save(self.output.parent / "global-budget.json", g)
            raise httpx.TransportError("Global budget exhausted")
        if "A11_V3_REFERENCE_ONLY_NOT_FOR_MODEL" in json.dumps(body):
            g["stop_reason"] = "reference_leak_detected"
            save(self.output.parent / "global-budget.json", g)
            raise httpx.TransportError("Evaluator reference leaked")
        try:
            return await super().handle_async_request(request)
        except BaseException:
            if self.calls and self.calls[-1].get("usage"):
                usage = self.calls[-1]["usage"]
                if (usage.get("prompt_tokens", 0) > upper or usage.get("completion_tokens", 0) > body.get("max_tokens", 0)):
                    g["stop_reason"] = "usage_reservation_exceeded"
                    save(self.output.parent / "global-budget.json", g)
            raise


async def execute(approval_path, *, output=None, config_loader=load_config,
                  inner_factory=None, integrity_check=verify_freeze):
    freeze_sha = verify_approval(approval_path, integrity_check)
    # Check configuration without making a request. A config failure consumes
    # no paid attempt and no one-shot output directory.
    output = output if output is not None else ROOT / "batch"
    if output.exists():
        raise FileExistsError("Previous batch output must not be overwritten")
    config = config_loader()
    claim = {"batch_id": BATCH_ID, "freeze_sha256": freeze_sha, "core_freeze_sha256": CORE_FREEZE_SHA, "source_commit": "2f979b5",
        "approval_sha256": hashlib.sha256(approval_path.read_bytes()).hexdigest(),
        "started_at_utc": datetime.now(UTC).isoformat()}
    # Independent of output/approval filenames: changing their path does not
    # grant this batch another allowance. No automatic resume after a crash.
    with (ROOT / (BATCH_ID + ".claimed.json")).open("x", encoding="utf-8") as handle:
        json.dump(claim, handle, ensure_ascii=False, indent=2)
    output.mkdir(exist_ok=False)  # Approval cannot silently rerun this directory.
    ledger = {"calls": 0, "reserved_cny": "0", "max_calls": 56, "max_cny": "8", "stop_reason": None}
    save(output / "consumed-approval.json", claim)
    save(output / "config.json", config.model_dump(mode="json", exclude={"api_key"}))
    save(output / "global-budget.json", ledger)
    outcomes = []
    retriever = AliasRunbookRetriever.from_directory()
    for case, arm in schedule():
        folder = output / f"{case}-{arm}"; folder.mkdir(exist_ok=False)
        try:
            if integrity_check() != freeze_sha:
                raise PermissionError("Freeze manifest changed")
        except Exception:
            ledger["stop_reason"] = "freeze_changed"
        if ledger["calls"] >= 56 or Decimal(ledger["reserved_cny"]) >= 8:
            ledger["stop_reason"] = "global_budget_exhausted"
        if ledger["stop_reason"]:
            row = {"case": case, "arm": arm, "status": "skipped", "reason": ledger["stop_reason"],
                "network_requests": 0, "report_generated": False, "scoring": "not_executed"}
            save(folder / "outcome.json", row);outcomes.append(row)
            save(output / "outcomes.json", outcomes)
            continue
        budget = SharedBudget(call_cap=6)
        result, latest, failure, transport = None, None, None, None
        start = perf_counter()
        async def checkpoint(state):
            nonlocal latest
            latest = state
            save(folder / "state.json", state);save(folder / "trace.json", state["trace"])
            save(folder / "budget.json", asdict(budget))
            return True
        try:
            fixture = load(DATA / f"fixtures/{case}.json")
            alert = InitialAlert.model_validate(fixture["alert"])
            save(folder / "initial-alert.json", alert.model_dump(mode="json"))
            with TemporaryDirectory(prefix="a11-v3-batch-") as temp:
                registry = fixtures.make_registry(fixture, Path(temp) / "case.db", retriever)
                inner = inner_factory() if inner_factory else httpx.AsyncHTTPTransport(retries=0, trust_env=False)
                transport = CheckedTransport(folder, budget, ledger, inner=inner,
                    expected_freeze_sha=freeze_sha, integrity_check=integrity_check)
                async with httpx.AsyncClient(transport=transport, trust_env=False) as client:
                    result = await run_v3(InferenceManager(CompatibleProvider(config, client)), registry, alert,
                        retriever, arm=arm, budget=budget, checkpoint=checkpoint, task_id="neutral-v3-paired-evaluation")
                if result.get("state") is not None:
                    await checkpoint(result["state"])
                report = result.get("report")
                if report:
                    save(folder / "report.json", report)
                    if report.get("raw_output") is not None:
                        (folder / "report-raw.txt").write_text(report["raw_output"], encoding="utf-8")
                    if report.get("normalized_output") is not None:
                        (folder / "report-normalized.txt").write_text(report["normalized_output"], encoding="utf-8")
        except asyncio.CancelledError:
            ledger["stop_reason"] = "batch_cancelled"
            failure = "cancelled"
        except Exception as error:
            failure = type(error).__name__  # No config, credentials or raw exception text.
        finally:
            save(folder / "budget.json", asdict(budget))
            report = (result or {}).get("report") or {}
            problem = (failure or (result or {}).get("error_code") or report.get("error_code")
                       or (latest.get("stop_reason") if latest and not report else None)
                       or ("task_result_missing" if not result else None))
            row = {"case": case, "arm": arm, "status": "failed" if problem else "completed",
                "failure": problem,
                "execution_status": latest.get("status") if latest else "not_started",
                "stop_reason": latest.get("stop_reason") if latest else None,
                "model_started_calls": len(budget.records), "network_requests": len(transport.calls) if transport else 0,
                "tool_calls": latest.get("tool_calls", 0) if latest else 0,
                "report_generated": bool(result and result.get("report") and result["report"].get("raw_output")),
                "elapsed_seconds": perf_counter()-start, "reserved_cny": str(budget.reserved_cny),
                "scoring": "deferred_until_batch_end", "no_rerun": True}
            save(folder / "outcome.json", row);outcomes.append(row)
            save(output / "outcomes.json", outcomes);save(output / "global-budget.json", ledger)
    try:
        if integrity_check() != freeze_sha:
            raise PermissionError("Freeze manifest changed")
    except Exception:
        ledger["stop_reason"] = "freeze_changed"
    finished = {"batch_id": BATCH_ID, "tasks_retained": len(outcomes), "expected_tasks": 16,
        "global_budget": ledger, "freeze_sha256": freeze_sha, "core_freeze_sha256": CORE_FREEZE_SHA, "source_commit": "2f979b5", "semantic_review_status": "pending_post_batch",
        "all_results_preserved": True, "no_tuning_during_batch": True}
    save(output / "global-budget.json", ledger)
    save(output / "finished.json", finished)
    return finished


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--approval", type=Path, default=ROOT / "approval.json")
    args = parser.parse_args()
    if args.execute:
        result = asyncio.run(execute(args.approval))
    else:
        result = {"status": "prepared_waiting_for_new_approval", "batch_id": BATCH_ID,
                  "freeze_sha256": verify_freeze(), "tasks": len(schedule()), "max_calls": 56, "max_cny": "8", "paid_calls": 0, "core_freeze_sha256": CORE_FREEZE_SHA, "source_commit": "2f979b5"}
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
