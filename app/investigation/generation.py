"""Ground local generation in observed facts; never supply diagnostic truths."""
from copy import deepcopy
import re


def report_generation_schema(catalogue, original):
    schema = deepcopy(original)
    facts = [{k: f[k] for k in ("evidence_id", "value", "unit")} for f in catalogue["facts"]]
    schema["$defs"]["ReportFact"] = {"anyOf": [{"const": f} for f in facts]}
    original_conclusion = deepcopy(schema["$defs"]["ReportConclusion"])
    observed = {f["metric"] for f in catalogue["facts"]}
    gaps = ["尚未完成根因确认", "尚缺调用链或错误日志等根因确认证据"]
    gaps += ["尚缺" + metric + "观测" for metric in ["dependency_latency_ms", "dependency_timeout_count"] if metric not in observed]
    if not catalogue["runbooks"]:
        gaps.append("尚缺手册方法支持")
    branches = []
    for kind in ["observation", "candidate", "method", "limitation"]:
        branch = deepcopy(original_conclusion)
        properties = branch["properties"]
        properties["kind"] = {"const": kind}
        properties["conclusion_id"] = {"const": kind}
        properties["gaps"]["items"] = {"enum": gaps}
        properties["evidence_ids"]["items"] = {"enum": [f["evidence_id"] for f in facts]}
        branch["required"] = list(properties)
        if kind in {"observation", "candidate"}:
            properties["evidence_ids"]["minItems"] = 1
        if kind in {"candidate", "limitation"}:
            properties["gaps"]["minItems"] = 1
        if not catalogue["runbooks"]:
            properties["citations"]["maxItems"] = 0
        branches.append(branch)
    if catalogue["runbooks"]:
        schema["$defs"]["Citation"]["properties"]["source_id"] = {"enum": [r["source_id"] for r in catalogue["runbooks"]]}
    schema["$defs"]["ReportConclusion"] = {"anyOf": branches}
    if catalogue["runbooks"]:
        method = deepcopy(branches[2])
        method["properties"]["citations"]["minItems"] = 1
        candidate = deepcopy(branches[1])
        candidate["properties"]["statement"]["pattern"] = "^(可能存在|疑似存在).{1,150}$"
        candidate["properties"]["gaps"]["items"] = {"enum": [g for g in gaps if g != "尚未完成根因确认"]}
        signal_ids = [r["source_id"] for r in catalogue["runbooks"] if r["source_id"].endswith("#signals")]
        if signal_ids:
            citation = deepcopy(schema["$defs"]["Citation"])
            citation["properties"]["source_id"] = {"enum": signal_ids}
            candidate["properties"]["citations"]["items"] = citation
            candidate["properties"]["citations"]["minItems"] = 1
        for slot, sources in [(method, catalogue["runbooks"]), (candidate,
                [r for r in catalogue["runbooks"] if not signal_ids or r["source_id"] in signal_ids])]:
            pairs = [{"const": {"source_id": r["source_id"], "quote": r["text"][:1000].rstrip()}} for r in sources]
            slot["properties"]["citations"]["items"] = {"anyOf": pairs}
            slot["properties"]["citations"]["minItems"] = 1
            slot["properties"]["citations"]["maxItems"] = 1
        schema["properties"]["conclusions"] = {"type": "array", "prefixItems": [method, candidate],
            "minItems": 2, "maxItems": 2}
    return schema


def generation_contract_issues(body, schema):
    """Check our finite local slots, not an implementation of JSON Schema."""
    issues = []
    prefix = schema["properties"]["conclusions"].get("prefixItems", [])
    if prefix:
        if len(body["conclusions"]) != len(prefix):
            issues.append("conclusion_slot_count_mismatch")
        for index, expected in enumerate(prefix):
            if index < len(body["conclusions"]) and body["conclusions"][index]["kind"] != expected["properties"]["kind"]["const"]:
                issues.append(f"conclusion_role_mismatch:{index}")
    allowed_facts = [option["const"] for option in schema["$defs"]["ReportFact"]["anyOf"]]
    for index, fact in enumerate(body["facts"]):
        if fact not in allowed_facts:
            issues.append(f"fact_slot_mismatch:{index}")
    branches = schema["$defs"]["ReportConclusion"]["anyOf"]
    for index, conclusion in enumerate(body["conclusions"]):
        branch = next(b for b in branches if b["properties"]["kind"]["const"] == conclusion["kind"])
        allowed_gaps = branch["properties"]["gaps"]["items"]["enum"]
        if prefix and index < len(prefix):
            allowed_gaps = prefix[index]["properties"]["gaps"]["items"]["enum"]
            properties = prefix[index]["properties"]
            expected_id = properties["conclusion_id"].get("const")
            if expected_id and conclusion["conclusion_id"] != expected_id:
                issues.append(f"conclusion_id_mismatch:{index}")
            pattern = properties["statement"].get("pattern")
            if pattern and not re.fullmatch(pattern, conclusion["statement"]):
                issues.append(f"candidate_statement_mismatch:{index}")
            citation_schema = properties["citations"].get("items", {})
            citation_rule = properties["citations"]
            if not citation_rule.get("minItems", 0) <= len(conclusion["citations"]) <= citation_rule.get("maxItems", 2):
                issues.append(f"citation_count_mismatch:{index}")
            pairs = [option["const"] for option in citation_schema.get("anyOf", []) if "const" in option]
            if pairs and any(c not in pairs for c in conclusion["citations"]):
                issues.append(f"citation_slot_mismatch:{index}")
            allowed_sources = citation_schema.get("properties", {}).get("source_id", {}).get("enum")
            if allowed_sources and any(c["source_id"] not in allowed_sources for c in conclusion["citations"]):
                issues.append(f"candidate_source_mismatch:{index}")
        if any(gap not in allowed_gaps for gap in conclusion["gaps"]):
            issues.append(f"gap_slot_mismatch:{index}")
    return issues
