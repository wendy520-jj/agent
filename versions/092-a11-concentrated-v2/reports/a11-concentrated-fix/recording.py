"""Six-call recorder with a shared frozen batch gate. Never creates a transport.

Only the future explicitly authorized launcher may supply a real inner HTTP
transport. Offline tests supply MockTransport; no key/header is recorded.
"""
from dataclasses import asdict
from datetime import datetime, UTC
from decimal import Decimal
import json
from time import perf_counter

import httpx

ENDPOINT = "https://api.deepseek.com/chat/completions"
MAX_CALLS, MAX_CNY = 56, Decimal(8)


def save(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, default=str)+"\n", encoding="utf-8")


class RecordingTransportV2(httpx.AsyncBaseTransport):
    def __init__(self, output, budget, global_ledger, *, inner):
        self.output, self.budget, self.global_ledger, self.inner = output, budget, global_ledger, inner
        self.calls, self.reserved, self.stopped = [], Decimal(0), False

    async def handle_async_request(self, request):
        body = json.loads(await request.aread())
        phase = self.budget.records[-1]["phase"] if self.budget.records else None
        upper = len(json.dumps(body.get("messages", []), ensure_ascii=False).encode()) + 16384
        reserve = (Decimal(upper)*2 + Decimal(body.get("max_tokens", 0))*8)/1000000
        g = self.global_ledger
        if (self.stopped or len(self.calls) >= 6 or len(self.budget.records) != len(self.calls)+1
                or str(request.url) != ENDPOINT or request.method != "POST"
                or body.get("model") != "deepseek-flash" or body.get("thinking") != {"type": "disabled"}
                or body.get("response_format") != {"type": "json_object"} or body.get("stream") or body.get("tools")
                or phase not in {"planning", "correction", "report"}
                or body.get("max_tokens") != (2048 if phase == "report" else 512)
                or upper > 65536 or self.reserved+reserve > 1 or g["calls"] >= MAX_CALLS
                or Decimal(g["reserved_cny"])+reserve > MAX_CNY or g.get("stop_reason")
                or "A11_V2_REFERENCE_ONLY_NOT_FOR_MODEL" in json.dumps(body)):
            raise httpx.TransportError("Frozen v2 boundary rejected")
        row = {"index": len(self.calls)+1, "phase": phase, "request": body,
            "request_at_utc": datetime.now(UTC).isoformat(), "input_token_upper_bound": upper,
            "reserved_cny": str(reserve), "response_status": None, "raw_response": None, "usage": None}
        self.calls.append(row); self.reserved += reserve
        g.update(calls=g["calls"]+1, reserved_cny=str(Decimal(g["reserved_cny"])+reserve))
        save(self.output.parent/"global-budget.json", g)
        save(self.output/"paid-calls.json", self.calls)
        save(self.output/"budget.json", asdict(self.budget))
        started = perf_counter()
        try:
            response = await self.inner.handle_async_request(request)
            await response.aread(); response.request = request
            row.update(response_status=response.status_code, raw_response=response.text)
            save(self.output/"paid-calls.json", self.calls)  # Preserve before any rejection.
            if response.status_code >= 400 or response.is_redirect:
                self.stopped = True
                if response.status_code in {401, 403, 429}:
                    g["stop_reason"] = "provider_auth_or_rate_limit"
                return response
            data = response.json();usage = data["usage"]
            row.update(actual_model=data["model"], usage=usage)
            if (not data["model"] or any(type(usage.get(k)) is not int or usage[k] < 0
                    for k in ("prompt_tokens", "completion_tokens"))
                    or usage["prompt_tokens"] > upper or usage["completion_tokens"] > body["max_tokens"]
                    or data["choices"][0]["finish_reason"] != "stop"):
                raise httpx.TransportError("Identity/usage/completion rejected")
            row["estimated_cny_peak_no_cache"] = str((Decimal(usage["prompt_tokens"])*2+Decimal(usage["completion_tokens"])*8)/1000000)
            return response
        except BaseException as error:
            self.stopped = True; row["error_type"] = type(error).__name__
            raise
        finally:
            row["latency_ms"] = (perf_counter()-started)*1000
            save(self.output/"paid-calls.json", self.calls)
            save(self.output.parent/"global-budget.json", g)

    async def aclose(self):
        await self.inner.aclose()
