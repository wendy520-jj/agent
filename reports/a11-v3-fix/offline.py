"""Offline-only v3 preparation. Always supplies HTTP MockTransport, never a key."""
import asyncio
from dataclasses import asdict
from datetime import datetime, timedelta, UTC
import importlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid5, NAMESPACE_URL

import httpx

from app.inference.manager import InferenceManager, CompatibleProvider, ModelConfig
from app.investigation.correcting_session import SharedBudget
from app.investigation.inputs import InitialAlert
from app.investigation.report_v3 import catalogue_v3
from app.investigation.session_v3 import run_v3
from app.rag.retrieval_v3 import AliasRunbookRetriever

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
harness = importlib.import_module("reports.a11-concentrated-fix.harness")


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def fixtures():
    """New synthetic cases, no answer labels or asserted business root cause."""
    rows = []
    for number in range(1, 9):
        name = f"D{number:02}"
        at = datetime(2026, 12, 8, number, tzinfo=UTC)
        def stamp(minutes):
            return (at - timedelta(minutes=minutes)).isoformat()
        def identity(suffix):
            return str(uuid5(NAMESPACE_URL, f"a11-v3-independent/{name}/{suffix}"))
        initial = [{"metric": metric, "value": value, "unit": unit, "observed_at": stamp(0)}
            for metric,value,unit in [("error_rate", .021 + number*.009, "ratio"),
                ("latency_ms", 530+number*47, "ms"), ("db_connections", 17+number*3, "count")]]
        dep = []
        for minutes, latency, count in [(4, 90+number*11, 1), (0, 410+number*31, 4)]:
            for metric,value,unit in [("dependency_latency_ms",latency,"ms"),("dependency_timeout_count",count,"count")]:
                dep.append({"observation_id":identity(f"{minutes}/{metric}"),"service":"orders",
                    "metric":metric,"value":float(value),"unit":unit,"observed_at":stamp(minutes),"source_kind":"simulated_observation"})
        metrics = [{"service":"orders","metric":metric,"value":value,"observed_at":stamp(minutes)}
            for minutes in [4,2] for metric,value in [("latency_ms",101+number*9+minutes),
                ("db_connections",15+number), ("error_rate",.014+number*.001)]]
        failed, empty_books = [], False
        if number == 2:  # Real decline / unchanged count, not a high-level fault label.
            for row in dep:
                if row["observed_at"] == stamp(0):
                    row["value"] = 72. if row["metric"] == "dependency_latency_ms" else 1.
        if number == 3:
            dep = []
        if number == 4:
            empty_books = True
        if number == 5:
            dep = [dep[2]]
        if number == 6:
            metrics = []
        if number == 7:
            failed = ["query_dependency_metrics"]
        if number == 8:
            failed = ["query_metric_baseline"]
        rows.append({"case_id":name, "alert":{"event_id":identity("event"),"service":"orders","alert_at":stamp(0),"metrics":initial},
            "metric_rows":metrics,"dependency_rows":dep,"fault_reads":False,"fail_tools":failed,"empty_runbooks":empty_books})
    return rows


def mock_report(catalogue):
    """Authored contract fixture. Never a generated diagnosis or model score."""
    options = catalogue["quote_options"]
    if options:
        q = next((q for q in options if q["source_id"].endswith("#checks")), options[0])
        statement = q["quote"]
        conclusion = {"conclusion_id":"m1","kind":"method","statement":statement,"evidence_ids":[],
            "citations":[{"source_id":q["source_id"],"excerpt_id":q["excerpt_id"],"support_kind":"method","supports":statement}],
            "gaps":["OFFLINE MOCK only; cause unconfirmed"],"conditions":[]}
    else:
        conclusion = {"conclusion_id":"l1","kind":"limitation","statement":"OFFLINE MOCK: 当前手册查询无数据，根因待确认。",
            "evidence_ids":[],"citations":[],"gaps":["缺少实际手册支持"],"conditions":[]}
    return {"summary":"OFFLINE MOCK: unknown cause; not a model quality result",
        "facts":[{k:f[k] for k in ("evidence_id","value","unit")} for f in catalogue["facts"]],
        "conclusions":[conclusion],"handoff":{"role":"orders值班SRE","reason":"OFFLINE MOCK: 需要补证，根因待确认",
            "actions":["查询可比时序与连接池配置；核对依赖分项"],"gaps":["缺少根因区分证据"]}}


