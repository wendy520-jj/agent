"""Explicit local transport factory; not loaded by the paid launcher."""
import importlib
import json
import httpx

m=importlib.import_module("reports.a11-v3-launch.run")
f=importlib.import_module("reports.a11-v3-fix.offline")


class MockFactory:
    def __init__(self, *, first_failure=None, skip_dependency=False, skip_handbook=False):
        self.clients=0;self.requests=[]
        self.first_failure=first_failure;self.skip_dependency=skip_dependency;self.skip_handbook=skip_handbook

    def __call__(self):
        case,arm=m.schedule()[self.clients];self.clients+=1
        dep={"action":"call_tool","tool":"query_dependency_metrics","parameters":{"lookback_minutes":5}}
        baseline={"action":"call_tool","tool":"query_metric_baseline","parameters":{"metric":"latency_ms","lookback_minutes":5}}
        db={"action":"call_tool","tool":"query_metric_baseline","parameters":{"metric":"db_connections","lookback_minutes":5}}
        books={"action":"call_tool","tool":"search_runbooks","parameters":{"query":"orders error rate latency db connections troubleshooting","top_k":3}}
        decisions=([baseline,db,books] if self.skip_dependency else [dep,baseline,db] if self.skip_handbook else [dep,baseline,books])
        decisions += [{"action":"finish","notes":["OFFLINE SOFTWARE TEST ONLY"]}]
        normal=0;corrected=False
        def answer(request):
            nonlocal normal,corrected
            body=json.loads(request.content);self.requests.append((case,arm,body))
            if len(self.requests)==1 and isinstance(self.first_failure,int):return httpx.Response(self.first_failure,text="OFFLINE saved HTTP failure")
            if len(self.requests)==1 and self.first_failure=="invalid_json":response="{"
            else:
                prompt=body["messages"][0]["content"]
                if body["max_tokens"]==2048:
                    cat=json.loads(prompt.split("\nDiagnosis evidence: ",1)[1]);response=f.mock_report(cat)
                    if not cat["runbooks"] and not next(x for x in cat["query_states"] if x["tool"]=="search_runbooks")["queried"]:
                        response["conclusions"][0]["statement"]="OFFLINE MOCK: 未查询手册，尚无实际手册支持。"
                elif prompt.startswith("只纠正决策的表示格式"):
                    response=decisions[normal-1]
                else:
                    response=dict(decisions[normal]);normal+=1
                    if not corrected:response["type"]="json_object";corrected=True
                response=json.dumps(response,ensure_ascii=False)
            return httpx.Response(200,json={"model":"OFFLINE_MOCK_NOT_MODEL_BENCHMARK",
                "usage":{"prompt_tokens":1,"completion_tokens":1},"choices":[{"finish_reason":"stop","message":{"content":response}}]})
        return httpx.MockTransport(answer)
