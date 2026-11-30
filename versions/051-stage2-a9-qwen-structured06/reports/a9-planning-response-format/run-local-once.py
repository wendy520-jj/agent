"""Explicit one-case review runner; no download, remote fallback or retry."""
import hashlib
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time

import httpx

from app.inference.local_probe import LocalRuntime


root = Path(__file__).resolve().parent


def save(name, value):
    (root / name).write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if (root / "server-launch.json").exists() or (root / "run-001").exists():
    raise SystemExit("Refuse to overwrite or rerun this experiment")
for name, expected in [
    (".runtime/qwen2.5-0.5b-instruct-q4_k_m.gguf", "74a4da8c9fdbcd15bd1f6d01d621410d31c6fc00986f5eb687824e7b93d7a9db"),
    (".runtime/llama-b12774-bin-win-cpu-x64.zip", "44b70b20f3374eec3d16a002beceefef33cc3565678caeb3eea5f6cacba61836"),
]:
    assert hashlib.file_digest(Path(name).open("rb"), "sha256").hexdigest() == expected
with socket.socket() as port:
    port.bind(("127.0.0.1", 18080))
command = LocalRuntime(context=8192).command(Path(".runtime/llama-b12774/llama-server.exe"),
    Path(".runtime/qwen2.5-0.5b-instruct-q4_k_m.gguf"))
env = {key: value for key, value in os.environ.items()
       if not key.startswith(("AIOPS_LLM_", "LLAMA_", "OPENAI_", "DEEPSEEK_"))
       and key.upper() not in {"HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"}}
record = {"command": command, "base_commit": "586103e", "hashes_verified": True,
          "remote_calls": 0, "case_invocations": 0, "owned_server_stopped": False}
save("server-launch.json", record)
with (root / "server-stdout.txt").open("w", encoding="utf-8") as out, (root / "server-stderr.txt").open("w", encoding="utf-8") as err:
    process = subprocess.Popen(command, stdout=out, stderr=err, env=env,
                               creationflags=subprocess.CREATE_NO_WINDOW)
    try:
        record["pid"] = process.pid
        deadline = time.monotonic() + 90
        with httpx.Client(trust_env=False, timeout=2) as client:
            while True:
                if process.poll() is not None:
                    raise RuntimeError("Owned service exited")
                try:
                    ready = client.get("http://127.0.0.1:18080/health").status_code == 200
                except httpx.HTTPError:
                    ready = False
                if ready:
                    break
                if time.monotonic() >= deadline:
                    raise RuntimeError("Startup deadline")
                time.sleep(.25)
            counts = {}
            for turn in ["first", "frozen-second"]:
                messages = [{"role": "user", "content": (root / (turn + "-input.txt")).read_text(encoding="utf-8")}]
                r = client.post("http://127.0.0.1:18080/apply-template", json={"messages": messages})
                r.raise_for_status()
                r = client.post("http://127.0.0.1:18080/tokenize", json={"content": r.json()["prompt"], "add_special": False})
                r.raise_for_status()
                counts[turn] = len(r.json()["tokens"])
                assert counts[turn] + 512 <= 8192
            save("preflight.json", {"input_tokens": counts, "planning_output_tokens": 512,
                 "context": 8192, "attempt_seconds": 40, "manager_seconds": 45, "graph_seconds": 60,
                 "report_seconds": 45, "handler_seconds": 110, "lease_seconds": 135,
                 "max_planning_calls": 3, "max_tool_calls": 2, "max_total_generations": 4,
                 "generation_calls_in_preflight": 0, "budgets_unchanged": True})
        case_command = [sys.executable, "-X", "utf8", "-B", "-m", "app.inference.local_investigation",
                        "--output", str(root / "run-001")]
        record["case_invocations"] = 1
        started = time.perf_counter()
        result = subprocess.run(case_command, env=env, capture_output=True, text=True,
                                encoding="utf-8", errors="replace", timeout=125)
        record.update(case_exit_code=result.returncode, elapsed_s=time.perf_counter() - started)
        (root / "case-cli-output.txt").write_text(result.stdout + result.stderr, encoding="utf-8")
    finally:
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=10)
        record.update(owned_server_stopped=process.poll() is not None, server_exit_code=process.returncode)
        save("server-launch.json", record)
print(json.dumps(record, ensure_ascii=False))
