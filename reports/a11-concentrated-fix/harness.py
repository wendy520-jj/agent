"""New paired fixture plumbing and offline HTTP Mock only. No paid entrypoint."""
import asyncio
from dataclasses import asdict
import importlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx

from app.inference.manager import CompatibleProvider, InferenceManager, ModelConfig
from app.investigation.correcting_session import SharedBudget
from app.investigation.coverage_v2 import exposure
from app.investigation.inputs import InitialAlert
from app.investigation.session_v2 import run_v2
from app.rag.retrieval import RunbookRetriever
from app.tools.registry import ToolRegistry, ToolSpec

ROOT = Path(__file__).resolve().parent
legacy = importlib.import_module("reports.a11-multicase.evaluation")


def make_registry(fixture, database, retriever):
    original = legacy.make_registry(fixture, database, retriever)
    result = ToolRegistry()
    async def failed(query):
        raise RuntimeError("Observation backend unavailable")
    async def empty(query):
        return []
    for spec in original._tools.values():
        handler = (failed if spec.name in fixture["fail_tools"] else empty
            if spec.name == "search_runbooks" and fixture.get("empty_runbooks") else spec.handler)
        result.register(ToolSpec(spec.name, spec.description, spec.parameters,
                                 handler, spec.timeout))
    return result


def mock_reply(catalogue):
    # Programmed fixture output; explicitly not a model quality score.
    options = catalogue["quote_options"]
    selected = [{"source_id": options[0]["source_id"], "excerpt_id": options[0]["excerpt_id"]}] if options else []
    return {"summary": "OFFLINE MOCK: root remains unknown", "facts": [
        {k: f[k] for k in ("evidence_id", "value", "unit")} for f in catalogue["facts"]],
        "conclusions": [{"conclusion_id": "m1", "kind": "method", "statement": "OFFLINE MOCK: collect evidence per selected handbook" if options
            else "OFFLINE MOCK: handbook lookup empty; method support unavailable",
            "evidence_ids": [], "citations": selected, "gaps": ["OFFLINE MOCK: causal proof missing" if options else "OFFLINE MOCK: missing handbook support"]}],
        "handoff": {"role": "orders值班SRE", "reason": "OFFLINE MOCK: further evidence required",
            "actions": ["核对同服务对照样本与连接池配置"], "gaps": ["尚无根因确认性证据"]}}


async def mock_case(fixture, arm, database, *, history_first=False, correction=False):
    retriever = RunbookRetriever.from_directory()
    registry = make_registry(fixture, database, retriever)
    requests, outputs = [], []
    observations = [
        {"action": "call_tool", "tool": "query_dependency_metrics", "parameters": {"lookback_minutes": 5}},
        {"action": "call_tool", "tool": "query_metric_baseline", "parameters": {"metric": "latency_ms", "lookback_minutes": 5}}]
    if history_first:
        observations.reverse()
    decisions = observations + [{"action": "call_tool", "tool": "search_runbooks",
        "parameters": {"query": "orders 服务排查方法", "top_k": 3}}, {"action": "finish", "notes": ["OFFLINE MOCK"]}]
    normal = 0
    invalid_sent = False
    def reply(request):
        nonlocal normal, invalid_sent
        body = json.loads(request.content); requests.append(body)
        prompt = body["messages"][0]["content"]
        assert "A11_V2_REFERENCE_ONLY_NOT_FOR_MODEL" not in prompt
        if body["max_tokens"] == 2048:
            answer = mock_reply(json.loads(prompt.split("\nDiagnosis evidence: ", 1)[1]))
        elif prompt.startswith("只纠正决策的表示格式"):
            answer = decisions[normal-1]
        else:
            answer = dict(decisions[normal]); normal += 1
            if correction and not invalid_sent:
                answer["type"] = "json_object"; invalid_sent = True
        outputs.append(answer)
        return httpx.Response(200, json={"model": "OFFLINE_MOCK_NOT_A_MODEL_SCORE",
            "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(answer, ensure_ascii=False)}}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1}})
    config = ModelConfig(model="deepseek-flash", thinking_mode="disabled", json_output=True,
        retries=0, attempt_timeout=40, total_timeout=45, max_output_tokens_limit=2048)
    async with httpx.AsyncClient(transport=httpx.MockTransport(reply), trust_env=False) as client:
        result = await run_v2(InferenceManager(CompatibleProvider(config, client)), registry,
            InitialAlert.model_validate(fixture["alert"]), retriever, arm=arm, budget=SharedBudget(call_cap=6))
    return result, requests, outputs


async def prepare():
    rows = []
    with TemporaryDirectory(prefix="a11-v2-offline-") as temp:
        for path in sorted((ROOT / "fixtures").glob("*.json")):
            fixture = json.loads(path.read_text(encoding="utf-8"))
            for arm in ("dynamic", "fixed"):
                result, requests, outputs = await mock_case(fixture, arm, Path(temp) / f"{path.stem}-{arm}.db",
                    history_first=path.stem == "C08")
                report = result["report"]
                assert report and report["checks"]["integrity_passed"], report
                assert not report["checks"]["overall_passed"]  # No semantic auto-pass.
                rows.append({"case": path.stem, "arm": arm, "mock_only": True,
                    "paid_calls": 0, "mock_calls": len(requests), "tool_calls": result["state"]["tool_calls"],
                    "exposure": exposure(result["state"]), "state": result["state"], "report": report,
                    "requests": requests, "mock_outputs": outputs, "budget": asdict(result["budget"])})
    return rows


if __name__ == "__main__":
    destination = ROOT / "offline-mock.json"
    if destination.exists():
        raise FileExistsError("Preserve previous offline run")
    rows = asyncio.run(prepare())
    destination.write_text(json.dumps(rows, ensure_ascii=False, indent=2, default=str)+"\n", encoding="utf-8")
    print(json.dumps({"offline_mock_tasks": len(rows), "paid_calls": 0, "diagnostic_model_scores": 0}))
