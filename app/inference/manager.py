import asyncio
import json
import logging
import os
from time import perf_counter
from typing import Literal
from uuid import uuid4

import httpx
from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError, model_validator


logger = logging.getLogger(__name__)


class ModelConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    endpoint: str = Field(default="http://127.0.0.1:8080/v1/chat/completions", min_length=1, max_length=2048)
    model: str = Field(default="local-model", min_length=1, max_length=200)
    api_key: SecretStr = SecretStr("")
    attempt_timeout: float = Field(default=4, gt=0, allow_inf_nan=False)
    total_timeout: float = Field(default=12, gt=0, allow_inf_nan=False)
    retries: int = Field(default=1, ge=0, le=2, strict=True)
    concurrency: int = Field(default=1, ge=1, le=4, strict=True)
    backoff: float = Field(default=0.2, ge=0, allow_inf_nan=False)
    thinking_mode: Literal["enabled", "disabled"] | None = None
    json_output: bool = False
    max_output_tokens_limit: int = Field(default=1024, ge=1, le=8192, strict=True)
    input_usd_per_million: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    output_usd_per_million: float | None = Field(default=None, ge=0, allow_inf_nan=False)

    @model_validator(mode="after")
    def validate_endpoint(self):
        url = httpx.URL(self.endpoint)
        if url.scheme not in ("http", "https") or not url.host or url.userinfo or url.query or url.fragment:
            raise ValueError("Use an HTTP(S) endpoint without credentials, query, or fragment")
        return self

    @classmethod
    def from_env(cls):
        # Environment is read only on application/Worker startup, never from model output.
        values = {}
        for name in ("endpoint", "model", "api_key", "attempt_timeout", "total_timeout",
                     "retries", "concurrency", "backoff", "thinking_mode", "json_output",
                     "input_usd_per_million", "output_usd_per_million", "max_output_tokens_limit"):
            value = os.getenv("AIOPS_LLM_" + name.upper())
            if value is not None:
                if name in ("retries", "concurrency", "max_output_tokens_limit"):
                    value = int(value)
                values[name] = value
        return cls(**values)


class InferenceError(Exception):
    def __init__(self, code: str, retryable: bool = False):
        super().__init__(code)
        self.code = code
        self.retryable = retryable
        self.request_id: str | None = None
        self.record = None
        self.raw_output: str | None = None
        self.finish_reason: str | None = None


class Citation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_id: str = Field(min_length=1, max_length=200)
    quote: str = Field(min_length=1, max_length=1000)


class ModelSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")
    observations: list[str] = Field(max_length=10)
    missing_evidence: list[str] = Field(max_length=10)
    citations: list[Citation] = Field(default_factory=list, max_length=10)


class Usage(BaseModel):
    model_config = ConfigDict(extra="ignore")
    prompt_tokens: int = Field(ge=0, strict=True)
    completion_tokens: int = Field(ge=0, strict=True)
    prompt_cache_hit_tokens: int | None = Field(default=None, ge=0, strict=True)
    prompt_cache_miss_tokens: int | None = Field(default=None, ge=0, strict=True)

    @model_validator(mode="after")
    def validate_cache_counts(self):
        hit, miss = self.prompt_cache_hit_tokens, self.prompt_cache_miss_tokens
        if any(value is not None and value > self.prompt_tokens for value in (hit, miss)):
            raise ValueError("Cache counts exceed prompt token count")
        if hit is not None and miss is not None and hit + miss != self.prompt_tokens:
            raise ValueError("Cache counts must sum to prompt token count")
        return self


class ProviderReply(BaseModel):
    text: str
    usage: Usage | None = None
    finish_reason: str | None = None
    provider_model: str | None = None


class CompatibleProvider:
    """Single non-streaming chat-completions adapter; no SDK-internal retries."""

    def __init__(self, config: ModelConfig, client: httpx.AsyncClient):
        self.config = config
        self.client = client

    def response_format(self):
        return {"type": "json_object"}

    async def complete(self, prompt: str, max_tokens: int) -> ProviderReply:
        headers = {}
        if self.config.api_key.get_secret_value():
            headers["Authorization"] = "Bearer " + self.config.api_key.get_secret_value()
        body = {"model": self.config.model, "messages": [{"role": "user", "content": prompt}],
                "max_tokens": max_tokens, "temperature": 0}
        if self.config.thinking_mode is not None:
            body["thinking"] = {"type": self.config.thinking_mode}
        if self.config.json_output:
            body["response_format"] = self.response_format()
        try:
            response = await self.client.post(
                self.config.endpoint, headers=headers,
                json=body,
                timeout=self.config.attempt_timeout, follow_redirects=False,
            )
        except httpx.TimeoutException as error:
            raise InferenceError("provider_timeout", True) from error
        except httpx.TransportError as error:
            raise InferenceError("provider_unavailable", True) from error
        if response.status_code >= 400 or response.is_redirect:
            raise InferenceError("provider_http_" + str(response.status_code),
                                 response.status_code in (429, 500, 502, 503, 504))
        try:
            payload = response.json()
            choice = payload["choices"][0]
            text = choice["message"]["content"]
            if not isinstance(text, str) or not text.strip():
                raise ValueError("Empty or non-text response")
            usage = Usage.model_validate(payload["usage"]) if payload.get("usage") is not None else None
        except (ValueError, KeyError, IndexError, TypeError, ValidationError) as error:
            raise InferenceError("invalid_provider_output") from error
        # Even truncated responses can have incurred token usage.
        return ProviderReply(text=text, usage=usage, finish_reason=choice.get("finish_reason"),
                             provider_model=payload.get("model"))


