"""Ground local generation in observed facts; never supply diagnostic truths."""
from copy import deepcopy


def report_generation_schema(catalogue, original):
    schema = deepcopy(original)
    facts = [{k: f[k] for k in ("evidence_id", "value", "unit")} for f in catalogue["facts"]]
    schema["$defs"]["ReportFact"] = {"anyOf": [{"const": f} for f in facts]}
    original_conclusion = deepcopy(schema["$defs"]["ReportConclusion"])
    branches = []
    for kind in ["observation", "candidate", "method", "limitation"]:
        branch = deepcopy(original_conclusion)
        properties = branch["properties"]
        properties["kind"] = {"const": kind}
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
        schema["properties"]["conclusions"] = {"type": "array", "prefixItems": [method],
            "items": {"$ref": "#/$defs/ReportConclusion"}, "minItems": 1, "maxItems": 4}
    return schema
