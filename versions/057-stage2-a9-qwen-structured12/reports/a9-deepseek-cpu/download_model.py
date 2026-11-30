"""Bounded range download of the single approved model; verify before rename."""
from concurrent.futures import ThreadPoolExecutor, as_completed
import hashlib
import json
from pathlib import Path
import time
import urllib.request

URL = "https://huggingface.co/bartowski/DeepSeek-R1-Distill-Qwen-1.5B-GGUF/resolve/755373c/DeepSeek-R1-Distill-Qwen-1.5B-Q4_K_M.gguf"
SIZE = 1117320800
SHA = "1741e5b2d062b07acf048bf0d2c514dadf2a48f94e2b4aa0cfe069af3838ee2f"
target = Path(".runtime/DeepSeek-R1-Distill-Qwen-1.5B-Q4_K_M.gguf")
parts = target.with_suffix(".gguf.parts")
parts.mkdir(exist_ok=True)
started = time.monotonic()


def fetch(index):
    start, end = index * 8 * 1024**2, min(SIZE, (index + 1) * 8 * 1024**2) - 1
    part = parts / f"{index:04}.part"
    if part.exists() and part.stat().st_size == end - start + 1:
        return part.stat().st_size
    for attempt in range(3):
        try:
            request = urllib.request.Request(URL + f"?download=true&segment={index}",
                headers={"Range": f"bytes={start}-{end}"})
            with urllib.request.urlopen(request, timeout=60) as response, part.open("wb") as out:
                assert response.status == 206 and response.headers.get("Content-Range") == f"bytes {start}-{end}/{SIZE}"
                while chunk := response.read(256 * 1024):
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
        for result in as_completed([pool.submit(fetch, i) for i in range((SIZE + 8 * 1024**2 - 1) // (8 * 1024**2))]):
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
Path("reports/a9-deepseek-cpu/download.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
print("Model verified", flush=True)
