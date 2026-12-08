"""New opt-in layer; keep the original v3 source and paid results unchanged."""
import argparse
import hashlib
import importlib
import json
from pathlib import Path

HERE=Path(__file__).resolve().parent
REPO=HERE.parents[1]
parent=importlib.import_module("reports.a11-v3-launch.run")


def create():
    sources=[HERE/n for n in ["report.py","notes.py","session.py","offline.py","freeze.py","DESIGN.txt","BUDGET.json"]]
    sources += [REPO/"tests/test_a11_v4_minimal.py",REPO/"reports/a11-v3-launch/post-batch/manual_reviews.py",
        REPO/"reports/a11-v3-launch/post-batch/metrics.json",REPO/"reports/a11-v3-launch/post-batch/review-001.json"]
    raw=json.loads((REPO/"reports/a11-v3-launch/post-batch/raw-integrity.json").read_text(encoding="utf-8"))["raw_files"]
    data={"parent_commit":"fa36957","contract":"a11-v4-atomic-claim-v1","parent_freeze_sha256":parent.verify_freeze(),
        "hash_mode":parent.core.HASH_MODE,"files":{p.relative_to(REPO).as_posix():parent.core.fingerprint(p.read_bytes()) for p in sources},
        "old_paid_raw_byte_hashes":raw,"new_paid_calls_authorized":0}
    with (HERE/"freeze.json").open("x",encoding="utf-8") as f:json.dump(data,f,ensure_ascii=False,indent=2)
    return verify()


def verify():
    p=HERE/"freeze.json";data=json.loads(p.read_text(encoding="utf-8"))
    if parent.verify_freeze()!=data["parent_freeze_sha256"]:raise ValueError("Original v3 changed")
    for name,sha in data["files"].items():
        if parent.core.fingerprint((REPO/name).read_bytes())!=sha:raise ValueError("V4 changed: "+name)
    for name,sha in data["old_paid_raw_byte_hashes"].items():
        if hashlib.sha256((REPO/name).read_bytes()).hexdigest()!=sha:raise ValueError("Old raw result changed: "+name)
    return {"freeze_sha256":parent.core.fingerprint(p.read_bytes()),"sources":len(data["files"]),
        "old_raw_files_verified":len(data["old_paid_raw_byte_hashes"]),"paid_calls_authorized":0}


if __name__=="__main__":
    parser=argparse.ArgumentParser();parser.add_argument("--create",action="store_true");args=parser.parse_args()
    print(json.dumps(create() if args.create else verify(),indent=2))
