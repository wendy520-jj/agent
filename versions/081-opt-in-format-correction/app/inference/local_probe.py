"""Bounded, local-only A9 service probe; does not initialize any database.

Ordinary generation uses InferenceManager. The sequential SSE capability probe
uses the same explicit configuration, but is not a production streaming Manager.
No environment-derived endpoint, API key, retry, or model download is used here.
"""

import argparse
import asyncio
import json
from pathlib import Path
from time import perf_counter

import httpx
from pydantic import BaseModel, ConfigDict, Field

from app.inference.manager import CompatibleProvider, InferenceError, InferenceManager, ModelConfig, Usage


MODEL_ALIAS = "aiops-local-qwen05"
DEEPSEEK_ALIAS = "aiops-local-deepseek-r1-15b"
QWEN15_ALIAS = "aiops-local-qwen15-instruct"
QWEN_STRUCTURED_ALIASES = frozenset({MODEL_ALIAS, QWEN15_ALIAS})
LOCAL_MODEL_ALIASES = frozenset({MODEL_ALIAS, DEEPSEEK_ALIAS, QWEN15_ALIAS})
BASE_URL = "http://127.0.0.1:18080"
PROMPT = "请用一句简短的中文说明：CPU使用率升高是否足以确定根因？不要使用工具，不要输出JSON。"


