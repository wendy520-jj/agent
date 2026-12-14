"""Paired evaluation of the graph and report stage, outside the Worker lease."""
import asyncio
import hashlib
import importlib.util
import json
import sys
from dataclasses import asdict
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
from types import SimpleNamespace

import httpx
from aiops_evidence.worker import EvidenceGraph, EvidenceWorker
from app.inference.manager import InferenceManager, CompatibleProvider, ModelConfig
from app.investigation.correcting_session import SharedBudget
from app.investigation.graph import GraphLimits, InvestigationContext
from app.investigation.hybrid import handoff
from app.investigation.inputs import InitialAlert
from app.investigation.report_v3 import catalogue_v3
from app.investigation.session_v2 import BudgetedManagerV2
from app.rag.retrieval_v3 import AliasRunbookRetriever
from app.worker import InvestigationTaskError

ROOT = Path(__file__).resolve().parent
BASE = ROOT.parents[1]
BOOKS = BASE / "reports/a11-method-evidence/runbooks"
legacy = importlib.import_module("reports.a11-v2-launch.run")
spec = importlib.util.spec_from_file_location("_paired_recorder", legacy.rec.__file__)
rec = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rec)
rec.MAX_CALLS = 96
rec.MAX_CNY = Decimal(8)
save, load = legacy.save, legacy.load
DEP = "query_dependency_metrics"
POLICY = [(DEP, {"lookback_minutes":5}), ("query_metric_baseline", {"metric":"latency_ms","lookback_minutes":5}),
          ("search_runbooks", {"query":"orders 服务排查方法","top_k":3})]


def fingerprint():
    paths = [*ROOT.glob("*.py"), ROOT/"PLAN.md", ROOT/"manifest.json", *BOOKS.glob("*.md"),
             *BASE.glob("app/**/*.py"), *BASE.glob("aiops_evidence/*.py"), Path(legacy.__file__),
             Path(legacy.rec.__file__), Path(legacy.fixtures.__file__), Path(legacy.fixtures.legacy.__file__)]
    for name, expected in load(ROOT/"manifest.json").items():
        if hashlib.sha256((ROOT/name).read_bytes()).hexdigest() != expected:
            raise ValueError("Fixture changed")
    entries = {p.relative_to(BASE).as_posix():hashlib.sha256(p.read_bytes().replace(b"\r\n",b"\n")).hexdigest()
               for p in sorted(paths)}
    return hashlib.sha256(json.dumps(entries,sort_keys=True).encode()).hexdigest()


class Recorder(rec.RecordingTransportV2):
    async def handle_async_request(self, request):
        body = json.loads(await request.aread())
        g = self.global_ledger
        row = self.budget.records[-1]
        if fingerprint() != g["freeze"] or body["messages"] != [{"role":"user","content":row["prompt"]}]:
            g["stop_reason"] = "integrity"
        if g["calls"] >= 96 or Decimal(g["reserved_cny"])+Decimal(row["reserved_cny"]) > 8:
            g["stop_reason"] = "batch_budget"
        if g["stop_reason"] or "expected_dependency_state" in row["prompt"] or "must_not_claim" in row["prompt"]:
            raise httpx.TransportError("batch guard")
        return await super().handle_async_request(request)


def mock():
    decisions = iter(POLICY)
    def reply(req):
        body = json.loads(req.content)
        text = body["messages"][0]["content"]
        if body["max_tokens"] == 512:
            step = next(decisions, None)
            answer = {"action":"call_tool","tool":step[0],"parameters":step[1]} if step else {"action":"finish"}
        else:
            view = json.JSONDecoder().raw_decode(text.split("\nEvidence catalogue: ",1)[1])[0]
            q = view["quote_options"][0]
            answer = {"conclusions":[{"kind":"method","conclusion_id":"m","statement":"MOCK ONLY",
                      "citations":[{k:q[k] for k in ("source_id","excerpt_id")}]}],
                      "handoff":{"role":"订单服务值班工程师","actions":["核查请求链路"]}}
        return httpx.Response(200,json={"model":"offline","usage":{"prompt_tokens":1,"completion_tokens":1},
               "choices":[{"message":{"content":json.dumps(answer)},"finish_reason":"stop"}]})
    return httpx.MockTransport(reply)


async def fixed(graph, alert, checkpoint):
    state = dict(initial_alert=alert.model_dump(mode="json"), evidence=[], trace=[], model_calls=0,
                 tool_calls=0, seen_requests=[], decision=None, pending_request=None,
                 status="running", stop_reason=None, notes=[])
    context = SimpleNamespace(context=InvestigationContext(checkpoint=checkpoint))
    for name, args in POLICY:
        state["decision"] = {"action":"call_tool","tool":name,"parameters":args}
        state["trace"].append({"event":"fixed_decision","decision":state["decision"]})
        state.update(graph._prepare_tool(state))
        if state["status"] != "running":
            return state
        state.update(await graph._execute_tool(state, context))
        await checkpoint(state)
    state.update(status="needs_review",stop_reason="fixed_finished")
    return state


