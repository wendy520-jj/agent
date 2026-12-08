"""Explicit Mock integration and layout feasibility; no semantic model score."""
import asyncio
from dataclasses import asdict
from decimal import Decimal
import importlib
import json
from pathlib import Path

import httpx

from app.inference.manager import InferenceManager, CompatibleProvider, ModelConfig
from app.investigation.correcting_session import SharedBudget
from app.rag.retrieval_v3 import AliasRunbookRetriever

run = importlib.import_module("reports.a11-report-basis-experiment.run")
historical = importlib.import_module("reports.a11-report-basis-design.validate")


async def prepare():
    before = historical.historical_hashes()
    state = run.load(run.ROOT / "state.json")
    catalogue = run.report.catalogue_v3(state, AliasRunbookRetriever.from_directory())
    assert catalogue == run.load(run.ROOT / "catalogue.json")
    frozen_prompt = (run.ROOT / "prompt.txt").read_text(encoding="utf-8")
    assert frozen_prompt == run.report.prompt(catalogue)
    requests = []
    authored = run.load(run.ROOT / "compact-layout-authored.json")
    def reply(request):
        requests.append(json.loads(request.content))
        return httpx.Response(200, json={"model": "OFFLINE_MOCK_NOT_MODEL_QUALITY",
            "usage": {"prompt_tokens": 10, "completion_tokens": 10},
            "choices": [{"finish_reason": "stop", "message": {"content": authored["compact_raw"]}}]})
    config = ModelConfig(endpoint=run.rec.ENDPOINT, model="deepseek-flash", thinking_mode="disabled", retries=0,
        concurrency=1, attempt_timeout=40, total_timeout=45, json_output=True, max_output_tokens_limit=2048)
    budget = SharedBudget(call_cap=1, cny_cap=Decimal(".15"))
    async with httpx.AsyncClient(transport=httpx.MockTransport(reply), trust_env=False) as client:
        bounded = run.parent.notes.NotesBudgetedManager(InferenceManager(CompatibleProvider(config, client)), budget)
        bounded.reporting = True
        result = await run.report.generate(bounded, state, AliasRunbookRetriever.from_directory(), "OFFLINE_NATIVE_RULE_INTEGRATION")
    assert len(requests) == 1 and requests[0]["messages"][0]["content"] == frozen_prompt
    assert result["checks"]["integrity_passed"] and not result["axes"]["fully_qualified"]
    layouts = []
    for name in ["compact-layout-authored.json", "compact-linked-authored.json"]:
        sample = run.load(run.ROOT / name)
        draft = run.report.Draft.model_validate(sample["draft"])
        size = len(sample["compact_raw"].encode())
        assert len(draft.conclusions) <= 8 and size + 64 <= 2048
        layouts.append({"name": name, "authored_not_model_output": True, "conclusions": len(draft.conclusions),
            "text_utf8_bytes": size, "bytes_plus64_margin": size + 64,
            "exact_provider_tokens_measured": False,
            "scope": "Text-byte conservative BPE bound plus margin, not a provider token measurement or guarantee of future model brevity; length completion still fails without repair."})
    assert before == historical.historical_hashes()
    assert not (run.ROOT / "approval.json").exists() and not (run.ROOT / "one-shot.claim").exists()
    return {"status": "offline_native_integration_passed", "new_real_model_calls": 0, "cost_cny": "0",
        "mock_requests": requests, "mock_result": result, "mock_budget": asdict(budget),
        "mock_usage_not_actual_measurement": True, "layouts": layouts,
        "historical_raw_hashes": before, "historical_scores_unchanged": True,
        "source_prompt_chars": len(frozen_prompt), "source_input_reservation": budget.records[0]["input_upper"],
        "native_method_count": result["checks"]["method_count"], "native_rule_count": result["checks"]["rule_count"],
        "new_schema_fields_beyond_approved_design": [], "model_quality_score": None}


if __name__ == "__main__":
    data = asyncio.run(prepare())
    with (run.ROOT / "offline-results.json").open("x", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False, indent=2, default=str)
    print(json.dumps({k: data[k] for k in ["status", "new_real_model_calls", "source_input_reservation",
        "native_method_count", "native_rule_count", "model_quality_score"]}, indent=2))
