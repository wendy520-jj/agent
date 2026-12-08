"""Freeze preparation only. Never opens a provider or creates an approval."""
import importlib
import json

run = importlib.import_module("reports.a11-v4-two-stage.run")


def create():
    names = ["run.py", "freeze.py", "preflight.py", "query_contract.py", "session.py", "stage-a-state.json", "stage-a-catalogue.json",
        "stage-a-prompt.txt", "stage-b-fixture.json", "stage-b-alert.json", "provenance.json",
        "PLAN.json", "ACCEPTANCE.json", "price-check.json", "RUNBOOK.txt"]
    files = [run.ROOT / name for name in names]
    files += [run.REPO / "tests/test_a11_v4_two_stage.py"]
    data = {"plan_id": run.PLAN_ID, "base_commit": "e86aa72",
        "hash_mode": "SHA256 canonical UTF8 bytes CRLF to LF; provenance originals use raw bytes",
        "v4_parent_freeze_sha256": run.prior.verify()["freeze_sha256"],
        "files": {p.relative_to(run.REPO).as_posix(): run.fingerprint(p.read_bytes()) for p in sorted(files)},
        "new_paid_calls": 0, "approval_created": False}
    # Only used during THIS preparation, before user is asked to authorize hash.
    run.save(run.ROOT / "freeze.json", data)
    return run.verify_freeze()


if __name__ == "__main__":
    print(json.dumps({"freeze_sha256": create(), "paid_calls": 0}))
