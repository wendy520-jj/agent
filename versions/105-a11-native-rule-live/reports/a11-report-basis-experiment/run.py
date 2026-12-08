"""Explicit one-report experiment; default CLI is read-only readiness check."""
import argparse
import asyncio
from dataclasses import asdict
from datetime import UTC, datetime
from decimal import Decimal
import hashlib
import importlib
import json
from pathlib import Path

import httpx

from app.inference.manager import InferenceManager, CompatibleProvider
from app.investigation.correcting_session import SharedBudget
from app.rag.retrieval_v3 import AliasRunbookRetriever

ROOT = Path(__file__).resolve().parent
REPO = ROOT.parents[1]
PLAN_ID = "native-rule-basis-one-report-001"
report = importlib.import_module("reports.a11-report-basis-experiment.report")
parent = importlib.import_module("reports.a11-v4-two-stage.run")
rec = importlib.import_module("reports.a11-concentrated-fix.recording")


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def save(path, value):
    parent.save(path, value)


def verify_freeze():
    frozen = load(ROOT / "freeze.json")
    if parent.verify_freeze() != frozen["parent_runtime_freeze"]:
        raise PermissionError("Parent runtime freeze changed")
    for name, expected in frozen["files"].items():
        if parent.fingerprint((REPO / name).read_bytes()) != expected:
            raise PermissionError("Experiment freeze changed: " + name)
    for name, expected in frozen["historical_raw_hashes"].items():
        if hashlib.sha256((REPO / name).read_bytes()).hexdigest() != expected:
            raise PermissionError("Historical raw/grade file changed")
    return parent.fingerprint((ROOT / "freeze.json").read_bytes())


def verify_approval(path):
    frozen = verify_freeze()
    approval = load(path)
    if not (approval.get("approved") is True and approval.get("plan_id") == PLAN_ID
            and approval.get("freeze_sha256") == frozen and approval.get("max_calls") == 1
            and approval.get("max_cny") == "0.15" and approval.get("network_retries") == 0):
        raise PermissionError("New1-call/0.15CNY authorization required")
    return frozen


class RecordingTransport(rec.RecordingTransportV2):
    async def handle_async_request(self, request):
        body = json.loads(await request.aread())
        upper = len(json.dumps(body.get("messages", []), ensure_ascii=False).encode()) + 16384
        reserve = (Decimal(upper) * 2 + Decimal(body.get("max_tokens", 0)) * 8) / 1000000
        if (verify_freeze() != self.frozen or self.calls or self.global_ledger["calls"] >= 1
                or self.global_ledger.get("stop_reason")
                or Decimal(self.global_ledger["reserved_cny"]) + reserve > Decimal(".15")
                or body.get("messages") != [{"role": "user", "content": (ROOT / "prompt.txt").read_text(encoding="utf-8")}]
                or body.get("max_tokens") != 2048):
            raise httpx.TransportError("Frozen one-report boundary rejected")
        # Parent preserves raw BEFORE HTTP status/completion checks, excludes
        # headers, and debits count/reservation before sending to its inner.
        return await super().handle_async_request(request)


async def execute(approval_path, *, output=None, config_loader=parent.load_config, inner_factory=None):
    frozen = verify_approval(approval_path)  # No credentials or HTTP before approval.
    config = config_loader()
    kind = "offline_mock_not_model_score" if inner_factory else "authorized_real"
    output = output if output is not None else ROOT / "live"
    with (ROOT / "one-shot.claim").open("x", encoding="utf-8") as handle:
        json.dump({"plan_id": PLAN_ID, "freeze_sha256": frozen, "kind": kind,
            "approval_sha256": parent.sha(approval_path), "at_utc": datetime.now(UTC).isoformat()}, handle)
    output.mkdir(exist_ok=False)
    folder = output / "report"
    folder.mkdir()
    ledger = {"calls": 0, "reserved_cny": "0", "max_calls": 1, "max_cny": "0.15",
        "stop_reason": None, "execution_kind": kind, "freeze_sha256": frozen}
    save(output / "global-budget.json", ledger)
    save(output / "config.json", config.model_dump(mode="json", exclude={"api_key"}))
    budget = SharedBudget(call_cap=1, cny_cap=Decimal(".15"))
    transport = RecordingTransport(folder, budget, ledger,
        inner=inner_factory() if inner_factory else httpx.AsyncHTTPTransport(retries=0, trust_env=False))
    transport.frozen = frozen
    result, failure = None, None
    try:
        async with httpx.AsyncClient(transport=transport, trust_env=False) as client:
            manager = InferenceManager(CompatibleProvider(config, client))
            bounded = parent.notes.NotesBudgetedManager(manager, budget)
            bounded.reporting = True
            async with asyncio.timeout(45):
                result = await report.generate(bounded, load(ROOT / "state.json"),
                    AliasRunbookRetriever.from_directory(), "neutral-native-rule-report")
    except asyncio.CancelledError:
        failure = "cancelled"
        raise
    except Exception as error:
        failure = type(error).__name__
    finally:
        if result is not None:
            save(folder / "report.json", result)
            if result.get("raw_output") is not None:
                (folder / "raw.txt").write_text(result["raw_output"], encoding="utf-8")
        failure = failure or (result or {}).get("error_code") or ("report_missing" if result is None else None)
        ledger["stop_reason"] = failure or "one_report_completed_no_additional_calls"
        save(output / "global-budget.json", ledger)
        save(folder / "budget.json", asdict(budget))
        outcome = {"report_generated": bool(result and result.get("raw_output")), "failure": failure,
            "calls": ledger["calls"], "semantic_status": "pending_independent_review",
            "model_quality_score": None, "execution_kind": kind, "no_dynamic_stage": True}
        save(output / "outcome.json", outcome)
    return outcome


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--approval", type=Path)
    args = parser.parse_args()
    if args.execute:
        if not args.approval:
            parser.error("New explicit approval required")
        print(json.dumps(asyncio.run(execute(args.approval)), indent=2))
    else:
        print(json.dumps({"status": "frozen_waiting_new_approval", "freeze_sha256": verify_freeze(),
            "max_calls": 1, "max_cny": "0.15", "new_model_calls": 0}, indent=2))
