"""Single-use paired check. Run in a separate process, offline by default."""
import argparse
import asyncio
import hashlib
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory

from functools import partial
from importlib.util import module_from_spec, spec_from_file_location

ROOT = Path(__file__).resolve().parent
CASES = ROOT.parent / "readiness_v1"
ORDER = ("R1", "R2")
# Private runner instance: leave the frozen comparison module and its limits alone.
spec = spec_from_file_location("_hybrid_suite", ROOT.parent / "independent_v1/run.py")
suite = module_from_spec(spec)
spec.loader.exec_module(suite)
suite.EvidenceGraph = partial(suite.EvidenceGraph, hybrid=True)
suite.POLICY = suite.POLICY[1:2]  # Only offline Mock plans the third tool.
suite.rec.MAX_CALLS, suite.rec.MAX_CNY = 8, Decimal("1")


def digest():
    h = hashlib.sha256(suite.fingerprint().encode())
    for name in ("run.py", "R1.json", "R2.json", "PLAN.md"):
        h.update(((CASES if name.endswith(".json") else ROOT) / name).read_bytes().replace(b"\r\n", b"\n"))
    return h.hexdigest()


async def check(out, live=False):
    if live and (out != ROOT / "live" or digest() != (ROOT / "freeze.txt").read_text().strip()):
        raise ValueError("Freeze mismatch")
    config = suite.legacy.load_config() if live else suite.ModelConfig(
        endpoint=suite.rec.ENDPOINT, model="deepseek-flash", thinking_mode="disabled",
        retries=0, concurrency=1, attempt_timeout=40, total_timeout=45,
        json_output=True, max_output_tokens_limit=2048)
    out.mkdir(exist_ok=False)
    ledger = dict(freeze=suite.fingerprint(), batch=digest(), calls=0,
                  reserved_cny="0", stop_reason=None, live=live)
    rows = []
    for case in ORDER:
        if ledger["stop_reason"] or digest() != ledger["batch"]:
            break
        folder = out / f"{case}-hybrid"
        folder.mkdir()
        try:
            row = await suite.task(folder, suite.load(CASES / f"{case}.json"),
                                   "dynamic", config, ledger, live)
        finally:
            suite.save(out / "global-budget.json", ledger)
        rows.append(dict(case=case, arm="hybrid", **row))
        suite.save(out / "outcomes.json", rows)
        print(rows[-1], flush=True)
        calls = suite.load(folder / "paid-calls.json") if (folder / "paid-calls.json").exists() else []
        if not calls or any(c.get("error_type") or c["response_status"] != 200 for c in calls):
            break
    if not live:
        assert [r["seen"] for r in rows] == [["available"], ["tool_failed"]]
        assert all(not r["failure"] and r["path"] == [
            suite.DEP, "search_runbooks", "query_metric_baseline"] for r in rows)
        assert ledger["calls"] == 6 and Decimal(ledger["reserved_cny"]) <= 1
    print(ledger)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true")
    if parser.parse_args().live:
        asyncio.run(check(ROOT / "live", True))
    else:
        with TemporaryDirectory() as tmp:
            asyncio.run(check(Path(tmp) / "offline"))
