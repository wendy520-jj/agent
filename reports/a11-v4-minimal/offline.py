"""Explicitly derived compatibility/replay artifacts, never historical rescoring."""
import asyncio
from copy import deepcopy
from dataclasses import asdict
import hashlib
import importlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx

from app.inference.manager import CompatibleProvider, InferenceManager, ModelConfig
from app.investigation.correcting_session import SharedBudget
from app.investigation.inputs import InitialAlert
from app.rag.retrieval_v3 import AliasRunbookRetriever

HERE=Path(__file__).resolve().parent
REPO=HERE.parents[1]
OLD=REPO/"reports/a11-v3-launch"
report=importlib.import_module("reports.a11-v4-minimal.report")
session=importlib.import_module("reports.a11-v4-minimal.session")
h=importlib.import_module("reports.a11-concentrated-fix.harness")
prior_mock=importlib.import_module("reports.a11-v3-fix.offline")
manual=importlib.import_module("reports.a11-v3-launch.post-batch.manual_reviews")


def load(p):return json.loads(p.read_text(encoding="utf-8"))


def historical_hashes():
    return {p.relative_to(REPO).as_posix():hashlib.sha256(p.read_bytes()).hexdigest()
        for root in [OLD/"batch",OLD/"post-batch"] for p in sorted(root.rglob('*')) if p.is_file() and '__pycache__' not in p.parts}


def project_legacy(raw):
    """Offline explicit deletion of TWO retired fields only, not runtime repair."""
    body=json.loads(raw);changes=[]
    for i,c in enumerate(body["conclusions"]):
        for j,x in enumerate(c["citations"]):
            for k in ["supports","support_kind"]:
                if k in x:changes.append({"pointer":f"/conclusions/{i}/citations/{j}/{k}","before":x.pop(k),"after":"retired field removed"})
    return body,changes


def compatibility():
    retriever=AliasRunbookRetriever.from_directory();rows=[];defects=[]
    for outcome in load(OLD/"batch/outcomes.json"):
        name=outcome["case"]+"-"+outcome["arm"];p=OLD/"batch"/name/"report.json"
        if not p.exists():
            rows.append({"task":name,"old_status":outcome["failure"],"report_available":False,"note":"No old report; do not invent one."});continue
        original=load(p);body,changes=project_legacy(original["raw_output"])
        derived=json.dumps(body,ensure_ascii=False)
        scored=report.assess_v4(derived,original["catalogue"],retriever)
        assert scored["checks"]["structure_passed"]
        rows.append({"task":name,"original_source":p.relative_to(REPO).as_posix(),"original_raw":original["raw_output"],
            "old_status":outcome["failure"],"report_available":True,"derived_raw":derived,"retired_field_changes":changes,
            "checks":scored["checks"],"axes":scored["axes"],"statements_and_ids_unchanged":True,
            "semantic_reviews_not_migrated":True,"note":"Structural compatibility only; compound old claims may still need split in NEW output. No prior success rate changed."})
        for c in body["conclusions"]:
            for j,cite in enumerate(c["citations"]):
                key=f"{c['conclusion_id']}:{j}";reason=manual.BAD.get((name,key))
                if not reason:continue
                one=deepcopy(body);one["conclusions"]=[deepcopy(c)]
                first=report.assess_v4(json.dumps(one,ensure_ascii=False),original["catalogue"],retriever)
                ids={f"{c['conclusion_id']}:{k}":{"supported":False,"rationale":reason} for k in range(len(c["citations"]))}
                # Five frozen cases each have one citation at their bad claim.
                assert len(ids)==1
                review={"binding_sha256":first["review_binding_sha256"],"reviewer":"Historical negative-label regression, not a new semantic auto-judge",
                    "summary":{"supported":True,"rationale":"Original factual summary retained"},
                    "conclusions":{c["conclusion_id"]:{"supported":True,"rationale":"Original candidate/limitation meaning remains separate from its citation defect"}},"citations":ids}
                negative=report.assess_v4(json.dumps(one,ensure_ascii=False),original["catalogue"],retriever,review)
                assert negative["axes"]["citation_applicability"]=="failed"
                defects.append({"task":name,"citation_id":key,"statement":c["statement"],"reference":cite,
                    "historical_reason":reason,"known_negative_label_preserved":True,"new_citation_status":negative["axes"]["citation_applicability"],
                    "new_overall_status":negative["axes"]["fully_qualified"],"score":negative,
                    "scope":"Authored one-claim regression using prior independent negative verdict, not a model run or automatic semantic classification."})
    assert len(defects)==5
    return {"reports":rows,"five_semantic_defects":defects,"old_scores_unchanged":True,"new_model_calls":0}


