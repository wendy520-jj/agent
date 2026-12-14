"""Single-use paired check. Run in a separate process, offline by default."""
import argparse
import asyncio
import hashlib
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory

from evaluations.independent_v1 import run as suite

ROOT = Path(__file__).resolve().parent
ORDER = (("R1", "dynamic"), ("R1", "fixed"), ("R2", "fixed"), ("R2", "dynamic"))


def digest():
    h = hashlib.sha256(suite.fingerprint().encode())
    for name in ("run.py", "R1.json", "R2.json", "PLAN.md"):
        h.update((ROOT / name).read_bytes().replace(b"\r\n", b"\n"))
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
    old = suite.rec.MAX_CALLS, suite.rec.MAX_CNY
    suite.rec.MAX_CALLS, suite.rec.MAX_CNY = 16, Decimal("1")
    rows = []
    try:
        for case, arm in ORDER:
            if ledger["stop_reason"] or digest() != ledger["batch"]:
                break
            folder = out / f"{case}-{arm}"
            folder.mkdir()
            try:
                row = await suite.task(folder, suite.load(ROOT / f"{case}.json"), arm, config, ledger, live)
            finally:
                suite.save(out / "global-budget.json", ledger)
            rows.append(dict(case=case, arm=arm, **row))
            suite.save(out / "outcomes.json", rows)
            print(rows[-1], flush=True)
            calls = suite.load(folder / "paid-calls.json") if (folder / "paid-calls.json").exists() else []
            if not calls or any(c.get("error_type") or c["response_status"] != 200 for c in calls):
                break
    finally:
        suite.rec.MAX_CALLS, suite.rec.MAX_CNY = old
    if not live:
        assert len(rows) == 4 and all(not r["failure"] for r in rows)
        assert ledger["calls"] == 12 and Decimal(ledger["reserved_cny"]) <= 1
    print(ledger)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true")
    if parser.parse_args().live:
        asyncio.run(check(ROOT / "live", True))
    else:
        with TemporaryDirectory() as tmp:
            asyncio.run(check(Path(tmp) / "offline"))
