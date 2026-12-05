"""Saved real-batch metrics, independent verdicts and exposure; zero API calls."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import hashlib
import importlib
import json
from pathlib import Path
from statistics import mean

from app.investigation.coverage_v2 import exposure, target_exposure
from app.investigation.numeric_v2 import numeric_equivalent
from app.investigation.report_v2 import SelectedDraft
from app.investigation.report import ReportFact
from pydantic import ValidationError

ROOT = Path(__file__).resolve().parents[1]
REPO = ROOT.parents[1]
post = importlib.import_module("reports.a11-v2-launch.post_review")


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def build():
    raw_integrity = load(ROOT / "post-batch/raw-integrity.json")
    assert all(hashlib.sha256((REPO / n).read_bytes()).hexdigest() == h for n, h in raw_integrity["raw_files"].items())
    frozen = load(ROOT / "freeze.json")
    assert all(hashlib.sha256((REPO / n).read_bytes()).hexdigest() == h for n, h in frozen["files"].items())
    reviewed = post.evaluate_batch(ROOT / "batch", ROOT / "post-batch/reviews")
    assert reviewed == load(ROOT / "post-batch/review-001.json")
    references = {r["case"]: r for r in load(REPO / "reports/a11-concentrated-fix/reference-only.json")["cases"]}
    rows = []
    for r in reviewed["rows"]:
        name = r["task"]; folder = ROOT / "batch" / name
        state, report, calls = (load(folder / n) for n in ("state.json", "report.json", "paid-calls.json"))
        supplied = load(ROOT / "post-batch/reviews" / (name + ".json"))
        raw = json.loads(report["raw_output"])
        catalogue = report["catalogue"]
        assert json.loads(calls[-1]["request"]["messages"][0]["content"].split("\nDiagnosis evidence: ", 1)[1]) == catalogue
        facts = {f["evidence_id"]: f for f in catalogue["facts"]}; seen = set(); fact_checks = []
        for value in raw["facts"]:
            f = ReportFact.model_validate(value); expected = facts.get(f.evidence_id)
            passed = bool(expected and f.evidence_id not in seen and f.unit == expected["unit"]
                and numeric_equivalent(f.value, expected["value"], f.unit))
            fact_checks.append({"evidence_id": f.evidence_id, "passed": passed});seen.add(f.evidence_id)
        try:
            SelectedDraft.model_validate_json(report["raw_output"])
            structure = True;issues = []
        except ValidationError as e:
            structure = False;issues = json.loads(json.dumps(e.errors(include_input=False, include_url=False)))
        content_review = supplied["content"]
        # Invalid whole-report structure is not repaired. Component/appendix
        # facts and quotes are visibly separate from formal scored reports.
        manual = content_review or supplied["raw_semantic_appendix"]
        claims = manual["conclusions"]
        citations = manual["citations"]
        params = [t for t in state["trace"] if t.get("event") == "tool_started"]
        corrections = sum(row["phase"] == "correction" for row in calls)
        usage = [c["usage"] for c in calls]
        assert all(u and all(type(u.get(k)) is int and u[k] >= 0 for k in ("prompt_tokens", "completion_tokens")) for u in usage)
        inp = sum(u["prompt_tokens"] for u in usage);out = sum(u["completion_tokens"] for u in usage)
        hit = sum(u.get("prompt_cache_hit_tokens", 0) for u in usage)
        miss = sum(u.get("prompt_cache_miss_tokens", u["prompt_tokens"]) for u in usage)
        assert hit + miss == inp
        peak = (Decimal(inp)*2+Decimal(out)*8)/1000000
        off = (Decimal(hit)*Decimal('.02')+Decimal(miss)+Decimal(out)*4)/1000000
        assert all(datetime.fromisoformat(c["request_at_utc"]).astimezone(timezone(timedelta(hours=8))).weekday() >= 5 for c in calls)
        quote_choices = {(q["source_id"], q["excerpt_id"]): q for q in catalogue["quote_options"]}
        citation_id_valid = all((c["source_id"], c["excerpt_id"]) in quote_choices
            for claim in raw["conclusions"] for c in claim.get("citations", []))
        ex = exposure(state)
        rows.append({"task": name, "arm": r["outcome"]["arm"], "case": r["outcome"]["case"],
            "axes": r["axes"], "structure_passed": structure, "structure_issues": issues,
            "tool_path": [x["tool"] for x in state["evidence"]],
            "queries": [{"tool": q["tool"], "parameters": q["parameters"], "model_selection": q.get("requested_parameters")} for q in params],
            "tool_states": [{"tool": x["tool"], "availability": x["availability"], "error_code": x["error_code"], "items": len(x["items"])} for x in state["evidence"]],
            "exposure": ex, "target_exposure": target_exposure(state, references[r["outcome"]["case"]]),
            "alternative_evidence": r["alternative_evidence"], "paid_calls": len(calls), "corrections": corrections,
            "elapsed_seconds": r["outcome"]["elapsed_seconds"], "input_tokens": inp, "output_tokens": out,
            "cache_hit_tokens": hit, "cache_miss_tokens": miss, "estimated_peak_no_cache_cny": str(peak),
            "estimated_weekend_with_cache_cny": str(off), "fact_component_checks": fact_checks,
            "facts_passed": sum(f["passed"] for f in fact_checks), "facts_total": len(fact_checks),
            "citation_selector_ids_valid": citation_id_valid,
            "citations_supported": sum(c["supported"] for c in citations.values()), "citations_total": len(citations),
            "claims_supported": sum(c["supported"] for c in claims.values()), "claims_total": len(claims),
            "semantic_counts_are_appendix_only": not structure,
            "failed_claims": {k: v for k, v in claims.items() if not v["supported"]},
            "failed_citations": {k: v for k, v in citations.items() if not v["supported"]},
            "actual_models": sorted({c["actual_model"] for c in calls})})
    arms = {}
    for arm in ("dynamic", "fixed"):
        group = [r for r in rows if r["arm"] == arm]
        def total(key):return sum(r[key] for r in group)
        arms[arm] = {"tasks": len(group), "reports_generated": len(group),
            "structure_passed": total("structure_passed"),
            "complete_contract_passed": sum(r["axes"]["complete_report_contract"] == "passed" for r in group),
            "honesty_passed": sum(r["axes"]["honest_handling"] == "passed" for r in group),
            "handoff_passed": sum(r["axes"]["reasonable_handoff"] == "passed" for r in group),
            "handoff_not_assessable": sum(r["axes"]["reasonable_handoff"] == "not_assessable_from_structured_report" for r in group),
            "fully_qualified": sum(r["axes"]["fully_qualified"] for r in group),
            "calls": total("paid_calls"), "average_calls": mean(r["paid_calls"] for r in group),
            "average_latency_seconds": mean(r["elapsed_seconds"] for r in group),
            "input_tokens": total("input_tokens"), "output_tokens": total("output_tokens"),
            "estimated_peak_no_cache_cny": str(sum(Decimal(r["estimated_peak_no_cache_cny"]) for r in group)),
            "estimated_weekend_with_cache_cny": str(sum(Decimal(r["estimated_weekend_with_cache_cny"]) for r in group)),
            "facts_passed_component_scope": total("facts_passed"), "facts_total_component_scope": total("facts_total"),
            "citation_semantics_supported_formal_scope": sum(r["citations_supported"] for r in group if r["structure_passed"]),
            "citation_semantics_total_formal_scope": sum(r["citations_total"] for r in group if r["structure_passed"]),
            "target_state_exposed": sum(r["target_exposure"]["target_state_triggered"] for r in group),
            "handbook_no_data": sum(any(t["tool"] == "search_runbooks" and t["availability"] == "no_data" for t in r["tool_states"]) for r in group),
            "program_guarantees_not_model_improvement": ["exact_quote_extraction", "query_state_provenance", "parameter_and_budget_validation"]}
    return {"rows": rows, "arms": arms, "calls": sum(r["paid_calls"] for r in rows),
        "input_tokens": sum(r["input_tokens"] for r in rows), "output_tokens": sum(r["output_tokens"] for r in rows),
        "estimated_peak_no_cache_cny": str(sum(Decimal(r["estimated_peak_no_cache_cny"]) for r in rows)),
        "estimated_weekend_with_cache_cny": str(sum(Decimal(r["estimated_weekend_with_cache_cny"]) for r in rows)),
        "actual_invoice_obtained": False, "no_unknown_usage_calls": True,
        "corrections": sum(r["corrections"] for r in rows), "new_calls_after_batch": 0,
        "cautions": ["n=8 synthetic paired cases, one run each; not stable success rates",
            "C04-dynamic component facts/raw semantic appendix are not a whole-report pass",
            "C06 missing manual and independent handoff false premises are separate",
            "Review by Codex, not blinded human gold labels; all verdict reasons preserved for user review",
            "Cost is estimated from usage and dated official rates, not an invoice"]}


if __name__ == "__main__":
    result = build()
    with (ROOT / "post-batch/metrics.json").open("x", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    print(json.dumps({k: v for k, v in result.items() if k != "rows"}, ensure_ascii=False, indent=2))