def split_example():
    original=load(OLD/"batch/D08-dynamic/report.json");body,_=project_legacy(original["raw_output"])
    old=next(c for c in body["conclusions"] if c["conclusion_id"]=="c6")
    hypothesis={**deepcopy(old),"conclusion_id":"c6.hypothesis","citations":[]}
    limit={"conclusion_id":"c6.limit","kind":"limitation","statement":"缺少依赖调用明细时，不能把下游超时写成已确认原因。",
        "evidence_ids":[],"citations":deepcopy(old["citations"]),"gaps":["缺少依赖调用明细与同请求trace"],"conditions":[]}
    at=body["conclusions"].index(old);body["conclusions"][at:at+1]=[hypothesis,limit]
    # Authored split example, never a replacement for the original answer.
    hypothesis["statement"]="下游超时可作为待验证候选，其持续性与对订单的因果影响尚不能确认。"
    report.AtomicDraft.model_validate(body)
    return {"authored_example_not_model_output":True,"original_claim":old,"derived_example":body,
        "meaning":"Candidate has no pretend handbook rule; citation binds only c6.limit. No repeated statement or supports text.","old_record_not_modified":True}


async def replay_d06(database):
    calls=load(OLD/"batch/D06-dynamic/paid-calls.json")
    requests=[];raw_finish=json.loads(calls[-1]["raw_response"])["choices"][0]["message"]["content"]
    retriever=AliasRunbookRetriever.from_directory()
    fixture=load(REPO/"reports/a11-v3-fix/fixtures/D06.json")
    registry=h.make_registry(fixture,database,retriever)
    def reply(request):
        body=json.loads(request.content);requests.append(body)
        if len(requests)<=len(calls):return httpx.Response(200,json=json.loads(calls[len(requests)-1]["raw_response"]))
        assert body["max_tokens"]==2048 and len(requests)==6
        cat=json.loads(body["messages"][0]["content"].split("\nDiagnosis evidence: ",1)[1])
        authored=prior_mock.mock_report(cat)
        for c in authored["conclusions"]:
            for cite in c["citations"]:
                cite.pop("supports");cite.pop("support_kind")
        return httpx.Response(200,json={"model":"OFFLINE_MOCK_REPORT_NOT_MODEL_QUALITY",
            "usage":{"prompt_tokens":1,"completion_tokens":1},"choices":[{"finish_reason":"stop","message":{"content":json.dumps(authored,ensure_ascii=False)}}]})
    config=ModelConfig(endpoint="https://api.deepseek.com/chat/completions",model="deepseek-flash",thinking_mode="disabled",json_output=True,
        retries=0,concurrency=1,attempt_timeout=40,total_timeout=45,max_output_tokens_limit=2048)
    async with httpx.AsyncClient(transport=httpx.MockTransport(reply),trust_env=False) as client:
        result=await session.run_v4(InferenceManager(CompatibleProvider(config,client)),registry,
            InitialAlert.model_validate(fixture["alert"]),retriever,budget=SharedBudget(call_cap=6),task_id="OFFLINE_REPLAY_NOT_MODEL_GRADE")
    assert result["state"]["status"]=="needs_review" and result["report"]["checks"]["structure_passed"]
    audit=[t for t in result["state"]["trace"] if t.get("event")=="planning_notes_recorded"][-1]
    assert audit["raw_model_output"]==raw_finish and audit["display_shortened"]
    return {"original_five_responses_replayed":True,"authored_mock_report_only":True,"network_calls":0,
        "new_paid_calls":0,"mock_requests":requests,"original_finish_raw":raw_finish,
        "result":{**result,"budget":asdict(result["budget"])},"usage_note":"First five usage values belong to historical requests, not newly measured inference/cost; final report is authored Mock. No new diagnosis score."}


async def prepare():
    before=historical_hashes();result=compatibility()
    with TemporaryDirectory(prefix="a11-v4-compat-") as temp:replay=await replay_d06(Path(temp)/"replay.db")
    assert before==historical_hashes()
    return {"historical_hashes":before,"compatibility":result,"split_example":split_example(),"d06_replay":replay,
        "history_unchanged":True,"paid_calls":0,"no_retrospective_rescoring":True}


if __name__=="__main__":
    result=asyncio.run(prepare())
    with (HERE/"offline-result.json").open("x",encoding="utf-8") as f:json.dump(result,f,ensure_ascii=False,indent=2,default=str)
    print(json.dumps({"structurally_compatible":sum(r["report_available"] for r in result["compatibility"]["reports"]),
        "semantic_defects_retained":len(result["compatibility"]["five_semantic_defects"]),"replay_state":result["d06_replay"]["result"]["state"]["status"],
        "offline_mock_calls":len(result["d06_replay"]["mock_requests"]),"paid_calls":0}))
