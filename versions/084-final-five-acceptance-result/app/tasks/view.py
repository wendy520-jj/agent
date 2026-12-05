"""Read-only user view. Model prose never supplies formal facts or rules."""
import argparse
from copy import deepcopy
from datetime import datetime
import json
from pathlib import Path

from app.investigation.inputs import tool_evidence
from app.investigation.report import evidence_catalogue
from app.tools.registry import ToolResult

FINAL_STATUS = '本机取证与交接可演示；模型自主诊断未通过'


def task_view(task, *, rule=None, include_draft=False):
    result=task.get('result') or {}
    if result.get('investigation_mode')!='local_hybrid':return deepcopy(task)
    graph=result['graph_state']
    # The recorded execution results, not model notes or cached handoff prose.
    evidence=[]
    for entry in graph.get('trace',[]):
        if entry.get('event')=='tool_completed':
            actual=ToolResult.model_validate(entry['result'])
            if actual.tool!=entry['request']['tool']:raise ValueError('Trace tool mismatch')
            evidence.append(tool_evidence(actual))
    catalogue=evidence_catalogue({'initial_alert':graph['initial_alert'],'evidence':evidence})
    comparisons=[]
    if rule is not None:
        for fact in catalogue['facts']:
            if (fact['kind']=='measurement' and fact['metric']==rule['metric']
                    and rule['service']==catalogue['service']
                    and datetime.fromisoformat(fact['observed_at'].replace('Z','+00:00'))
                        == datetime.fromisoformat(rule['observed_at'].replace('Z','+00:00'))):
                value=fact['value'];threshold=rule['threshold']
                comparisons.append({'evidence_id':fact['evidence_id'],'value':value,'unit':fact['unit'],
                    'operator':'>','threshold':threshold,'result':value>threshold,'not_normality_verdict':True,
                    'source':deepcopy(rule),'meaning':'仅当前适用规则数值比较，不代表根因或恢复确认'})
    old=result.get('handoff_summary') or {}
    formal={'source':'program:trace_and_catalogue_user_view_v1','final_status':FINAL_STATUS,
        'facts':catalogue['facts'],'queries':catalogue['tool_outcomes'],'comparisons':comparisons,
        'rule_gap':None if comparisons else '缺少与该观测绑定的适用规则证据，不展示阈值比较',
        'root_cause':'待确认','handoff':{'source':old.get('source','program:trace_and_catalogue_handoff_v1'),
            'recipient':catalogue['service']+' service owner / on-call operator',
            'next_actions':['核查已记录查询状态；补查尚未查询的手册及基线，取得匹配时窗的调用链和错误日志，检验替代原因。'],
            'unqueried_tools':sorted({'query_metrics','query_metric_baseline','query_dependency_metrics','search_runbooks'}
                -{x['tool'] for x in catalogue['tool_outcomes']}),
            'notification_sent':False,'approval_granted':False}}
    draft={'label':'模型待审草稿（非正式结论）','accepted':False}
    if include_draft:
        draft['raw_output']=(result.get('diagnosis_report') or {}).get('raw_output')
        draft['planning_notes']=deepcopy(graph.get('notes',[]))
        draft['model_decisions']=[deepcopy(x['decision']) for x in graph.get('trace',[])
                                  if x.get('event')=='model_decision']
    public={k:deepcopy(v) for k,v in task.items() if k not in {'result','steps'}}
    public['result']={'formal':formal,'model_draft':draft}
    public['steps']=[{k:deepcopy(v) for k,v in step.items() if k!='result'} for step in task.get('steps',[])]
    return public


def main():
    parser=argparse.ArgumentParser(description='Offline/read-only local investigation display; no model calls')
    parser.add_argument('--record',type=Path,required=True)
    parser.add_argument('--include-draft',action='store_true')
    args=parser.parse_args()
    record=json.loads(args.record.read_text(encoding='utf-8'))
    print(json.dumps(task_view(record.get('task',record),include_draft=args.include_draft),ensure_ascii=False,indent=2))


if __name__=='__main__':main()