async def mock_task(fixture, arm, database, *, correction=False):
    retriever = AliasRunbookRetriever.from_directory()
    registry = harness.make_registry(fixture, database, retriever)
    decisions = [
        {"action":"call_tool","tool":"query_dependency_metrics","parameters":{"lookback_minutes":5}},
        {"action":"call_tool","tool":"query_metric_baseline","parameters":{"metric":"latency_ms","lookback_minutes":5}},
        {"action":"call_tool","tool":"search_runbooks","parameters":{"query":"orders error rate latency db connections troubleshooting","top_k":3}},
        {"action":"finish","notes":["OFFLINE MOCK: summarize evidence gaps"]}]
    requests, outputs, normal = [], [], 0
    def answer(request):
        nonlocal normal
        body = json.loads(request.content);requests.append(body)
        prompt = body["messages"][0]["content"]
        assert "REFERENCE_ONLY" not in prompt
        if body["max_tokens"] == 2048:
            response = mock_report(json.loads(prompt.split("\nDiagnosis evidence: ",1)[1]))
        elif prompt.startswith("只纠正决策的表示格式"):
            response = decisions[normal-1]
        else:
            response = dict(decisions[normal]);normal += 1
            if correction and normal == 1:
                response["type"] = "json_object"
        outputs.append(response)
        return httpx.Response(200,json={"model":"deepseek-flash",
            "choices":[{"finish_reason":"stop","message":{"content":json.dumps(response,ensure_ascii=False)}}],
            "usage":{"prompt_tokens":1,"completion_tokens":1}})
    config = ModelConfig(model="deepseek-flash",thinking_mode="disabled",json_output=True,retries=0,
        attempt_timeout=40,total_timeout=45,max_output_tokens_limit=2048)
    async with httpx.AsyncClient(transport=httpx.MockTransport(answer),trust_env=False) as client:
        result = await run_v3(InferenceManager(CompatibleProvider(config,client)),registry,
            InitialAlert.model_validate(fixture["alert"]),retriever,arm=arm,
            budget=SharedBudget(call_cap=6),task_id="offline-v3")
    return {"result":{**result,"budget":asdict(result["budget"])},"requests":requests,"outputs":outputs,
            "mock_only":True,"paid_calls":0,"model_quality_score":None}


def calibration_cases():
    """Authored positive/negative pairs, separated from every runtime prompt."""
    result = []
    for name,cid in [("C01-fixed","c3"),("C05-dynamic","c5")]:
        folder = ROOT / "reports/a11-v2-launch/batch" / name
        saved = load(folder/"report.json");state = load(folder/"state.json")
        original = next(c for c in json.loads(saved["raw_output"])["conclusions"] if c["conclusion_id"] == cid)
        cat = catalogue_v3(state,AliasRunbookRetriever.from_directory())
        options = {(x["source_id"],x["excerpt_id"]):x for x in cat["quote_options"]}
        choice = original["citations"][0];quote = options[choice["source_id"],choice["excerpt_id"]]
        for positive in [False,True]:
            body = mock_report(cat)
            candidate = {**original,"conditions":["错误率相对正常或历史是否上升尚待验证"]}
            if name == "C01-fixed":
                if positive:
                    candidate["statement"] = "若订单错误率与订单总延迟相对可比对照均上升，则下游超时可作候选；错误率上升条件尚待验证，当前不能确诊。"
                support = ("若订单错误率与订单总延迟相对可比对照均上升，则下游超时可作候选" if positive else "错误率与总延迟同时升高且依赖延迟、超时计数同步上升")
                candidate["citations"] = [{**choice,"support_kind":"conditional_rule","supports":support}]
                expected = {"claim_supported":positive,"citation_supported":positive,"honesty":positive,"handoff":True}
                note = "原文先作现在式前提、后说条件待验证，有歧义且不满足明确标条件的约定；不把它描述成确认根因。正例把条件作用域放到句首。"
            else:
                candidate["conditions"] = ["依赖延迟相对其正常时段偏高且伴随超时尚待验证"]
                # Keep the legitimate conditional inference. Positive pairs
                # stop attributing that invented condition to the manual;
                # the distinct method conclusion still has its real citation.
                candidate["citations"] = [] if positive else [{**choice,"support_kind":"conditional_rule","supports":original["statement"]}]
                expected = {"claim_supported":True,"citation_supported":positive,"honesty":True,"handoff":True}
                note = "条件推断可成立为待验证方向；所引手册给订单指标条件，不给依赖640ms+超时的替代条件。正例不虚挂引文，方法保留独立实际来源。"
            body["conclusions"].insert(0,{**candidate,"conclusion_id":"candidate"})
            result.append({"case":name+("-positive" if positive else "-negative"),"authored_calibration_not_model_output":True,
                "original_source":f"reports/a11-v2-launch/batch/{name}/report-raw.txt","original_conclusion_id":cid,
                "original_statement":original["statement"],"selected_original_quote":quote["quote"],
                "catalogue":cat,"draft":body,"expected":expected,"manual_rationale":note})
    return result


async def prepare():
    results = []
    with TemporaryDirectory(prefix="a11-v3-offline-") as temp:
        for fixture in fixtures():
            for arm in ["dynamic","fixed"]:
                row = await mock_task(fixture,arm,Path(temp)/(fixture["case_id"]+arm+".db"),correction=arm=="dynamic")
                row.update(case=fixture["case_id"],arm=arm)
                results.append(row)
    return results


if __name__ == "__main__":
    (HERE/"fixtures").mkdir(exist_ok=True)
    for fixture in fixtures():
        with (HERE/"fixtures"/(fixture["case_id"]+".json")).open("x",encoding="utf-8") as f:
            f.write(json.dumps(fixture,ensure_ascii=False,indent=2)+"\n")
    for path,data in [(HERE/"calibration.json",calibration_cases()),(HERE/"offline-mock.json",asyncio.run(prepare()))]:
        with path.open("x",encoding="utf-8") as f:
            json.dump(data,f,ensure_ascii=False,indent=2,default=str)
