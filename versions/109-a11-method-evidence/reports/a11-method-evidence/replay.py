"""Offline report input experiment. No generation, approval or change to historical scores."""
import asyncio
import importlib
import json
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory

from app.investigation.inputs import tool_evidence
from app.investigation.report_v3 import catalogue_v3
from app.rag.retrieval_v3 import AliasRunbookRetriever
from app.tools.investigation import create_registry
from app.tools.registry import ToolContext

ROOT = Path(__file__).resolve().parent
PREV = ROOT.parent / "a11-report-compact"
report = importlib.import_module("reports.a11-report-compact.report")


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def index():
    return AliasRunbookRetriever.from_directory(ROOT / "runbooks")


async def refresh(original, retriever):
    state = deepcopy(original)
    service = state["initial_alert"]["service"]
    completed = [t for t in state["trace"] if t.get("event") == "tool_completed"]
    context = ToolContext(service=service, allowed_tools=frozenset({"search_runbooks"}))
    with TemporaryDirectory() as tmp:
        registry = create_registry(Path(tmp) / "unused.db", retriever=retriever)
        for i, trace in enumerate(completed):
            req = trace["request"]
            if req["tool"] != "search_runbooks":
                continue
            result = await registry.execute(req["tool"], req["parameters"], context)
            if result.status != "success":
                raise ValueError(result.error_code)
            trace["result"] = result.model_dump(mode="json")
            state["evidence"][i] = tool_evidence(result)
    return catalogue_v3(state, retriever)


def compare(old, new):
    rows = []
    for case in load(ROOT.parents[1] / "app/rag/evaluation_cases.json"):
        def hits(engine):
            return [h["source_id"] for h in engine.search(case["service"], case["query"], 3)]
        def passed(ids):
            return set(case["expected"]).issubset(ids) if case["expected"] else not ids
        a, b = hits(old), hits(new)
        rows.append({**case, "before": a, "after": b, "before_ok": passed(a), "after_ok": passed(b)})
    return rows


async def prepare():
    old, new = AliasRunbookRetriever.from_directory(), index()
    state = load(ROOT.parent / "a11-report-basis-experiment/state.json")
    prior = load(PREV / "catalogue.json")
    if catalogue_v3(state, old) != prior:
        raise ValueError("Prior state does not reproduce the original catalogue")
    current = await refresh(state, new)
    report.source_check(current, new)
    prompt = report.prompt(current)
    upper = len(json.dumps([{"role": "user", "content": prompt}], ensure_ascii=False).encode()) + 16384
    if upper > 65536 or len(prompt) > 16000:
        raise ValueError("Input exceeds the original admission limits")
    return {"scope": "offline retrieval only", "model_calls": 0, "model_score": None,
            "old_sources": [s["source_id"] for s in prior["runbooks"]],
            "new_sources": [s["source_id"] for s in current["runbooks"]],
            "input_upper": upper, "cases": compare(old, new), "catalogue": current}


if __name__ == "__main__":
    print(json.dumps(asyncio.run(prepare()), ensure_ascii=False, indent=2))
