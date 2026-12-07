"""Read-only verifier by default. --create writes one new manifest exclusively."""
import argparse
import hashlib
import json
from pathlib import Path

ROOT=Path(__file__).resolve().parents[2]
HERE=Path(__file__).resolve().parent
HASH_MODE="sha256-text-crlf-to-lf-v1"


def fingerprint(data):
    # core.autocrlf=true in this repository. Permit only Git's CRLF/LF
    # conversion, never trim whitespace, rewrite JSON or normalize raw results.
    return hashlib.sha256(data.replace(b"\r\n",b"\n")).hexdigest()


def paths():
    files=[*sorted((ROOT/"app").rglob("*.py")),*sorted((ROOT/"app/rag/runbooks").glob("*.md")),
        ROOT/"pyproject.toml",ROOT/"requirements-dev.lock",ROOT/"tests/test_a11_v3.py",
        ROOT/"reports/a11-concentrated-fix/harness.py",ROOT/"reports/a11-multicase/evaluation.py",
        HERE/"offline.py",HERE/"freeze.py",HERE/"EVALUATION.txt",HERE/"calibration.json"]
    files += sorted((HERE/"fixtures").glob("*.json"))
    return sorted(set(files))


def create():
    data={"parent_commit":"8a7cb2d","version":"a11-v3-clause-support-v1","model":"deepseek-flash",
        "hash_mode":HASH_MODE,
        "approved_live_calls":0,"new_case_tasks":16,"proposed_calls":56,"proposed_cny_cap":"8",
        "files":{p.relative_to(ROOT).as_posix():fingerprint(p.read_bytes()) for p in paths()},
        "original_worktree_sha256":{p.relative_to(ROOT).as_posix():hashlib.sha256(p.read_bytes()).hexdigest() for p in paths()}}
    with (HERE/"freeze.json").open("x",encoding="utf-8") as f:json.dump(data,f,ensure_ascii=False,indent=2)
    return verify()


def verify():
    p=HERE/"freeze.json";frozen=json.loads(p.read_text(encoding="utf-8"))
    if frozen.get("hash_mode")!=HASH_MODE:raise ValueError("Unknown freeze hash mode")
    for name,expected in frozen["files"].items():
        if fingerprint((ROOT/name).read_bytes())!=expected:raise ValueError("Freeze changed: "+name)
    if set(frozen["files"])!={p.relative_to(ROOT).as_posix() for p in paths()}:raise ValueError("Freeze membership changed")
    return {"manifest_sha256":fingerprint(p.read_bytes()),"files":len(frozen["files"]),"live_calls_authorized":0}


if __name__=="__main__":
    parser=argparse.ArgumentParser();parser.add_argument("--create",action="store_true");args=parser.parse_args()
    print(json.dumps(create() if args.create else verify(),indent=2))
