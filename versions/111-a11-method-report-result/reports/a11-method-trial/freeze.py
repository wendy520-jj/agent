"""Generate standalone inputs from the exact archived offline replay."""
import importlib
from pathlib import Path

trial = importlib.import_module("reports.a11-method-trial.run")
old = trial.old
root = trial.ROOT
src = trial.replay.ROOT


def create():
    if any((root / name).exists() for name in ("live", "approval.json", "one-shot.claim", "active.lock")):
        raise PermissionError("Cannot regenerate an authorized or started trial")
    cat = trial.replay.load(src / "results.json")["catalogue"]
    old.report.source_check(cat, trial.replay.index())
    old.save(root / "catalogue.json", cat)
    (root / "prompt.txt").write_text(old.report.prompt(cat), encoding="utf-8")
    paths = [root / n for n in ("run.py", "freeze.py", "PLAN.json", "catalogue.json", "prompt.txt")]
    paths += [src / "replay.py", src / "results.json", *sorted((src / "runbooks").glob("*.md")),
              old.REPO / "tests/test_a11_method_trial.py"]
    prior = old.load(old.ROOT / "freeze.json")
    history = dict(prior["historical_raw_hashes"])
    for path in (old.ROOT / "live").rglob("*"):
        if path.is_file():
            history[path.relative_to(old.REPO).as_posix()] = old.parent.parent.sha(path)
    old.save(root / "freeze.json", {"parent_freeze": old.parent.verify_freeze(),
        "compact_freeze": old.verify_freeze(), "historical_raw_hashes": history,
        "files": {**prior["files"], **{p.relative_to(old.REPO).as_posix():
            old.parent.parent.fingerprint(p.read_bytes()) for p in paths}}})
    return trial.preflight(trial.launcher())


if __name__ == "__main__":
    print(create())
