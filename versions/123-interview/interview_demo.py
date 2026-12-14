"""Offline interview walkthrough. Run from the repository root."""
import json
import logging
import subprocess
import sys
from pathlib import Path

from aiops_evidence.__main__ import demo
from app.investigation.review_demo import run_demo
from app.recovery_demo import demonstrate

ROOT = Path(__file__).resolve().parent


def main():
    if not __debug__:
        raise RuntimeError("Run without -O so the original demonstration checks execute.")
    print("1. 混合调查 | 临时 SQLite + HTTP Mock + FastAPI 任务详情", flush=True)
    investigation = demo(hybrid=True)
    if (investigation["task_status"], investigation["review"], investigation["approved"]) != (
        "succeeded", "needs_review", False
    ):
        raise RuntimeError("Unexpected investigation or approval state")
    states = {row["tool"]: row for row in investigation["query_states"]}
    for action in investigation["actions"]:
        tool = action["tool"]
        source = "模拟模型" if action["source"] == "model" else "程序"
        attempt = states[tool]["attempts"][0]
        print(f"  {source}  {tool}  {attempt['availability']}  {attempt['item_count']} 条")
    print("  succeeded / needs_review / approved=false")
    print("  转交", investigation["recipient"])

    print("2. 独立审批恢复夹具 | 另一个临时库，未执行上一步的草稿", flush=True)
    simulation = run_demo(on_reviewed=demonstrate)["extension"]
    recovery = simulation["recovery"]
    print(f"  执行收据 {len(simulation['receipts'])}，模拟效果 {len(simulation['effects'])}")
    print("  恢复验证", " -> ".join(recovery["statuses"]))
    print(f"  恢复记录 {recovery['record_count']}，事件 {recovery['incident']['status']}")

    print("3. 历史真实回答 | 只读核验，不发送请求", flush=True)
    print("  模式 / 调用次数 / 输入Token / 输出Token / 估算人民币", flush=True)
    subprocess.run([sys.executable, "-B", "versions/122-a11-hybrid-pair/verify.py"],
                   cwd=ROOT, check=True, timeout=30)
    archive = ROOT / "evaluations/hybrid_v1/live/R2-hybrid/paid-calls.json"
    calls = json.loads(archive.read_bytes())
    plan, draft = [json.loads(json.loads(c["raw_response"])["choices"][0]["message"]["content"])
                   for c in calls]
    print("  R2 规划原文", plan["notes"][1])
    print("  R2 报告原文", draft["conclusions"][0]["statement"])
    print("  复核意见：缺少基线或阈值，不能认定两项指标同时偏高。")


if __name__ == "__main__":
    logging.disable(logging.INFO)
    main()