class CallRecord(BaseModel):
    request_id: str
    model: str
    provider_model: str | None = None
    task_id: str | None = None
    status: Literal["succeeded", "failed", "cancelled"] = "failed"
    error_code: str | None = None
    attempts: int = 0
    latency_ms: float = 0
    queue_ms: float = 0
    input_tokens: int | None = None
    output_tokens: int | None = None
    cache_hit_tokens: int | None = None
    cache_miss_tokens: int | None = None
    usage_complete: bool = True
    estimated_cost_usd: float | None = None


class InferenceResult(BaseModel):
    text: str
    parsed: dict[str, object] | None
    record: CallRecord
    finish_reason: str | None = None


class InferenceManager:
    def __init__(self, provider: CompatibleProvider):
        self.provider = provider
        self.config = provider.config
        self._slots = asyncio.Semaphore(self.config.concurrency)

    async def generate(
        self, prompt: str, max_tokens: int = 256, output_model: type[BaseModel] | None = None,
        task_id: str | None = None,
    ) -> InferenceResult:
        if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > 16000:
            raise ValueError("Prompt must contain between 1 and 16000 characters")
        if type(max_tokens) is not int or not 1 <= max_tokens <= self.config.max_output_tokens_limit:
            raise ValueError("max_tokens exceeds the configured output limit")
        record = CallRecord(request_id=str(uuid4()), model=self.config.model, task_id=task_id)
        start = perf_counter()
        acquired = False
        reply = None
        try:
            # Includes queue wait, every attempt, and retry backoff.
            async with asyncio.timeout(self.config.total_timeout):
                async with self._slots:
                    acquired = True
                    record.queue_ms = (perf_counter() - start) * 1000
                    for attempt in range(self.config.retries + 1):
                        record.attempts += 1
                        try:
                            async with asyncio.timeout(self.config.attempt_timeout):
                                reply = await self.provider.complete(prompt, max_tokens)
                        except (InferenceError, TimeoutError) as error:
                            # A failed request can still have run at the provider.
                            record.usage_complete = False
                            failure = error if isinstance(error, InferenceError) else InferenceError("provider_timeout", True)
                            if not failure.retryable or attempt == self.config.retries:
                                raise failure
                            await asyncio.sleep(self.config.backoff * (2 ** attempt))
                            continue
                        if reply.usage is None:
                            record.usage_complete = False
                        else:
                            record.input_tokens = (record.input_tokens or 0) + reply.usage.prompt_tokens
                            record.output_tokens = (record.output_tokens or 0) + reply.usage.completion_tokens
                            if reply.usage.prompt_cache_hit_tokens is not None:
                                record.cache_hit_tokens = (record.cache_hit_tokens or 0) + reply.usage.prompt_cache_hit_tokens
                            if reply.usage.prompt_cache_miss_tokens is not None:
                                record.cache_miss_tokens = (record.cache_miss_tokens or 0) + reply.usage.prompt_cache_miss_tokens
                        record.provider_model = reply.provider_model
                        if reply.finish_reason == "length":
                            raise InferenceError("truncated_output")
                        parsed = None
                        if output_model is not None:
                            try:
                                parsed = output_model.model_validate_json(reply.text).model_dump(mode="json")
                            except ValidationError as error:
                                raise InferenceError("invalid_model_output") from error
                        record.status = "succeeded"
                        return InferenceResult(text=reply.text, parsed=parsed, record=record, finish_reason=reply.finish_reason)
        except TimeoutError as error:
            if record.attempts:
                record.usage_complete = False
            record.error_code = "total_timeout"
            failure = InferenceError("total_timeout", True)
            failure.request_id = record.request_id
            failure.record = record
            raise failure from error
        except InferenceError as error:
            record.error_code = error.code
            error.request_id = record.request_id
            error.record = record
            # Keep returned model text for callers that explicitly preserve a
            # failed draft. Never copy HTTP headers or provider error bodies.
            if reply is not None:
                error.raw_output, error.finish_reason = reply.text, reply.finish_reason
            raise
        except asyncio.CancelledError:
            record.status = "cancelled"
            record.error_code = "cancelled"
            record.usage_complete = False
            raise
        except Exception as error:
            record.error_code = "provider_error"
            record.usage_complete = False
            failure = InferenceError("provider_error")
            failure.request_id = record.request_id
            failure.record = record
            raise failure from error
        finally:
            record.latency_ms = (perf_counter() - start) * 1000
            if not acquired:
                record.queue_ms = record.latency_ms
            if (record.usage_complete and record.input_tokens is not None
                and record.output_tokens is not None and self.config.input_usd_per_million is not None
                and self.config.output_usd_per_million is not None):
                record.estimated_cost_usd = (record.input_tokens * self.config.input_usd_per_million
                                           + record.output_tokens * self.config.output_usd_per_million) / 1_000_000
            # No prompts, model text, headers, API key, or provider response bodies.
            logger.info("llm_call %s", record.model_dump_json())