class LocalRuntime(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    threads: int = Field(default=6, ge=1, le=6, strict=True)
    context: int = Field(default=2048, ge=512, le=8192, strict=True)

    def command(self, server: Path, model: Path) -> list[str]:
        return [str(server), "--model", str(model), "--alias", MODEL_ALIAS,
                "--host", "127.0.0.1", "--port", "18080", "--n-gpu-layers", "0",
                "--threads", str(self.threads), "--threads-batch", str(self.threads),
                "--ctx-size", str(self.context), "--parallel", "1", "--batch-size", "128",
                "--ubatch-size", "128"]


def local_config() -> ModelConfig:
    return ModelConfig(endpoint=BASE_URL + "/v1/chat/completions", model=MODEL_ALIAS,
                       attempt_timeout=90, total_timeout=95, retries=0, concurrency=1,
                       max_output_tokens_limit=96, input_usd_per_million=0, output_usd_per_million=0)


def require_local(config: ModelConfig) -> None:
    if (config.endpoint != BASE_URL + "/v1/chat/completions"
            or config.api_key.get_secret_value() or config.retries != 0):
        raise ValueError("Probe requires the fixed loopback endpoint, no key and no retries")


class LocalProbeProvider(CompatibleProvider):
    """Alias guard scoped to the probe, without changing the remote provider."""

    def response_format(self):
        from app.inference.constraints import local_response_schema
        schema = local_response_schema.get()
        if schema is None:
            return super().response_format()
        return {"type": "json_schema", "json_schema": {"name": "local_decision", "strict": True, "schema": schema}}

    async def complete(self, prompt: str, max_tokens: int):
        reply = await super().complete(prompt, max_tokens)
        code = None
        if reply.provider_model != self.config.model:
            code = "model_alias_mismatch"
        elif reply.finish_reason not in ("stop", "length"):
            code = "completion_unconfirmed"
        # length is rejected by InferenceManager, which also retains its usage.
        if code:
            error = InferenceError(code)
            error.raw_output = reply.text
            error.finish_reason = reply.finish_reason
            raise error
        return reply


async def stream_probe(client: httpx.AsyncClient, config: ModelConfig) -> dict:
    """Strictly bounded SSE read, measuring first nonempty text, never first event."""
    require_local(config)
    body = {"model": config.model, "messages": [{"role": "user", "content": PROMPT}],
            "temperature": 0, "max_tokens": 96, "stream": True,
            "stream_options": {"include_usage": True}}
    record = {"request": body, "raw_lines": [], "text": "", "usage": None,
              "first_text_ms": None, "finish_reason": None, "finish_reasons": [], "done": False,
              "status": "failed", "error_code": None}
    start = perf_counter()
    try:
        async with asyncio.timeout(config.total_timeout):
            async with client.stream("POST", config.endpoint, json=body,
                                     timeout=config.attempt_timeout, follow_redirects=False) as response:
                record["http_status"] = response.status_code
                if response.status_code != 200:
                    raise ValueError("stream_http_status")
                size = 0
                async for line in response.aiter_lines():
                    size += len(line.encode("utf-8"))
                    if size > 65536 or len(record["raw_lines"]) >= 512:
                        raise ValueError("stream_limit")
                    record["raw_lines"].append(line)
                    if not line or line.startswith(":"):
                        continue
                    if not line.startswith("data: "):
                        raise ValueError("invalid_sse_line")
                    data = line[6:]
                    if data == "[DONE]":
                        record["done"] = True
                        break
                    payload = json.loads(data)
                    if not isinstance(payload, dict) or payload.get("error"):
                        raise ValueError("invalid_sse_payload")
                    # Validate every data event, including trailing usage events.
                    if payload.get("model") != config.model:
                        raise InferenceError("model_alias_mismatch")
                    if payload.get("usage") is not None:
                        record["usage"] = Usage.model_validate(payload["usage"]).model_dump(mode="json")
                    choices = payload.get("choices", [])
                    if not isinstance(choices, list) or len(choices) > 1:
                        raise ValueError("invalid_sse_choices")
                    if choices:
                        choice = choices[0]
                        text = choice.get("delta", {}).get("content")
                        if text is not None and not isinstance(text, str):
                            raise ValueError("invalid_sse_text")
                        if text:
                            if "stop" in record["finish_reasons"]:
                                raise InferenceError("stream_content_after_stop")
                            if record["first_text_ms"] is None:
                                record["first_text_ms"] = (perf_counter() - start) * 1000
                            record["text"] += text
                        if choice.get("finish_reason") is not None:
                            reason = choice["finish_reason"]
                            if not isinstance(reason, str):
                                raise ValueError("invalid_finish_reason")
                            record["finish_reasons"].append(reason)
                            # Keep the first unsuccessful terminal reason sticky;
                            # retain later events/usage without turning it into stop.
                            if record["finish_reason"] in (None, "stop"):
                                record["finish_reason"] = reason
                if "length" in record["finish_reasons"]:
                    raise InferenceError("truncated_output")
                if not record["done"] or not record["text"].strip():
                    raise ValueError("incomplete_stream")
                if record["finish_reason"] != "stop":
                    raise ValueError("stream_not_stopped")
                record["status"] = "succeeded"
    except InferenceError as error:
        record["error_code"] = error.code
    except TimeoutError:
        record["error_code"] = "stream_total_timeout"
    except httpx.HTTPError:
        record["error_code"] = "stream_transport_error"
    except (ValueError, TypeError, AttributeError, KeyError):
        record["error_code"] = "invalid_or_incomplete_stream"
    record["latency_ms"] = (perf_counter() - start) * 1000
    return record


async def run_probe(output: Path, transport: httpx.AsyncBaseTransport | None = None) -> dict:
    # Never overwrite a prior run, including failed or partial runs.
    output.mkdir(parents=True, exist_ok=False)
    config = local_config()
    require_local(config)
    report = {"kind": "local_service_capability_only", "remote_calls": 0,
              "provider_fee_usd": 0, "business_diagnosis_evaluated": False,
              "runtime": LocalRuntime().model_dump(),
              "config": config.model_dump(mode="json", exclude={"api_key"}),
              "ordinary": {"status": "failed"}}

    async def capture(response: httpx.Response):
        if response.request.url.path.endswith("/chat/completions"):
            request = json.loads(response.request.content)
            if not request.get("stream"):
                report["ordinary"]["request"] = request
                await response.aread()
                report["ordinary"]["http_status"] = response.status_code
                report["ordinary"]["raw_response"] = response.text

    try:
        async with httpx.AsyncClient(transport=transport, trust_env=False,
                                    event_hooks={"response": [capture]}) as client:
            health = await client.get(BASE_URL + "/health", timeout=5, follow_redirects=False)
            report["health"] = {"status_code": health.status_code, "body": health.text[:4096]}
            if health.status_code != 200:
                raise ValueError("local_server_not_ready")
            try:
                result = await InferenceManager(LocalProbeProvider(config, client)).generate(PROMPT, max_tokens=96)
                report["ordinary"].update(status="succeeded", result=result.model_dump(mode="json"))
            except InferenceError as error:
                report["ordinary"].update(error_code=error.code, raw_output=error.raw_output,
                                          finish_reason=error.finish_reason,
                                          record=error.record.model_dump(mode="json") if error.record else None)
            report["streaming"] = await stream_probe(client, config)
    except (httpx.HTTPError, ValueError):
        report["error_code"] = "local_service_unavailable"
    finally:
        report["passed"] = (report["ordinary"]["status"] == "succeeded"
                            and report.get("streaming", {}).get("status") == "succeeded")
        (output / "probe.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True, help="New output directory; existing paths refused")
    args = parser.parse_args()
    report = asyncio.run(run_probe(args.output))
    print(json.dumps({"passed": report["passed"], "report": str(args.output / "probe.json"),
                      "remote_calls": 0}, ensure_ascii=False))
    return 0 if report["passed"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
