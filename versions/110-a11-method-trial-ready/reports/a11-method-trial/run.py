"""Opt-in single report. No generation unless separately authorized."""
import argparse
import asyncio
import importlib.util
import json
from pathlib import Path

old = importlib.import_module("reports.a11-report-compact.run")
replay = importlib.import_module("reports.a11-method-evidence.replay")
ROOT = Path(__file__).resolve().parent
PLAN_ID = "method-evidence-one-report-001"


class MethodIndex(old.AliasRunbookRetriever):
    @classmethod
    def from_directory(cls):
        return replay.index()


def launcher():
    # The archived runner binds its paths and retriever as module globals.
    # Give this experiment private bindings, never mutate the loaded original.
    spec = importlib.util.spec_from_file_location("_method_trial_runtime", old.__file__)
    runtime = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(runtime)
    runtime.ROOT = ROOT
    runtime.PLAN_ID = PLAN_ID
    runtime.AliasRunbookRetriever = MethodIndex
    return runtime


def preflight(runtime):
    sha = runtime.verify_freeze()
    if old.verify_freeze() != runtime.load(ROOT / "freeze.json")["compact_freeze"]:
        raise PermissionError("Archived compact runtime changed")
    cat = runtime.load(ROOT / "catalogue.json")
    if cat != replay.load(replay.ROOT / "results.json")["catalogue"]:
        raise PermissionError("Catalogue differs from offline retrieval")
    runtime.report.source_check(cat, replay.index())
    prompt = runtime.report.prompt(cat)
    if prompt != (ROOT / "prompt.txt").read_text(encoding="utf-8"):
        raise PermissionError("Unexpected first prompt")
    upper = len(json.dumps([{"role": "user", "content": prompt}], ensure_ascii=False).encode()) + 16384
    if upper > 65536 or len(prompt) > 16000:
        raise ValueError("Oversized request")
    return {"plan_id": PLAN_ID, "freeze_sha256": sha, "first_input_upper": upper,
            "max_calls": 2, "max_cny": "0.30", "network_retries": 0,
            "already_started": (ROOT / "one-shot.claim").exists()}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--approval", type=Path)
    parser.add_argument("--feedback", type=Path)
    args = parser.parse_args()
    runner = launcher()
    status = preflight(runner)
    if args.execute:
        if not args.approval:
            parser.error("Fresh authorization required")
        status = asyncio.run(runner.execute(args.approval, feedback_path=args.feedback))
    print(json.dumps(status, indent=2))
