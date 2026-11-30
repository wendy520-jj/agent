"""Controlled offline policies; not LLM diagnosis experiments or human review."""

import json

from app.investigation.graph_demo import mock_decision


def mock_draft(catalogue: dict) -> dict:
    facts = [{key: fact[key] for key in ("evidence_id", "value", "unit")} for fact in catalogue["facts"][:12]]
    claims = []
    if facts:
        claims.append({"conclusion_id": "F1", "kind": "observation", "statement": "下列数值按观测来源记录，具体取值见facts。",
                       "evidence_ids": [f["evidence_id"] for f in facts], "gaps": []})
    sources = catalogue["runbooks"]
    if sources:
        source = next((s for s in sources if s["source_id"].endswith("#checks")), sources[0])
        quote = source["text"].split("。", 1)[0] + "。"
        claims.append({"conclusion_id": "M1", "kind": "method", "statement": quote,
                       "citations": [{"source_id": source["source_id"], "quote": quote}], "gaps": []})
    else:
        claims.append({"conclusion_id": "M1", "kind": "method", "statement": "排查方法依据仍待补充。",
                       "gaps": ["检索没有返回支持排查方法的手册。"]})
    missing = [r["tool"] + "未返回可用观测。" for r in catalogue["tool_outcomes"] if r["availability"] != "available"]
    claims.append({"conclusion_id": "L1", "kind": "limitation", "statement": "根因尚未确认，历史参考不能直接证明健康。",
                   "gaps": missing[:4] + ["仍需验证观测与故障之间的因果关联。"]})
    return {"summary": "调查事实与方法依据已整理，根因未确认，待独立人工复核。", "facts": facts, "conclusions": claims}


def report_mode_reply(prompt: str) -> dict:
    if "\nDiagnosis evidence: " in prompt:
        return mock_draft(json.loads(prompt.rsplit("\nDiagnosis evidence: ", 1)[1]))
    # This explicit mock variant obtains method evidence before finishing.
    # Routing is still based only on visible query results, not case labels.
    results = []
    if "Tool results: " in prompt:
        results = json.loads(prompt.split("Tool results: ", 1)[1].split("\n", 1)[0])
    if len(results) >= 2 and not any(r["tool"] == "search_runbooks" for r in results):
        return {"action": "call_tool", "tool": "search_runbooks", "parameters": {"query": "服务告警 错误率 延迟 排查"}}
    return mock_decision(prompt)
