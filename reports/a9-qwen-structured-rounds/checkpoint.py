"""Create an immutable text snapshot and a checked Git recovery commit."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import winreg


parser = argparse.ArgumentParser()
parser.add_argument("--snapshot", required=True)
parser.add_argument("--message", required=True)
args = parser.parse_args()
assert subprocess.check_output(["git", "branch", "--show-current"], text=True).strip() == "fix/a9-qwen-structured-plan"
root = Path.cwd()
files = [p for folder in ["app", "tests", "reports"] for p in Path(folder).rglob("*")
         if p.is_file() and p.suffix in {".py", ".md", ".json", ".txt", ".mmd"} and "__pycache__" not in p.parts]
files += [Path(n) for n in ["README.md", ".gitignore", "pyproject.toml", "requirements-dev.lock"]]
secrets = []
for scope in ["process", "user", "system"]:
    try:
        if scope == "process":
            value = os.environ.get("AIOPS_LLM_API_KEY")
        else:
            hive, path = ((winreg.HKEY_CURRENT_USER, "Environment") if scope == "user" else
                          (winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"))
            with winreg.OpenKey(hive, path) as key:
                value = winreg.QueryValueEx(key, "AIOPS_LLM_API_KEY")[0]
        if value and len(value) > 8:
            secrets.append(value)
    except OSError:
        pass
for path in files:
    text = path.read_text(encoding="utf-8-sig")
    assert not any(value in text for value in secrets), "Configured credential in " + str(path)
    assert not re.search(r"\b(?:sk-[A-Za-z0-9_-]{20,}|ghp_[A-Za-z0-9]{20,}|AKIA[A-Z0-9]{16})\b", text), "Credential pattern in " + str(path)
history = json.loads(Path("reports/a9-qwen-structured-rounds/history-before.json").read_text(encoding="utf-8"))
assert all(hashlib.sha256(Path(p).read_bytes()).hexdigest() == h for p, h in history.items())
snapshot = Path("versions") / args.snapshot
assert snapshot.parent == Path("versions") and not snapshot.exists()
snapshot.mkdir()
for path in files:
    destination = snapshot / path
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(path, destination)
    assert path.read_bytes() == destination.read_bytes()
subprocess.run(["git", "-c", "core.autocrlf=true", "-c", "core.safecrlf=false", "add", "--",
                "app", "tests", "reports/a9-qwen-structured-rounds", "README.md", str(snapshot)], check=True, capture_output=True)
check = subprocess.run(["git", "diff", "--cached", "--check", "--", "app", "tests", "reports/a9-qwen-structured-rounds", "README.md"], capture_output=True)
if check.returncode:
    issues = [line for line in check.stdout.decode().splitlines() if line and not line.startswith("+")]
    assert all("/source.patch:" in line or (("round11-tests-before-" in line or "full-tests-before-utf8-env.txt:" in line) and ".txt:" in line) for line in issues), "Non-evidence whitespace errors"
result = subprocess.run(["git", "commit", "-m", args.message], check=True, capture_output=True, text=True, encoding="utf-8", errors="replace")
print(result.stdout.splitlines()[0])
print(json.dumps({"snapshot_files": len(files), "history_files_unchanged": len(history), "credential_scan_passed": True}))
