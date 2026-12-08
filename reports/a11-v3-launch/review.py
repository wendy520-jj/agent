"""Finished-batch only, independent dimensions; no clients or inference."""
from collections import Counter
from datetime import datetime
from decimal import Decimal
import importlib
import json
from pathlib import Path

from app.investigation.coverage_v2 import exposure, target_exposure
from app.investigation.report import Verdict
from app.investigation.report_v3 import assess_v3, assess_invalid_raw
from app.rag.retrieval_v3 import AliasRunbookRetriever

ROOT=Path(__file__).resolve().parent
legacy=importlib.import_module("reports.a11-v2-launch.review")


def load(path, default=None):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default


def check_comparisons(catalogue):
    """Independent reference, using exact serialized values and explicit pairs.

    Checks the program's input table, not the model's prose. It never creates
    a verdict about observed health, a cause, or a conditional hypothesis.
    """
    if catalogue is None:
        return {"status":"not_executed","checks":[],"correct":0,"total":0,"issues":[]}
    facts=catalogue["facts"];groups={}
    for f in facts:
        timestamp=f.get("observed_at",f.get("last_observed_at"))
        if timestamp:
            groups.setdefault((f["metric"],f["unit"]),[]).append((datetime.fromisoformat(timestamp),f))
    expected={}
    for (metric,unit),values in groups.items():
        values.sort(key=lambda x:(x[0],x[1]["evidence_id"]))
        for i in range(1,len(values)):
            at,after=values[i];bt,before=values[i-1]
            if at<=bt:continue
            a,b=Decimal(str(after["value"])),Decimal(str(before["value"]))
            expected[before["evidence_id"],after["evidence_id"]]={"metric":metric,"unit":unit,
                "relation":"higher" if a>b else "lower" if a<b else "equal",
                "contains_unverified_reference":before["kind"]=="reference" or after["kind"]=="reference"}
    actual={};issues=[]
    for value in catalogue.get("comparison_options",[]):
        key=value.get("before_id"),value.get("after_id")
        if key in actual:issues.append({"pair":key,"error":"duplicate_pair"})
        actual[key]=value
    checks=[]
    for pair in sorted(set(expected)|set(actual)):
        wanted,seen=expected.get(pair),actual.get(pair)
        passed=bool(wanted and seen and all(seen.get(k)==v for k,v in wanted.items())
            and seen.get("scope")=="relative_numeric_only"
            and seen.get("proves_health_or_root_cause") is False and seen.get("proves_sustained_trend") is False)
        checks.append({"before_id":pair[0],"after_id":pair[1],"passed":passed,"expected":wanted,"actual":seen})
    passed=all(c["passed"] for c in checks) and not issues
    return {"status":"passed" if checks and passed else "failed" if not passed else "no_eligible_pairs",
        "correct":sum(c["passed"] for c in checks),"total":len(checks),"checks":checks,"issues":issues,
        "scope":"program-only; zero eligible pairs is not 100% model accuracy"}


def evidence_use_vote(bound, binding):
    if not bound or bound.get("binding_sha256")!=binding or not isinstance(bound.get("reviewer"),str) or not bound["reviewer"].strip():
        return {"status":"pending_review","verdict":None}
    try:
        v=Verdict.model_validate(bound["evidence_use"])
        return {"status":"passed" if v.supported else "failed","verdict":v.model_dump()}
    except (ValueError,KeyError):
        return {"status":"pending_review","verdict":None}


def assess_task(report,state,calls,bound=None):
    comparison=check_comparisons(report.get("catalogue"))
    raw=report.get("raw_output")
    if not raw:
        return {"program_comparison_correctness":comparison,"model_evidence_use":{"status":"not_assessable_no_report"},
            "axes":{k:"not_assessable_no_report" for k in ["complete_report_contract","citation_applicability","honest_handling","reasonable_handoff"]},
            "fully_qualified":False,"per_conclusion_reviews":None,"per_citation_reviews":None}
    try:
        scored=assess_v3(raw,report["catalogue"],AliasRunbookRetriever.from_directory(),bound)
        binding=scored["review_binding_sha256"]
        result={"axes":scored["axes"],"fully_qualified":scored["axes"]["fully_qualified"],
            "checks":scored["checks"],"per_conclusion_reviews":scored["per_conclusion_reviews"],
            "per_citation_reviews":scored["per_citation_reviews"],"review_binding_sha256":binding}
    except (ValueError,KeyError) as error:
        result=assess_invalid_raw(raw,report.get("catalogue"),bound)
        binding=result["raw_review_binding_sha256"]
        result.update(fully_qualified=False,validation_error=type(error).__name__,
            per_conclusion_reviews=None,per_citation_reviews=None)
    result.update(program_comparison_correctness=comparison,model_evidence_use=evidence_use_vote(bound,binding))
    return result


def evaluate_batch(batch,reviews=None):
    if not (batch/"finished.json").exists():raise ValueError("No semantic analysis before batch completion")
    outcomes=load(batch/"outcomes.json",[])
    expected={(f"D{i:02}",arm) for i in range(1,9) for arm in ["dynamic","fixed"]}
    if len(outcomes)!=16 or {(r["case"],r["arm"]) for r in outcomes}!=expected:
        raise ValueError("Retain all16 original tasks, including skipped/failed")
    references={r["case"]:r for r in load(ROOT/"CASES-reference-only.json")["cases"]}
    rows=[]
    for outcome in outcomes:
        name=outcome["case"]+"-"+outcome["arm"];folder=batch/name
        state=load(folder/"state.json",{"evidence":[],"trace":[],"initial_alert":{}})
        report=load(folder/"report.json",{});calls=load(folder/"paid-calls.json",[])
        bound=load(reviews/(name+".json"),{}) if reviews else None
        assessed=assess_task(report,state,calls,bound)
        if outcome["status"]=="skipped":
            assessed["axes"]={k:"not_executed" for k in assessed["axes"]}
            assessed["model_evidence_use"]={"status":"not_executed"}
        rows.append({"task":name,"outcome":outcome,**assessed,"general_and_dependency_exposure":exposure(state),
            "target_exposure":target_exposure(state,references[outcome["case"]]),
            "alternative_evidence":legacy.observed_alternative(state,outcome["arm"],calls),
            "paid_attempt_records":len(calls),"quality_denominator_retained":True,
            "expected_resource_limit":"empty_handbook_adapter" if outcome["case"]=="D04" else None,
            "resource_limit_observed":outcome["case"]=="D04" and any(e["tool"]=="search_runbooks" and e["availability"]=="no_data" for e in state["evidence"])})
    def status(row,dimension):
        if dimension=="program_comparison_correctness":return row[dimension]["status"]
        if dimension=="model_evidence_use":return row[dimension]["status"]
        return row["axes"].get(dimension,"pending_review")
    dimensions=["program_comparison_correctness","model_evidence_use","citation_applicability","honest_handling","reasonable_handoff"]
    return {"total_tasks":16,"new_model_calls":0,"rows":rows,
        "arms":{arm:{axis:dict(Counter(status(r,axis) for r in rows if r["outcome"]["arm"]==arm)) for axis in dimensions}
            for arm in ["dynamic","fixed"]},
        "interpretation":"Program comparisons are not model competence; untriggered states stay unverified. Raw appendices do not repair structure. All16 denominators retained; no causal v2-improvement claim."}
