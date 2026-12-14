"""Build a new manifest, preserving prior inputs and reviews."""
import importlib
from shutil import copyfile

trial = importlib.import_module("reports.a11-rule-scope.run")
prior = trial.prior
old = prior.old
root = trial.ROOT


def freeze():
    if any((root / n).exists() for n in ("live", "one-shot.claim", "active.lock", "approval.json")):
        raise PermissionError("Task already initiated")
    parent = prior.preflight(prior.launcher())["freeze_sha256"]
    data = old.load(prior.ROOT / "freeze.json")
    data["previous"] = parent
    copyfile(prior.ROOT / "catalogue.json", root / "catalogue.json")
    (root / "prompt.txt").write_text(trial.prompt(old.load(root / "catalogue.json")), encoding="utf-8")
    paths = [root / n for n in ("run.py", "freeze.py", "catalogue.json", "prompt.txt", "PLAN.txt")]
    paths.append(old.REPO / "tests/test_a11_rule_scope.py")
    for path in paths:
        data["files"][path.relative_to(old.REPO).as_posix()] = old.parent.parent.fingerprint(path.read_bytes())
    for path in (prior.ROOT / "live").rglob("*"):
        if path.is_file():
            data["historical_raw_hashes"][path.relative_to(old.REPO).as_posix()] = old.parent.parent.sha(path)
    old.save(root / "freeze.json", data)
    print(trial.preflight(trial.launcher()))


if __name__ == "__main__":
    freeze()
