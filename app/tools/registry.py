import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from time import perf_counter
from uuid import uuid4

from pydantic import BaseModel, ValidationError


logger = logging.getLogger(__name__)


class InvalidToolOutput(Exception):
    """A tool returned structurally valid but untrusted business data."""


@dataclass(frozen=True)
class ToolContext:
    service: str
    allowed_tools: frozenset[str]


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    parameters: type[BaseModel]
    handler: Callable[[BaseModel], Awaitable[list[dict[str, object]]]]
    timeout: float = 2


class ToolResult(BaseModel):
    request_id: str
    tool: str
    status: str
    items: list[dict[str, object]]
    error_code: str | None = None
    latency_ms: float = 0


class ToolRegistry:
    def __init__(self):
        self._tools: dict[str, ToolSpec] = {}

    def register(self, tool: ToolSpec) -> None:
        if tool.name in self._tools:
            raise ValueError("Duplicate tool name")
        if not 0 < tool.timeout <= 10:
            raise ValueError("Tool timeout must be within (0, 10]")
        self._tools[tool.name] = tool

    def schemas(self, context: ToolContext) -> list[dict[str, object]]:
        return [{"name": spec.name, "description": spec.description,
                 "parameters": spec.parameters.model_json_schema()}
                for spec in self._tools.values() if spec.name in context.allowed_tools]

    async def execute(self, name: str, parameters: dict[str, object], context: ToolContext) -> ToolResult:
        start = perf_counter()
        result = ToolResult(request_id=str(uuid4()), tool=name, status="error", items=[])
        parameters_valid = False
        try:
            spec = self._tools.get(name)
            if spec is None:
                result.error_code = "unknown_tool"
            elif name not in context.allowed_tools:
                result.error_code = "permission_denied"
            else:
                args = spec.parameters.model_validate(parameters)
                parameters_valid = True
                if args.service != context.service:
                    result.error_code = "service_scope_denied"
                else:
                    async with asyncio.timeout(spec.timeout):
                        items = await spec.handler(args)
                    # Validate handler output before returning it to the Agent.
                    result = ToolResult(request_id=result.request_id, tool=name,
                                        status="success" if items else "empty", items=items)
        except ValidationError:
            result.error_code = "invalid_tool_output" if parameters_valid else "invalid_parameters"
        except InvalidToolOutput:
            result.error_code = "invalid_tool_output"
        except TimeoutError:
            result.error_code = "tool_timeout"
        except asyncio.CancelledError:
            result.error_code = "cancelled"
            raise
        except Exception:
            result.error_code = "tool_failed"
        finally:
            result.latency_ms = (perf_counter() - start) * 1000
            logger.info("tool_call %s", result.model_dump_json(exclude={"items"}))
        return result
