"""Replay first real response; offline gate precedes any newly authorized spend."""
import argparse
import asyncio
from copy import deepcopy
from decimal import Decimal
from datetime import datetime
import hashlib
import importlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx

base=importlib.import_module('reports.deepseek-dynamic-validation.run')
ROOT=Path('reports/deepseek-recorder-continuation')
OLD=Path('reports/deepseek-dynamic-validation/case/paid-calls.json')


def simulation_answer(body):
    prompt=body['messages'][0]['content']
    if '\nDiagnosis evidence: ' in prompt:
        cat=json.loads(prompt.split('\nDiagnosis evidence: ',1)[1])
        method=next(r for r in cat['runbooks'] if r['source_id']=='orders-database#signals')
        reference=next(f for f in cat['facts'] if f['kind']=='reference')
        return {'summary':'已取得告警、历史参考与排查手册；根因仍待确认，请orders服务负责人继续补证。',
            'facts':[{k:f[k] for k in ['evidence_id','value','unit']} for f in cat['facts']],
            'conclusions':[
                {'conclusion_id':'observed','kind':'observation','statement':f"错误率告警为0.13，历史参考均值为{reference['value']}；参考窗口未验证健康。",
                 'evidence_ids':['alert:0',reference['evidence_id']],'citations':[],'gaps':[]},
                {'conclusion_id':'method','kind':'method','statement':'请orders服务负责人核对数据库连接池配置及同服务正常时段观测，仅作为排查方法，不认定本次原因。',
                 'evidence_ids':[],'citations':[{'source_id':method['source_id'],'quote':method['text']}],'gaps':[]},
                {'conclusion_id':'gap','kind':'limitation','statement':'依赖观测与调用链尚未查询；请orders负责人补查依赖详情、适用规则与错误日志，不能确诊。',
                 'evidence_ids':[],'citations':[],'gaps':['依赖工具尚未查询而非无数据','缺少适用规则、调用链和错误日志']}]}
    payload=json.loads(prompt.split('\nPlanning input: ',1)[1])
    if payload['remaining_tool_calls']==1:
        return {'action':'call_tool','tool':'search_runbooks','parameters':{'query':'orders 服务排查方法','top_k':3},'notes':['SIMULATED: retrieve method evidence']}
    return {'action':'finish','notes':['SIMULATED: root cause pending; observations still need investigation']}


class ReplayThenTransport(base.PaidTransport):
    def __init__(self,output,offline):
        self.original=json.loads(OLD.read_text(encoding='utf-8'))
        assert len(self.original)==1
        self.offline=offline;self.replayed=False;self.output=output
        def mock(request):
            body=json.loads(request.content)
            return httpx.Response(200,json={'model':'SIMULATED_not_cloud_result',
                'usage':{'prompt_tokens':10,'completion_tokens':10},'choices':[{
                'finish_reason':'stop','message':{'content':json.dumps(simulation_answer(body),ensure_ascii=False)}}]})
        super().__init__(output/'cumulative-ledger.json',httpx.MockTransport(mock) if offline else None)
        self.calls=deepcopy(self.original)
        self.spent=Decimal(self.original[0]['conservative_spent_or_reserved_cny'])
        base.save(self.path,self.calls)

    async def handle_async_request(self,request):
        body=json.loads(await request.aread())
        if not self.offline:
            assert 'SIMULATED' not in json.dumps(body,ensure_ascii=False), 'Simulation must not enter paid input'
        if not self.replayed:
            assert str(request.url)==base.ENDPOINT and body==self.original[0]['request'], 'First request must match original exactly'
            self.replayed=True
            base.save(self.output/'replay.json',{'original_ledger_sha256':hashlib.sha256(OLD.read_bytes()).hexdigest(),
                'request_exact_match':True,'response_source':'saved_real_first_response','new_paid_request':False,
                'charged_again':False,'original_reservation_retained_cny':str(self.spent)})
            return httpx.Response(self.original[0]['response_status'],content=self.original[0]['raw_response'],request=request)
        result=await super().handle_async_request(request)
        self.calls[-1]['source']='offline_simulation_NOT_model_result' if self.offline else 'new_authorized_cloud_request'
        base.save(self.path,self.calls)
        return result


