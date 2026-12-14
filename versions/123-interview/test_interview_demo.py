import subprocess
import sys
from pathlib import Path


def test_offline_interview_walkthrough():
    root = Path(__file__).resolve().parents[1]
    run = subprocess.run(
        [sys.executable, "-X", "utf8", "-B", "-m", "interview_demo"],
        cwd=root, capture_output=True, text=True, encoding="utf8", timeout=100,
    )
    assert run.returncode == 0, run.stderr
    for expected in ("needs_review / approved=false", "执行收据 2，模拟效果 1",
                     "pending -> pending -> pending -> verified -> verified",
                     "恢复记录 1，事件 resolved", "hybrid 4 10083 2044",
                     "缺少可比基线", "同时偏高"):
        assert expected in run.stdout