def exposure(state):
    found = []
    for item in state["evidence"]:
        if item["tool"] != DEP:
            continue
        if item["availability"] == "unavailable":
            found.append(item["error_code"])
        elif not item["items"]:
            found.append("no_data")
        else:
            found.append("available" if len({x["observed_at"] for x in item["items"]}) > 1 else "partial")
    return found


async def task(folder, fixture, arm, config, ledger, live):
    alert = InitialAlert.model_validate(fixture["alert"])
    index = AliasRunbookRetriever.from_directory(BOOKS)
    budget = SharedBudget(call_cap=6)
    result = {"approval_granted":False, "initial_alert":alert.model_dump(mode="json")}
    async def checkpoint(state):
        result["graph_state"] = state
        save(folder/"result.json",result)
        return True
    with TemporaryDirectory() as tmp:
        registry = legacy.fixtures.make_registry(fixture,Path(tmp)/"case.db",index)
        transport = Recorder(folder,budget,ledger,inner=httpx.AsyncHTTPTransport(retries=0,trust_env=False) if live else mock())
        try:
            async with httpx.AsyncClient(transport=transport,trust_env=False) as client, asyncio.timeout(155):
                manager = BudgetedManagerV2(InferenceManager(CompatibleProvider(config,client)),budget,
                                             graph_seconds=60,total_seconds=155)
                graph = EvidenceGraph(manager,registry,GraphLimits(max_model_calls=4,max_tool_calls=3,timeout_seconds=60),
                                      history_lookback=True,report_contract=True)
                graph.structured_planning = True
                async with asyncio.timeout(60):
                    state = await graph.run(alert,checkpoint=checkpoint) if arm=="dynamic" else await fixed(graph,alert,checkpoint)
                await checkpoint(state)
                result["handoff_summary"] = handoff(state,None)
                cat = catalogue_v3(state,index)
                result["catalogue"] = cat
                if state["status"] != "needs_review":
                    result["failure"] = state["stop_reason"]
                elif not cat["quote_options"]:
                    result["failure"] = "missing_method_evidence"
                else:
                    manager.reporting = True
                    result["compact_draft"] = {"accepted":False,"attempts":[]}
                    await EvidenceWorker._draft(SimpleNamespace(index=index),manager,SimpleNamespace(task_id="neutral"),
                                                result,cat,checkpoint)
        except InvestigationTaskError as e:
            result["failure"] = e.code
        except Exception as e:
            result["failure"] = type(e).__name__
        finally:
            save(folder/"result.json",result)
            save(folder/"budget.json",asdict(budget))
    state = result.get("graph_state",{"evidence":[]})
    return dict(failure=result.get("failure"), path=[x["tool"] for x in state["evidence"]],
                seen=exposure(state),calls=len(transport.calls),attempts=len(result.get("compact_draft",{}).get("attempts",[])))


async def batch(out,live=False):
    sha = fingerprint()
    if live and (out != ROOT/"live" or sha != load(ROOT/"freeze.json")["sha256"]):
        raise PermissionError("Unexpected batch")
    config = legacy.load_config() if live else ModelConfig(endpoint=rec.ENDPOINT,model="deepseek-flash",
        thinking_mode="disabled",retries=0,concurrency=1,attempt_timeout=40,total_timeout=45,
        json_output=True,max_output_tokens_limit=2048)
    out.mkdir(exist_ok=False)
    ledger = dict(freeze=sha,calls=0,reserved_cny="0",stop_reason=None,live=live)
    rows = []
    for entry in load(ROOT/"schedule.json"):
        case = entry["case"]
        for arm in entry["arms"]:
            folder = out/f"{case}-{arm}"
            folder.mkdir()
            start = perf_counter()
            if ledger["stop_reason"]:
                row = {"failure":"skipped","seen":[],"calls":0}
            else:
                row = await task(folder,load(ROOT/f"cases/{case}.json"),arm,config,ledger,live)
            row.update(case=case,arm=arm,seconds=round(perf_counter()-start,3))
            rows.append(row)
            save(out/"outcomes.json",rows)
            print(row,flush=True)
    return rows


if __name__ == "__main__":
    if sys.argv[1:] == ["--live"]:
        asyncio.run(batch(ROOT/"live",True))
    elif not sys.argv[1:]:
        with TemporaryDirectory() as tmp:
            rows = asyncio.run(batch(Path(tmp)/"mock"))
            labels = load(ROOT/"oracle.json")
            assert len(rows)==24 and all(not x["failure"] and x["seen"]==[labels[x["case"]]["target"]] for x in rows)
            print(fingerprint())
    else:
        raise SystemExit("Invalid arguments")
