"""One small case, <=2 report calls incl revision; no authorization bundled."""
import argparse
import asyncio
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from decimal import Decimal
import hashlib
import importlib
import json
from pathlib import Path
from time import perf_counter
from uuid import uuid4

import httpx

from app.inference.manager import InferenceManager, CompatibleProvider
from app.investigation.correcting_session import SharedBudget
from app.rag.retrieval_v3 import AliasRunbookRetriever

ROOT = Path(__file__).resolve().parent
REPO = ROOT.parents[1]
PLAN_ID = "compact-report-one-case-with-one-revision-001"
session = importlib.import_module("reports.a11-report-compact.session")
report = session.report
parent = importlib.import_module("reports.a11-report-basis-experiment.run")
rec = parent.rec


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def save(path, value):
    parent.save(path, value)


def verify_freeze():
    frozen = load(ROOT / "freeze.json")
    if parent.verify_freeze() != frozen["parent_freeze"]:
        raise PermissionError("Parent runtime changed")
    for name, expected in frozen["files"].items():
        if parent.parent.fingerprint((REPO / name).read_bytes()) != expected:
            raise PermissionError("Compact experiment changed: " + name)
    for name, expected in frozen["historical_raw_hashes"].items():
        if hashlib.sha256((REPO / name).read_bytes()).hexdigest() != expected:
            raise PermissionError("Historical result/score changed")
    return parent.parent.fingerprint((ROOT / "freeze.json").read_bytes())


def verify_approval(path):
    frozen = verify_freeze()
    a = session.load_object(path.read_text(encoding="utf-8"))
    if not (a.get("approved") is True and a.get("plan_id") == PLAN_ID
            and a.get("freeze_sha256") == frozen and a.get("max_calls") == 2
            and a.get("max_cny") == "0.30" and a.get("network_retries") == 0):
        raise PermissionError("New <=2calls/0.30CNY task authorization required")
    return frozen


class RecordingTransport(rec.RecordingTransportV2):
    async def handle_async_request(self, request):
        body = json.loads(await request.aread())
        upper = len(json.dumps(body.get("messages", []), ensure_ascii=False).encode()) + 16384
        reserve = (Decimal(upper) * 2 + Decimal(body.get("max_tokens", 0)) * 8) / 1000000
        if (verify_freeze() != self.frozen or self.global_ledger["calls"] >= 2
                or Decimal(self.global_ledger["reserved_cny"]) + reserve > Decimal(".30")
                or body.get("max_tokens") != 2048
                or body.get("messages") != [{"role": "user", "content": self.budget.records[-1]["prompt"]}]
                or self.global_ledger["calls"] == 0 and body["messages"][0]["content"] != (ROOT / "prompt.txt").read_text(encoding="utf-8")):
            raise httpx.TransportError("Compact report task boundary rejected")
        return await super().handle_async_request(request)


def resume_snapshot(output):
    # Local drift detection, not authentication against a privileged editor.
    names = ("task.json", "session.json", "global-budget.json", "budget.json",
             "requests/paid-calls.json", "answer-1.txt", "config.json")
    return {name: parent.parent.sha(output / name) for name in names}


