"""Freeze one compact report task; no calls or approvals are created."""
import importlib
import json

run = importlib.import_module("reports.a11-report-compact.run")
offline = importlib.import_module("reports.a11-report-compact.offline")


def create():
    names = ["report.py", "session.py", "run.py", "offline.py", "freeze.py", "catalogue.json", "prompt.txt",
        "PLAN.json", "price-check.json", "DESIGN.txt"]
    paths = [run.ROOT / name for name in names] + [run.REPO / "tests/test_a11_compact_report.py"]
    data = {"base_commit": "cfae6c8", "contract": run.report.CONTRACT, "parent_freeze": run.parent.verify_freeze(),
        "hash_mode": "sha256 CRLF normalized to LF; raw/grade history hashes are byte exact",
        "files": {p.relative_to(run.REPO).as_posix(): run.parent.parent.fingerprint(p.read_bytes()) for p in paths},
        "historical_raw_hashes": offline.historical_hashes(), "new_authorization_required": True}
    run.save(run.ROOT / "freeze.json", data)
    return run.verify_freeze()


if __name__ == "__main__":
    print(json.dumps({"freeze": create(), "new_real_calls": 0}))
