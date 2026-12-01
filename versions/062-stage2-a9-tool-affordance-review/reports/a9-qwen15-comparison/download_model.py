"""Bounded range download of the single approved model; verify before rename."""
from concurrent.futures import ThreadPoolExecutor, as_completed
import hashlib
import json
from pathlib import Path
import time
import urllib.request

URL = "https://huggingface.co/Qwen/Qwen2.5-1.5B-Instruct-GGUF/resolve/91cad51170dc346986eccefdc2dd33a9da36ead9/qwen2.5-1.5b-instruct-q4_k_m.gguf"
SIZE = 1117320736
SHA = "6a1a2eb6d15622bf3c96857206351ba97e1af16c30d7a74ee38970e434e9407e"
target = Path(".runtime/qwen2.5-1.5b-instruct-q4_k_m.gguf")
parts = target.with_suffix(".gguf.smallparts")
# Recheck host RAM/disk immediately before any download writes.
import ctypes
import shutil
from datetime import datetime, timezone
class Memory(ctypes.Structure):
    _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong)] + [(n, ctypes.c_ulonglong) for n in
        ["total", "available", "page_total", "page_available", "virtual_total", "virtual_available", "extended"]]
m = Memory(); m.length = ctypes.sizeof(m)
assert ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
resource = {"at": datetime.now(timezone.utc).isoformat(), "os_total_gib": m.total/1024**3,
    "available_gib": m.available/1024**3, "disk_free_gib": shutil.disk_usage(target.parent).free/1024**3,
    "model_bytes": SIZE, "download_buffer_mib_upper_bound": 4, "load_not_authorized_by_resource_check": True}
Path("reports/a9-qwen15-comparison/pre-download-resources-resume.json").write_text(json.dumps(resource, indent=2)+"\n", encoding="utf-8")
assert resource["disk_free_gib"] >= 4 and resource["available_gib"] >= 1, "Download resource guard"
parts.mkdir(exist_ok=True)
started = time.monotonic()


def fetch(index):
    start, end = index * 1 * 1024**2, min(SIZE, (index + 1) * 1 * 1024**2) - 1
    part = parts / f"{index:04}.part"
    if part.exists() and part.stat().st_size == end - start + 1:
        return part.stat().st_size
    for attempt in range(3):
        try:
            request = urllib.request.Request(URL + f"?download=true&segment={index}",
                headers={"Range": f"bytes={start}-{end}"})
            with urllib.request.urlopen(request, timeout=60) as response, part.open("wb") as out:
                assert response.status == 206 and response.headers.get("Content-Range") == f"bytes {start}-{end}/{SIZE}"
                while chunk := response.read(16 * 1024):
                    out.write(chunk)
                    assert time.monotonic() - started < 1800, "Download deadline"
            assert part.stat().st_size == end - start + 1
            return part.stat().st_size
        except Exception:
            if attempt == 2:
                raise RuntimeError(f"Segment {index} failed; partial files retained") from None
    raise AssertionError


if target.exists():
    assert hashlib.file_digest(target.open("rb"), "sha256").hexdigest() == SHA
else:
    total = 0
    with ThreadPoolExecutor(max_workers=16) as pool:
        for result in as_completed([pool.submit(fetch, i) for i in range((SIZE + 1 * 1024**2 - 1) // (1 * 1024**2))]):
            total += result.result()
            print("Verified range bytes received:", total, "/", SIZE, flush=True)
    pending = target.with_suffix(".gguf.verified.part")
    digest = hashlib.sha256()
    with pending.open("wb") as out:
        for part in sorted(parts.glob("*.part")):
            with part.open("rb") as source:
                while chunk := source.read(1024**2):
                    digest.update(chunk); out.write(chunk)
    assert pending.stat().st_size == SIZE and digest.hexdigest() == SHA
    pending.replace(target)
report = {"url": URL, "size": SIZE, "sha256": SHA, "sha256_verified": True,
          "seconds": time.monotonic() - started, "model_loaded": False, "api_cost": 0}
Path("reports/a9-qwen15-comparison/download.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
print("Model verified", flush=True)
