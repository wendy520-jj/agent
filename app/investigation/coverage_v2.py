"""Exposure metrics; never infer model-visible states from fixture labels."""

def exposure(state):
    reads = [r for r in state["evidence"] if r["tool"] != "search_runbooks"]
    deps = [r for r in reads if r["tool"] == "query_dependency_metrics"]
    def counters(rows):
        return {status: sum(r["availability"] == status for r in rows)
                for status in ("available", "no_data", "unavailable")}
    times = {row["observed_at"] for r in deps for row in r["items"]}
    metrics = {row["metric"] for r in deps for row in r["items"]}
    return {"general_query_exposures": counters(reads), "dependency_query_exposures": counters(deps),
            "dependency_unqueried": not deps, "dependency_rows": sum(len(r["items"]) for r in deps),
            "dependency_time_points": len(times), "dependency_metrics": sorted(metrics),
            "observation_success_after_failed_read": any(
                r["availability"] == "unavailable" and any(q["availability"] == "available" for q in reads[i+1:])
                for i, r in enumerate(reads)),
            "quality_denominator_retained": True}


def target_exposure(state, specification):
    """Evaluator-only target, called after execution, never used to route tools."""
    triggered = False
    for row in state["evidence"]:
        if row["tool"] != specification["target_tool"] or row["availability"] != specification["target_availability"]:
            continue
        items = row["items"]
        metrics = {r["metric"] for r in items if "metric" in r}
        times = {r["observed_at"] for r in items if "observed_at" in r}
        triggered |= (len(items) >= specification.get("min_rows", 0)
            and len(times) >= specification.get("min_time_points", 0)
            and len(times) <= specification.get("max_time_points", 10000)
            and set(specification.get("required_metrics", [])) <= metrics
            and not (set(specification.get("missing_metrics", [])) & metrics)
            and ("target_error_code" not in specification or row["error_code"] == specification["target_error_code"]))
    return {"target_state_triggered": triggered, "target_state_coverage": "verified" if triggered else "unverified",
            "fallback_observed": exposure(state)["observation_success_after_failed_read"],
            "quality_denominator_retained": True}
