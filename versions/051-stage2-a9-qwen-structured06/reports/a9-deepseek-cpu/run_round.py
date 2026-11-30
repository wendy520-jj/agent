"""One bounded local case per version; call as a module from repository root."""
import argparse
import ctypes
from ctypes import wintypes
import hashlib
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time

import httpx

from app.inference.local_probe import DEEPSEEK_ALIAS, LocalRuntime


class Memory(ctypes.Structure):
    _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD)] + [
        (name, ctypes.c_size_t) for name in ["PeakWorkingSetSize", "WorkingSetSize", "QuotaPeakPagedPoolUsage",
        "QuotaPagedPoolUsage", "QuotaPeakNonPagedPoolUsage", "QuotaNonPagedPoolUsage", "PagefileUsage", "PeakPagefileUsage"]]


class SystemMemory(ctypes.Structure):
    _fields_ = [("length", wintypes.DWORD), ("load", wintypes.DWORD)] + [
        (name, ctypes.c_ulonglong) for name in ["total", "available", "page_total", "page_available",
                                             "virtual_total", "virtual_available", "extended"]]


def available_gib():
    status = SystemMemory(); status.length = ctypes.sizeof(status)
    assert ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status))
    return round(status.available / 1024**3, 3)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--round", required=True, type=int, choices=range(1, 6))
    args = parser.parse_args()
    root = Path(__file__).resolve().parent / f"round-{args.round:02}"
    root.mkdir(exist_ok=False)
    def save(name, obj):
        (root / name).write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    model = Path(".runtime/DeepSeek-R1-Distill-Qwen-1.5B-Q4_K_M.gguf")
    sha = hashlib.file_digest(model.open("rb"), "sha256").hexdigest()
    assert sha == "1741e5b2d062b07acf048bf0d2c514dadf2a48f94e2b4aa0cfe069af3838ee2f"
    with socket.socket() as s:
        s.bind(("127.0.0.1", 18080))
    command = LocalRuntime(context=8192).command(Path(".runtime/llama-b12774/llama-server.exe"), model)
    command[command.index("--alias") + 1] = DEEPSEEK_ALIAS
    command += ["--reasoning-format", "deepseek"]
    if args.round == 2:
        command += ["--reasoning-budget", "64"]
    elif args.round >= 3:
        command += ["--reasoning", "off", "--reasoning-budget", "0"]
    env = {k: v for k, v in os.environ.items() if not k.startswith(("AIOPS_LLM_", "LLAMA_", "OPENAI_", "DEEPSEEK_"))
           and k.upper() not in {"HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"}}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    record = {"round": args.round, "source_commit": subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
        "command": command, "model_sha256": sha, "model_bytes": model.stat().st_size,
        "remote_calls": 0, "api_fee": 0, "samples": [], "owned_server_stopped": False}
    record["available_gib_before_load"] = available_gib()
    record["source_hashes"] = {name: hashlib.sha256(Path(name).read_bytes()).hexdigest() for name in
        ["app/investigation/graph.py", "app/investigation/report.py", "app/inference/local_investigation.py", "app/worker.py"]}
    (root / "source.patch").write_bytes(subprocess.check_output(["git", "diff", "HEAD", "--", "app"]))
    assert record["available_gib_before_load"] >= 3.5, "Insufficient current physical headroom"
    save("runtime.json", record)
    with (root / "server-stdout.txt").open("w", encoding="utf-8") as out, (root / "server-stderr.txt").open("w", encoding="utf-8") as err:
        server = subprocess.Popen(command, env=env, stdout=out, stderr=err, creationflags=subprocess.CREATE_NO_WINDOW)
        try:
            until = time.monotonic() + 90
            with httpx.Client(trust_env=False, timeout=3) as client:
                while True:
                    assert server.poll() is None, "Local service exited"
                    try:
                        if client.get("http://127.0.0.1:18080/health").status_code == 200:
                            break
                    except httpx.HTTPError:
                        pass
                    assert time.monotonic() < until, "Startup deadline"
                    time.sleep(.25)
                messages = [{"role": "user", "content": Path("reports/a9-planning-response-format/first-input.txt").read_text(encoding="utf-8")}]
                r = client.post("http://127.0.0.1:18080/apply-template", json={"messages": messages}); r.raise_for_status()
                r = client.post("http://127.0.0.1:18080/tokenize", json={"content": r.json()["prompt"], "add_special": False}); r.raise_for_status()
                record["preflight_input_tokens"] = len(r.json()["tokens"])
                assert record["preflight_input_tokens"] + 512 < 8192
            cli = [sys.executable, "-X", "utf8", "-B", "-m", "app.inference.local_investigation", "--profile", "deepseek", "--output", str(root / "case")]
            started = time.monotonic()
            with (root / "case-cli-output.txt").open("w", encoding="utf-8") as log:
                case = subprocess.Popen(cli, env=env, stdout=log, stderr=log, creationflags=subprocess.CREATE_NO_WINDOW)
                try:
                    while case.poll() is None:
                        counters = Memory(); counters.cb = ctypes.sizeof(counters)
                        if ctypes.windll.psapi.GetProcessMemoryInfo(wintypes.HANDLE(server._handle), ctypes.byref(counters), counters.cb):
                            record["samples"].append({"elapsed_s": round(time.monotonic()-started, 2),
                                "system_available_gib": available_gib(),
                                "working_set_mib": round(counters.WorkingSetSize / 1048576, 2),
                                "peak_working_set_mib": round(counters.PeakWorkingSetSize / 1048576, 2)})
                        assert time.monotonic() - started < 125, "Case wrapper deadline"
                        time.sleep(1)
                finally:
                    if case.poll() is None:
                        case.terminate(); case.wait(timeout=10)
                record.update(case_exit=case.returncode, elapsed_s=time.monotonic()-started)
        except BaseException as error:
            record["wrapper_error_type"] = type(error).__name__
            raise
        finally:
            server.terminate()
            try:
                server.wait(timeout=10)
            except subprocess.TimeoutExpired:
                server.kill(); server.wait(timeout=10)
            record["owned_server_stopped"] = server.poll() is not None
            save("runtime.json", record)
    outcome = json.loads((root / "case/outcome.json").read_text(encoding="utf-8"))
    print(json.dumps({"round": args.round, "task_status": outcome["task"]["status"], "error": outcome["task"]["error_code"],
        "calls": outcome["local_generation_calls"], "diagnosis": outcome["diagnosis_generated"],
        "peak_model_working_set_mib": max((s["peak_working_set_mib"] for s in record["samples"]), default=None)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