async def execute(offline):
    output=ROOT/('offline' if offline else 'cloud');output.mkdir(exist_ok=False)
    if not offline:
        assert json.loads((ROOT/'offline-gate.json').read_text(encoding='utf-8'))['passed']
        frozen=json.loads((ROOT/'freeze.json').read_text(encoding='utf-8'))
        assert all(hashlib.sha256(Path(p).read_bytes()).hexdigest()==h for p,h in frozen['files'].items())
        assert base.setting('AIOPS_LLM_ENDPOINT')==base.ENDPOINT and base.setting('AIOPS_LLM_MODEL')=='deepseek-flash'
    config=base.ModelConfig(endpoint=base.ENDPOINT,model='deepseek-flash',api_key='offline-placeholder' if offline else base.setting('AIOPS_LLM_API_KEY'),
        thinking_mode='disabled',attempt_timeout=40,total_timeout=45,retries=0,concurrency=1,json_output=True,max_output_tokens_limit=2048)
    records=json.loads((base.ROOT/'available.json').read_text(encoding='utf-8'))
    alert=base.build_initial_alert(event_id='00000000-0000-4000-8000-000000000001',service=records['service'],
        alert_at=datetime.fromisoformat(records['alert_at']),samples=records['alert_samples'])
    original=json.loads(OLD.read_text(encoding='utf-8'))
    elapsed_first=original[0]['latency_ms']/1000
    transport=ReplayThenTransport(output,offline);latest={};report=None;failure=None
    async def checkpoint(state):
        nonlocal latest
        latest=deepcopy(state);base.save(output/'state.json',state);base.save(output/'trace.json',state.get('trace',[]));return True
    try:
        with TemporaryDirectory(prefix='aiops-cloud-resume-') as temp:
            path=Path(temp)/'case.db';base.initialize_database(path)
            with base.get_connection(path) as conn:
                conn.executemany('INSERT INTO metric_samples(service,metric,value,observed_at) VALUES (?,?,?,?)',
                    [(x['service'],x['metric'],x['value'],x['observed_at']) for x in records['alert_samples']+records['historical_samples']])
            async def dependency(q):return await base.dependency_records(records,q)
            retriever=base.RunbookRetriever.from_directory();registry=base.create_registry(path,dependency_query=dependency,retriever=retriever)
            async with httpx.AsyncClient(transport=transport,trust_env=False) as client:
                manager=base.InferenceManager(base.CompatibleProvider(config,client))
                graph=base.ValidationGraph(manager,registry,limits=base.GraphLimits(max_model_calls=3,max_tool_calls=2,timeout_seconds=60-elapsed_first),history_lookback=True)
                graph.structured_planning=True
                async with asyncio.timeout(110-elapsed_first):
                    state=await graph.run(alert,checkpoint=checkpoint);await checkpoint(state)
                    if state['status']=='needs_review' and not transport.stopped:
                        report=await base.generate_report(manager,state,retriever,'cloud-validation',require_health_support=True)
                        base.save(output/'diagnosis.json',report)
                        if report.get('raw_output'):(output/'diagnosis-raw.txt').write_text(report['raw_output'],encoding='utf-8')
                    else:failure=state.get('stop_reason') or 'response_contract_failed'
    except Exception as exc:failure=type(exc).__name__
    finally:
        base.save(output/'outcome.json',{'source':'OFFLINE_SIMULATION' if offline else 'CLOUD_CONTINUATION',
            'failure':failure or (report or {}).get('error_code'),'graph_status':latest.get('status'),
            'tools':latest.get('tool_calls',0),'model_calls_including_replay':latest.get('model_calls',0),
            'new_paid_requests':0 if offline else len(transport.calls)-1,
            'cumulative_real_paid_requests':1 if offline else len(transport.calls),
            'conservative_spent_or_reserved_cny':str(transport.spent),'original_call_not_rebilled':True,
            'graph_remaining_seconds':60-elapsed_first,'handler_remaining_seconds':110-elapsed_first,
            'no_new_automatic_retry':True,'local_A9_unchanged':True})
    print(json.dumps({'offline':offline,'failure':failure or (report or {}).get('error_code'),
                      'tools':latest.get('tool_calls',0),'new_paid_calls':0 if offline else len(transport.calls)-1}))


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--cloud',action='store_true');args=parser.parse_args()
    asyncio.run(execute(not args.cloud))
