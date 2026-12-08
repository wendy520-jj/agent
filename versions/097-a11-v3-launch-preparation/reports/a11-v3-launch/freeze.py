"""Freeze the launcher around the unchanged2f979b5 core, not a replacement core."""
import argparse
import importlib
import json
from pathlib import Path

ROOT=Path(__file__).resolve().parent
REPO=ROOT.parents[1]
core=importlib.import_module("reports.a11-v3-fix.freeze")
CORE_SHA="99fc7c1af73bea00dc6ef9b59452f5e1b737e85e859a7c8d6748402b3bfd9910"


def create():
    if core.verify()["manifest_sha256"]!=CORE_SHA:raise ValueError("Unapproved core change")
    sources=[ROOT/n for n in ["run.py","review.py","mock.py","freeze.py","PLAN.json","RUBRIC.json","CASES-reference-only.json","price-check.json","RUNBOOK.txt"]]
    sources += [REPO/"reports/a11-v3-fix/freeze.json",REPO/"reports/a11-concentrated-fix/recording.py",
        REPO/"reports/final-five-call-acceptance/run.py",REPO/"reports/a11-v2-launch/review.py",REPO/"tests/test_a11_v3_launch.py"]
    data={"core_commit":"2f979b5","core_freeze_sha256":CORE_SHA,"hash_mode":core.HASH_MODE,
        "files":{p.relative_to(REPO).as_posix():core.fingerprint(p.read_bytes()) for p in sources}}
    with (ROOT/"freeze.json").open("x",encoding="utf-8") as f:json.dump(data,f,ensure_ascii=False,indent=2)
    m=importlib.import_module("reports.a11-v3-launch.run")
    sha=m.verify_freeze()
    request={"approved":False,"batch_id":m.BATCH_ID,"freeze_sha256":sha,"core_freeze_sha256":CORE_SHA,"core_commit":"2f979b5",
        "max_calls":56,"max_cny":"8","tasks":16,"network_retries":0,"max_explicit_corrections_per_task":1,
        "note":"REQUEST ONLY. Not an execution approval; a new explicit one-shot user authorization is required."}
    with (ROOT/"authorization-request.json").open("x",encoding="utf-8") as f:json.dump(request,f,ensure_ascii=False,indent=2)
    return {"launch_freeze_sha256":sha,"core_freeze_sha256":CORE_SHA,"sources":len(sources),"approved":False}


if __name__=="__main__":
    parser=argparse.ArgumentParser();parser.add_argument("--create",action="store_true");args=parser.parse_args()
    print(json.dumps(create() if args.create else {"launch_freeze_sha256":importlib.import_module("reports.a11-v3-launch.run").verify_freeze()},indent=2))
