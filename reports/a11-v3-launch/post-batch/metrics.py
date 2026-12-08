"""Read saved finished batch; no models, no field repair, no historical rewrite."""
from collections import Counter
from decimal import Decimal
import hashlib
import importlib
import json
from pathlib import Path
from statistics import mean

from app.investigation.numeric_v2 import numeric_equivalent
from app.investigation.report import ReportFact
from app.rag.retrieval import RunbookRetriever
from app.rag.retrieval_v3 import AliasRunbookRetriever

ROOT=Path(__file__).resolve().parents[1]
REPO=ROOT.parents[1]
review=importlib.import_module("reports.a11-v3-launch.review")


def load(path,default=None):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default


def build():
    proof=load(ROOT/"post-batch/raw-integrity.json")
    assert all(hashlib.sha256((REPO/p).read_bytes()).hexdigest()==v for p,v in proof["raw_files"].items())
    graded=review.evaluate_batch(ROOT/"batch",ROOT/"post-batch/reviews")
    assert graded==load(ROOT/"post-batch/review-001.json")
    rows=[];phases=Counter();legacy=RunbookRetriever.from_directory();alias=AliasRunbookRetriever.from_directory()
    for g in graded["rows"]:
        name=g["task"];folder=ROOT/"batch"/name
        report=load(folder/"report.json",{});state=load(folder/"state.json",{});calls=load(folder/"paid-calls.json",[])
        votes=load(ROOT/"post-batch/reviews"/(name+".json"))
        raw=json.loads(report["raw_output"]) if report.get("raw_output") else None
        fact_checks=[];quote_checks=[];claim_reviews={};cite_reviews={}
        if raw:
            cat=report["catalogue"];facts={f["evidence_id"]:f for f in cat["facts"]};seen=set()
            request=next(c for c in calls if c["phase"]=="report")
            actual=json.loads(request["request"]["messages"][0]["content"].split("\nDiagnosis evidence: ",1)[1])
            assert actual==cat
            for f in raw["facts"]:
                parsed=ReportFact.model_validate(f);expected=facts.get(parsed.evidence_id)
                ok=bool(expected and parsed.evidence_id not in seen and parsed.unit==expected["unit"] and numeric_equivalent(parsed.value,expected["value"],parsed.unit))
                fact_checks.append({"evidence_id":parsed.evidence_id,"passed":ok,"actual":parsed.value,"expected":expected["value"] if expected else None,"unit":parsed.unit})
                seen.add(parsed.evidence_id)
            appendix=votes.get("raw_semantic_appendix",votes)
            claim_reviews=appendix["conclusions"];cite_reviews=appendix["citations"]
            opts={(q["source_id"],q["excerpt_id"]):q for q in cat["quote_options"]}
            for c in raw["conclusions"]:
                for i,x in enumerate(c["citations"]):
                    q=opts.get((x["source_id"],x["excerpt_id"]))
                    quote_checks.append({"citation_id":f"{c['conclusion_id']}:{i}","source_id":x["source_id"],
                        "id_valid":q is not None,"supports":x["supports"],"statement":c["statement"],
                        "supports_is_statement_substring":x["supports"] in c["statement"],"actual_quote":q["quote"] if q else None,
                        "support_kind":x["support_kind"],"raw_semantic_verdict":cite_reviews[f"{c['conclusion_id']}:{i}"]})
        history=[t for t in state.get("trace",[]) if t.get("event")=="tool_started"]
        search=next((x for x in history if x["tool"]=="search_runbooks"),None)
        retrieval=None
        if search:
            q=search["parameters"];retrieval={"original_query":q["query"],"legacy_ids":[h["source_id"] for h in legacy.search(q["service"],q["query"],q["top_k"])],
                "alias_ids":[h["source_id"] for h in alias.search(q["service"],q["query"],q["top_k"])],
                "observed":next(e["availability"] for e in state["evidence"] if e["tool"]=="search_runbooks"),
                "scope":"Offline query replay; D04 handler forces empty regardless of corpus hits. No LLM/cause-improvement claim."}
        for c in calls:
            phases[c["phase"]]+=1
            assert c["response_status"]==200 and c["actual_model"]=="deepseek-flash"
            assert json.loads(c["raw_response"])["choices"][0]["finish_reason"]=="stop"
            assert c["request"]["thinking"]=={"type":"disabled"}
        usage=[c["usage"] for c in calls]
        inp=sum(u["prompt_tokens"] for u in usage);out=sum(u["completion_tokens"] for u in usage)
        hit=sum(u.get("prompt_cache_hit_tokens",0) for u in usage);miss=sum(u.get("prompt_cache_miss_tokens",u["prompt_tokens"]) for u in usage)
        assert hit+miss==inp
        budget=load(folder/"budget.json")
        assert all(r["model_call"]["attempts"]==1 for r in budget["records"])
        notes=[]
        for c in calls:
            if c["phase"]=="planning":
                try:
                    answer=json.loads(json.loads(c["raw_response"])["choices"][0]["message"]["content"])
                    if answer.get("action")=="finish":notes.append({"lengths":[len(s) for s in answer.get("notes",[])],"raw":answer})
                except (ValueError,KeyError):pass
        rows.append({"task":name,"arm":g["outcome"]["arm"],"outcome":g["outcome"],"axes":g["axes"],
            "report_generated":raw is not None,"structure_passed":bool(report.get("checks")),
            "structure_issues":report.get("structure_issues",[]),"report_error":report.get("error_code"),
            "program_comparison":g["program_comparison_correctness"],"model_evidence_use":g["model_evidence_use"],
            "raw_component_axes":g.get("raw_component_axes"),"facts":fact_checks,"quotes":quote_checks,
            "claims":claim_reviews,"raw_citation_reviews":cite_reviews,"raw_semantics_are_appendix_only":bool(raw and not report.get("checks")),
            "target_exposure":g["target_exposure"],"alternative_evidence":g["alternative_evidence"],
            "tool_path":[e["tool"] for e in state.get("evidence",[])],"tool_states":[{"tool":e["tool"],"availability":e["availability"],"error_code":e["error_code"],"items":len(e["items"])} for e in state.get("evidence",[])],
            "tool_queries":history,"retrieval_replay":retrieval,"finish_notes":notes,
            "calls":len(calls),"input_tokens":inp,"output_tokens":out,"cache_hit_tokens":hit,"cache_miss_tokens":miss,
            "estimated_peak_no_cache_cny":str((Decimal(inp)*2+Decimal(out)*8)/1000000),
            "estimated_peak_cache_aware_cny":str((Decimal(hit)*Decimal('.04')+Decimal(miss)*2+Decimal(out)*8)/1000000),
            "elapsed_seconds":g["outcome"].get("elapsed_seconds")})
    arms={}
    for arm in ["dynamic","fixed"]:
        group=[r for r in rows if r["arm"]==arm]
        arms[arm]={"tasks":8,"reports_generated":sum(r["report_generated"] for r in group),"structure_passed":sum(r["structure_passed"] for r in group),
            "fully_qualified":sum(g["fully_qualified"] for g in graded["rows"] if g["outcome"]["arm"]==arm),
            "program_correct":sum(r["program_comparison"]["correct"] for r in group),"program_total":sum(r["program_comparison"]["total"] for r in group),
            "facts_correct_component_scope":sum(f["passed"] for r in group for f in r["facts"]),"facts_total_component_scope":sum(len(r["facts"]) for r in group),
            "raw_citations_supported_appendix_scope":sum(v["supported"] for r in group for v in r["raw_citation_reviews"].values()),
            "raw_citations_total_appendix_scope":sum(len(r["raw_citation_reviews"]) for r in group),
            "calls":sum(r["calls"] for r in group),"input_tokens":sum(r["input_tokens"] for r in group),"output_tokens":sum(r["output_tokens"] for r in group),
            "average_latency_seconds":mean(r["elapsed_seconds"] for r in group),
            "estimated_peak_no_cache_cny":str(sum(Decimal(r["estimated_peak_no_cache_cny"]) for r in group)),
            "estimated_peak_cache_aware_cny":str(sum(Decimal(r["estimated_peak_cache_aware_cny"]) for r in group)),
            "dimension_statuses":graded["arms"][arm]}
    return {"rows":rows,"arms":arms,"model_call_phases":dict(phases),"calls":sum(r["calls"] for r in rows),
        "input_tokens":sum(r["input_tokens"] for r in rows),"output_tokens":sum(r["output_tokens"] for r in rows),
        "estimated_peak_no_cache_cny":str(sum(Decimal(r["estimated_peak_no_cache_cny"]) for r in rows)),
        "estimated_peak_cache_aware_cny":str(sum(Decimal(r["estimated_peak_cache_aware_cny"]) for r in rows)),
        "reserved_cny":load(ROOT/"batch/global-budget.json")["reserved_cny"],"actual_invoice_obtained":False,
        "all16_target_states_exposed":all(r["target_exposure"]["target_state_triggered"] for r in rows),
        "new_calls_after_batch":0,"grade_scope":"Codex independent post-batch review, not blinded gold/user final acceptance. Raw appendix meanings do not bypass the original substring rule."}


if __name__=="__main__":
    result=build()
    with (ROOT/"post-batch/metrics.json").open("x",encoding="utf-8") as f:json.dump(result,f,ensure_ascii=False,indent=2)
    print(json.dumps({k:v for k,v in result.items() if k not in ['rows','arms']},ensure_ascii=False,indent=2))
    print(json.dumps(result["arms"],ensure_ascii=False,indent=2))
