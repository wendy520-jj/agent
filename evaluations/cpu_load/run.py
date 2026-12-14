"""A10: local Windows CPU load check, no remote provider or API key."""
import asyncio
import ctypes
import hashlib
import json
import socket
import subprocess
import sys
from pathlib import Path
from statistics import median
from time import perf_counter

import httpx

from app.inference.local_probe import BASE_URL, LocalRuntime, local_config, stream_probe


def memory_gib():
    # MEMORYSTATUSEX starts with two DWORDs followed by seven DWORDLONGs.
    data = (ctypes.c_ulonglong * 8)()
    data[0] = ctypes.sizeof(data)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(data)):
        raise OSError("Memory check failed")
    return round(data[2] / 2**30, 3)


def summary(rows):
    seconds = max(x["end_ms"] for x in rows) / 1000
    ok = [x for x in rows if x["sse"]["status"] == "succeeded"]
    tokens = [x["sse"]["usage"]["completion_tokens"] for x in ok if x["sse"]["usage"]]
    return dict(ok=len(ok), total=len(rows), seconds=seconds, requests_s=len(ok) / seconds,
                tokens_s=sum(tokens) / seconds if ok and len(tokens) == len(ok) else None,
                median_ms={k: median(x[k] for x in ok) if ok else None
                           for k in ("queue_ms", "first_text_ms", "arrival_to_text_ms", "e2e_ms")})


async def measure(client, level):
    slots = asyncio.Semaphore(level)
    start = perf_counter()
    config = local_config()

    def now():
        return (perf_counter() - start) * 1000

    async def request():
        arrival = now()
        async with slots:
            begin = now()
            reply = await stream_probe(client, config)
            end = now()
        first = reply["first_text_ms"]
        return dict(arrival_ms=arrival, begin_ms=begin, end_ms=end, queue_ms=begin-arrival,
                    first_text_ms=first, text_at_ms=None if first is None else begin+first,
                    arrival_to_text_ms=None if first is None else begin-arrival+first,
                    e2e_ms=end-arrival, sse=reply)

    return await asyncio.gather(*(request() for _ in range(4)))


async def run(out):
    runtime = LocalRuntime()
    model = Path(".runtime/qwen2.5-0.5b-instruct-q4_k_m.gguf")
    server = Path(".runtime/llama-b12774/llama-server.exe")
    with model.open("rb") as f:
        sha = hashlib.file_digest(f, "sha256").hexdigest()
    if sha != "74a4da8c9fdbcd15bd1f6d01d621410d31c6fc00986f5eb687824e7b93d7a9db":
        raise ValueError("Unexpected model")
    with socket.socket() as check:
        check.bind(("127.0.0.1", 18080))
    if memory_gib() < 2:
        raise RuntimeError("Insufficient RAM")
    out.mkdir(parents=True, exist_ok=False)
    command = runtime.command(server, model)

    def save(name, data):
        (out / name).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf8")

    save("setup.json", dict(command=command, model_sha256=sha, available_gib=memory_gib()))
    proc = subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            creationflags=subprocess.CREATE_NO_WINDOW)
    try:
        async with httpx.AsyncClient(trust_env=False) as client:
            async with asyncio.timeout(60):
                while True:
                    if proc.poll() is not None:
                        raise RuntimeError("Server exited")
                    try:
                        if (await client.get(BASE_URL + "/health", timeout=1)).status_code == 200:
                            break
                    except httpx.HTTPError:
                        pass
                    await asyncio.sleep(.4)
            warm = await stream_probe(client, local_config())
            save("warm.json", warm)
            if warm["status"] != "succeeded":
                raise RuntimeError("Warmup failed")
            for level in (1, 2, 4):
                if memory_gib() < 1.25 or proc.poll() is not None:
                    raise RuntimeError("Memory or server guard")
                rows = await measure(client, level)
                stats = summary(rows)
                save(f"c{level}.json", dict(available_gib=memory_gib(), rows=rows, stats=stats))
                print(level, stats, flush=True)
                if stats["ok"] != len(rows) or stats["seconds"] > 60:
                    raise RuntimeError("Load guard")
    finally:
        if proc.poll() is None:
            proc.terminate()
            proc.wait(timeout=15)


if __name__ == "__main__":
    asyncio.run(run(Path(sys.argv[1])))
