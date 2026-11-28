from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from app.inference.manager import InferenceError, ModelSummary
from app.tools.investigation import READ_TOOLS
from app.tools.registry import ToolContext
from app.rag.retrieval import RunbookRetriever
from dataclasses import asdict


class SummaryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    prompt: str = Field(min_length=1, max_length=16000, pattern=r"\S")
    max_tokens: int = Field(default=256, ge=1, le=1024, strict=True)


class ToolRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    parameters: dict[str, object]


router = APIRouter(prefix="/api/v1", tags=["investigation infrastructure"])


@router.get("/services/{service}/runbooks/{source_id}")
def resolve_runbook(service: str, source_id: str):
    chunk = RunbookRetriever.from_directory().resolve(source_id, service)
    if chunk is None:
        raise HTTPException(status_code=404, detail="Source not found")
    return asdict(chunk)


@router.post("/services/{service}/tools/{name}")
async def execute_tool(service: str, name: str, body: ToolRequest, request: Request):
    context = ToolContext(service=service, allowed_tools=READ_TOOLS)
    result = await request.app.state.tools.execute(name, body.parameters, context)
    status = {"unknown_tool": 404, "permission_denied": 403, "service_scope_denied": 403,
              "invalid_parameters": 422, "invalid_tool_output": 502,
              "tool_timeout": 504, "tool_failed": 502}
    return JSONResponse(result.model_dump(), status_code=status.get(result.error_code, 200))


@router.post("/inference/summary")
async def summarize(body: SummaryRequest, request: Request):
    try:
        return await request.app.state.inference.generate(
            body.prompt, body.max_tokens, output_model=ModelSummary,
        )
    except InferenceError as error:
        status = 504 if error.code in ("total_timeout", "provider_timeout") else 502
        raise HTTPException(status_code=status, detail={"code": error.code, "request_id": error.request_id}) from error
