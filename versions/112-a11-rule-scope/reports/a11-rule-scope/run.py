"""One isolated prompt change. Original schema, evidence, reviewer and limits."""
import argparse
import asyncio
import importlib.util
import json
from pathlib import Path

prior = importlib.import_module("reports.a11-method-trial.run")
ROOT = Path(__file__).resolve().parent
PLAN_ID = "rule-scope-one-report-001"
ORIGINAL = "真实借用通用规则时用basis_ids指向独立rule；纯观测假设可[]，仍须合理，不得靠删引用隐藏必要依据。"
SCOPED = (
    "basis_ids引用整条rule。不同触发前提的规则分开写，只关联该候选实际使用的规则；"
    "前提未验证时在conditions明确列出，不能视为已满足。纯观测假设可[]，仍须合理，不得靠删引用隐藏必要依据。"
)


def prompt(catalogue):
    text = prior.old.report.prompt(catalogue)
    instructions, separator, payload = text.partition(" Schema: ")
    if not separator or instructions.count(ORIGINAL) != 1:
        raise ValueError("Unexpected archived prompt")
    return instructions.replace(ORIGINAL, SCOPED) + separator + payload


def launcher():
    runtime = prior.launcher()
    runtime.ROOT, runtime.PLAN_ID = ROOT, PLAN_ID
    # The frozen session calls report.prompt for both passes. Keep its imports
    # private while delegating every other attribute to the original scorer.
    spec = importlib.util.spec_from_file_location("_scope_session", runtime.session.__file__)
    session = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(session)
    from types import SimpleNamespace
    session.report = SimpleNamespace(**{**vars(runtime.report), "prompt": prompt})
    runtime.session = session
    return runtime


def preflight(runtime):
    sha = runtime.verify_freeze()
    expected = runtime.load(ROOT / "freeze.json")["previous"]
    if prior.preflight(prior.launcher())["freeze_sha256"] != expected:
        raise PermissionError("Original trial changed")
    cat = runtime.load(ROOT / "catalogue.json")
    if cat != runtime.load(prior.ROOT / "catalogue.json"):
        raise PermissionError("Evidence changed")
    text = prompt(cat)
    upper = len(json.dumps([{"role": "user", "content": text}], ensure_ascii=False).encode()) + 16384
    if text != (ROOT / "prompt.txt").read_text(encoding="utf-8") or upper > 65536 or len(text) > 16000:
        raise PermissionError("Unexpected request")
    return dict(plan_id=PLAN_ID, freeze_sha256=sha, max_calls=2, max_cny="0.30",
                network_retries=0, first_upper=upper, started=(ROOT / "one-shot.claim").exists())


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
            parser.error("Separate authorization required")
        status = asyncio.run(runner.execute(args.approval, feedback_path=args.feedback))
    print(json.dumps(status))
