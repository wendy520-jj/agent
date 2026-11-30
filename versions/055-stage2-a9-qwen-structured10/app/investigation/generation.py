"""Ground local generation in observed facts; never supply diagnostic truths."""
from copy import deepcopy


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
        candidate["properties"]["gaps"]["items"] = {"enum": [g for g in gaps if g != "尚未完成根因确认"]}
        schema["properties"]["conclusions"] = {"type": "array", "prefixItems": [method, candidate],
            "items": {"$ref": "#/$defs/ReportConclusion"}, "minItems": 2, "maxItems": 3}
    return schema
