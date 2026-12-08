"""Preparation only. Never creates authorization or invokes a model."""
import importlib
import json

run = importlib.import_module("reports.a11-report-basis-experiment.run")
history = importlib.import_module("reports.a11-report-basis-design.validate")


def create():
    names = ["report.py", "run.py", "offline.py", "freeze.py", "PLAN.json", "price-check.json",
        "provenance.json", "state.json", "catalogue.json", "prompt.txt", "RUNBOOK.txt",
        "compact-layout-authored.json", "compact-linked-authored.json"]
    files = [run.ROOT / name for name in names]
    files += [run.REPO / "reports/a11-report-basis-design/prototype.py",
        run.REPO / "tests/test_a11_native_rule_report.py"]
    data = {"base_commit": "ac0e939", "contract": run.report.CONTRACT,
        "parent_runtime_freeze": run.parent.verify_freeze(),
        "hash_mode": "sha256 canonical CRLF to LF; historical records raw bytes",
        "files": {p.relative_to(run.REPO).as_posix(): run.parent.fingerprint(p.read_bytes()) for p in files},
        "historical_raw_hashes": history.historical_hashes(), "new_paid_authorization_required": True}
    run.save(run.ROOT / "freeze.json", data)
    return run.verify_freeze()


if __name__ == "__main__":
    print(json.dumps({"freeze_sha256": create(), "new_real_calls": 0}))
