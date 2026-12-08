"""Saved-failure replay plus authored controls. Never model performance data."""
import asyncio
from copy import deepcopy
from dataclasses import asdict
from decimal import Decimal
import hashlib
import importlib
import json
from pathlib import Path

import httpx

from app.inference.manager import InferenceManager, CompatibleProvider, ModelConfig
from app.investigation.correcting_session import SharedBudget
from app.rag.retrieval_v3 import AliasRunbookRetriever

session = importlib.import_module("reports.a11-report-compact.session")
report = session.report
ROOT = Path(__file__).resolve().parent
REPO = ROOT.parents[1]
native = importlib.import_module("reports.a11-report-basis-experiment.run")
design = importlib.import_module("reports.a11-report-basis-design.validate")


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def historical_hashes():
    result = design.historical_hashes()
    result.update({p.relative_to(REPO).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in (native.ROOT / "live").rglob("*") if p.is_file() and "__pycache__" not in p.parts})
    return result


def authored_layout(linked=False):
    # Only derive layouts from previously labelled HUMAN authored fixtures.
    # This is not a converter exposed by the runtime or a replacement for raw.
    sample = load(native.ROOT / ("compact-linked-authored.json" if linked else "compact-layout-authored.json"))
    body = sample["draft"]
    result = {"conclusions": [], "handoff": {k: body["handoff"][k] for k in ("role", "actions")}}
    for c in body["conclusions"]:
        if c["kind"] == "candidate":
            fields = ("conclusion_id", "kind", "statement", "evidence_ids", "conditions", "basis_ids")
        elif c["kind"] in {"method", "rule"}:
            fields = ("conclusion_id", "kind", "statement", "citations")
        else:
            continue  # only HUMAN layout's redundant status prose; actual directory is retained
        result["conclusions"].append({k: deepcopy(c[k]) for k in fields})
    return result, sample.get("catalogue", load(ROOT / "catalogue.json"))


def config():
    return ModelConfig(endpoint=native.rec.ENDPOINT, model="deepseek-flash", thinking_mode="disabled", retries=0,
        concurrency=1, attempt_timeout=40, total_timeout=45, json_output=True, max_output_tokens_limit=2048)


async def mock_pipeline(answers, *, catalogue=None, clock=None):
    catalogue = catalogue if catalogue is not None else load(ROOT / "catalogue.json")
    requests = []
    def reply(request):
        body = json.loads(request.content)
        requests.append(body)
        value = answers[len(requests) - 1]
        return httpx.Response(200, json={"model": "OFFLINE_REPLAY_OR_AUTHORED_NOT_QUALITY",
            "usage": {"prompt_tokens": 10, "completion_tokens": 10},
            "choices": [{"finish_reason": "stop", "message": {"content": value}}]})
    budget = SharedBudget(call_cap=2, cny_cap=Decimal(".30"))
    async with httpx.AsyncClient(transport=httpx.MockTransport(reply), trust_env=False) as client:
        manager = session.ReportManager(InferenceManager(CompatibleProvider(config(), client)), budget,
            **({"clock": clock} if clock else {}))
        result = await session.run(manager, catalogue, AliasRunbookRetriever.from_directory())
    return {"session": result, "requests": requests, "budget": asdict(budget), "new_real_calls": 0,
        "mock_usage_is_not_measurement": True, "model_quality_score": None}


async def prepare():
    before = historical_hashes()
    raw = (native.ROOT / "live/report/raw.txt").read_text(encoding="utf-8")
    layout, catalogue = authored_layout()
    fixed = json.dumps(layout, ensure_ascii=False, separators=(",", ":"))
    replay = await mock_pipeline([raw, fixed])
    assert replay["session"]["revision_used"] and len(replay["session"]["attempts"]) == 2
    assert replay["session"]["attempts"][0]["raw_output"] == raw
    assert replay["session"]["attempts"][1]["assessment"]["axes"]["fully_qualified"] is False
    assert len(replay["requests"][1]["messages"][0]["content"]) <= 16000
    linked, linked_cat = authored_layout(True)
    good = report.assess(json.dumps(linked, ensure_ascii=False), linked_cat, AliasRunbookRetriever.from_directory())
    bad = deepcopy(linked)
    candidate = next(c for c in bad["conclusions"] if c["kind"] == "candidate")
    candidate["statement"] = "订单错误率和订单总延迟已升高，下游超时是候选。"
    semantic_counter = report.assess(json.dumps(bad, ensure_ascii=False), linked_cat, AliasRunbookRetriever.from_directory())
    assert not semantic_counter["checks"]["issues"] and not semantic_counter["axes"]["fully_qualified"]
    assert before == historical_hashes()
    return {"new_real_calls": 0, "cost_cny": "0", "replay": replay,
        "replay_scope": "Original cfae6c8 answer predates this simplified contract. Replay is negative pipeline/compatibility regression only; second answer is authored, neither is a new model score.",
        "positive_conditional_control": {"authored_not_model_output": True, "draft": linked, "assessment": good,
            "source": "Existing D01-fixed/c4 citation-positive conditional item; historical whole-report score unchanged"},
        "unsupported_present_tense_control": {"authored_not_model_output": True, "draft": bad, "assessment": semantic_counter,
            "manual_expected": "unsupported_orders_trend", "not_program_prediction": True},
        "historical_negative_controls": design.negative_controls(), "historical_raw_hashes": before,
        "model_quality_score": None, "native_freeze_unchanged": native.verify_freeze()}


if __name__ == "__main__":
    result = asyncio.run(prepare())
    with (ROOT / "offline-results.json").open("x", encoding="utf-8") as handle:
        json.dump(result, handle, ensure_ascii=False, indent=2, default=str)
    print(json.dumps({"new_real_calls": 0, "replay_attempts": len(result["replay"]["session"]["attempts"]),
        "new_model_score": None, "historical_negative_controls": len(result["historical_negative_controls"])}, indent=2))