async def _execute(approval_path, *, feedback_path=None, output=None, config_loader=parent.parent.load_config, inner_factory=None):
    frozen = verify_approval(approval_path)
    output = output if output is not None else ROOT / "live"
    kind = "offline_mock_not_model_score" if inner_factory else "authorized_real"
    continuing = feedback_path is not None
    feedback = session.load_object(feedback_path.read_text(encoding="utf-8")) if continuing else None
    seal = ROOT / "initial.claim"
    if continuing:
        if not seal.is_file() or load(seal) != resume_snapshot(output):
            raise PermissionError("Initial report or budget changed; cannot resume")
        meta, state, ledger = load(output / "task.json"), load(output / "session.json"), load(output / "global-budget.json")
        if (meta["freeze_sha256"] != frozen or meta["approval_sha256"] != parent.parent.sha(approval_path)
                or meta["execution_kind"] != kind or ledger.get("stop_reason") or state["revision_used"]
                or state["status"] != "awaiting_independent_review"):
            raise PermissionError("This task cannot resume or revise again")
        now = perf_counter()
        wall_remaining = (datetime.fromisoformat(meta["deadline_utc"]) - datetime.now(UTC)).total_seconds()
        if now < meta["started_perf"] or wall_remaining <= 0 or now >= meta["deadline_perf"]:
            raise PermissionError("Original report task deadline exhausted; no fresh90seconds")
        session.reviewed_conflicts(state["attempts"][0]["raw_output"], load(ROOT / "catalogue.json"), feedback)
        stored = load(output / "budget.json")
        paid = load(output / "requests/paid-calls.json")
        if (ledger["calls"] != 1 or len(paid) != 1 or len(stored["records"]) != 1
                or paid[0]["request"]["messages"] != [{"role": "user", "content": (ROOT / "prompt.txt").read_text(encoding="utf-8")}]
                or json.loads(paid[0]["raw_response"])["choices"][0]["message"]["content"] != state["attempts"][0]["raw_output"]):
            raise PermissionError("Original answer must match the retained real request/response")
        budget = SharedBudget(call_cap=2, cny_cap=Decimal(".30"), records=stored["records"], reserved_cny=Decimal(stored["reserved_cny"]))
        deadline = min(meta["deadline_perf"], now + wall_remaining)
    else:
        with (ROOT / "one-shot.claim").open("x", encoding="utf-8") as handle:
            json.dump({"freeze": frozen, "approval_sha256": parent.parent.sha(approval_path), "kind": kind}, handle)
        output.mkdir(exist_ok=False)
        start = perf_counter()
        meta = {"freeze_sha256": frozen, "approval_sha256": parent.parent.sha(approval_path), "execution_kind": kind,
            "started_perf": start, "deadline_perf": start + 90, "deadline_utc": (datetime.now(UTC) + timedelta(seconds=90)).isoformat()}
        save(output / "task.json", meta)
        budget = SharedBudget(call_cap=2, cny_cap=Decimal(".30"))
        ledger = {"calls": 0, "reserved_cny": "0", "max_calls": 2, "max_cny": "0.30", "stop_reason": None}
        save(output / "global-budget.json", ledger)
        state, deadline = None, meta["deadline_perf"]
    config = config_loader()
    folder = output / "requests"
    folder.mkdir(exist_ok=True)
    transport = RecordingTransport(folder, budget, ledger,
        inner=inner_factory() if inner_factory else httpx.AsyncHTTPTransport(retries=0, trust_env=False))
    transport.frozen = frozen
    if continuing:
        transport.calls = load(folder / "paid-calls.json")
        transport.reserved = Decimal(ledger["reserved_cny"])
    public_config = config.model_dump(mode="json", exclude={"api_key"})
    if continuing:
        if load(output / "config.json") != public_config:
            raise PermissionError("Cannot change provider settings during revision")
    else:
        save(output / "config.json", public_config)
    def checkpoint(value):
        save(output / "session.json", value)
        save(output / "budget.json", asdict(budget))
        for i, attempt in enumerate(value["attempts"], 1):
            path = output / f"answer-{i}.txt"
            if attempt.get("raw_output") is not None and not path.exists():
                path.write_text(attempt["raw_output"], encoding="utf-8")
    def claim_revision():
        with (ROOT / "revision.claim").open("x", encoding="utf-8") as handle:
            json.dump({"freeze": frozen, "initial_binding": state["attempts"][0]["assessment"]["checks"]["binding_sha256"]
                if state else "automatic-program-issues"}, handle)
    try:
        async with httpx.AsyncClient(transport=transport, trust_env=False) as client:
            bounded = session.ReportManager(InferenceManager(CompatibleProvider(config, client)), budget, deadline=deadline)
            args = (bounded, load(ROOT / "catalogue.json"), AliasRunbookRetriever.from_directory())
            if continuing:
                state = await session.revise(*args, state, feedback=feedback, checkpoint=checkpoint, before_revision=claim_revision)
            else:
                state = await session.run(*args, checkpoint=checkpoint, before_revision=claim_revision)
            checkpoint(state)
    except asyncio.CancelledError:
        ledger["stop_reason"] = "cancelled"
        raise
    except Exception as error:
        ledger["stop_reason"] = type(error).__name__
        raise
    finally:
        save(output / "budget.json", asdict(budget))
        if state and state["status"] != "awaiting_independent_review":
            ledger["stop_reason"] = state["status"]
        save(output / "global-budget.json", ledger)
    last = state["attempts"][-1]
    view = report.user_view(last["raw_output"], load(ROOT / "catalogue.json"), AliasRunbookRetriever.from_directory()) if last["assessment"] else None
    save(output / "user-view.json", view)
    if not continuing and state["status"] == "awaiting_independent_review":
        with seal.open("x", encoding="utf-8") as handle:
            json.dump(resume_snapshot(output), handle)
    return {"status": state["status"], "calls": ledger["calls"], "revision_used": state["revision_used"],
        "model_quality_score": None, "no_dynamic_stage": True}


async def execute(approval_path, **kwargs):
    verify_approval(approval_path)
    # Serialize CLI writers too: a losing revision claimant must not overwrite
    # the winner's debit ledger in its exception/finally path.
    lock, token = ROOT / "active.lock", uuid4().hex
    with lock.open("x", encoding="utf-8") as handle:
        handle.write(token)
    try:
        return await _execute(approval_path, **kwargs)
    finally:
        if lock.exists() and lock.read_text(encoding="utf-8") == token:
            lock.unlink()  # only this invocation's non-recursive runtime lock


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--approval", type=Path)
    parser.add_argument("--feedback", type=Path)
    args = parser.parse_args()
    if args.execute:
        if not args.approval:
            parser.error("New explicit authorization required")
        print(json.dumps(asyncio.run(execute(args.approval, feedback_path=args.feedback)), indent=2))
    else:
        print(json.dumps({"status": "prepared_waiting_authorization", "freeze": verify_freeze(),
            "max_calls": 2, "max_cny": "0.30", "new_real_calls": 0}, indent=2))
