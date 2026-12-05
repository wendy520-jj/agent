"""Explicit program evidence policy and source-labelled handoff, not a model answer."""
from copy import deepcopy
from datetime import datetime, timedelta
import re


async def bootstrap(graph, state, runtime):
    # Only neutral alert context is accepted: no fixture, label or oracle access.
    if state['initial_alert']['service'] != 'orders':
        return {'trace':state['trace']+[{'event':'program_policy_not_configured'}]}
    at=datetime.fromisoformat(state['initial_alert']['alert_at'].replace('Z','+00:00'))
    seeded={**state, 'decision':{'action':'call_tool','tool':'query_dependency_metrics',
        'parameters':{'start':(at-timedelta(minutes=5)).isoformat(),'end':at.isoformat(),'limit':100},
        'notes':[]}, 'trace':state['trace']+[{'event':'program_observation_policy',
            'source':'program:orders_dependency_window_v1','counts_against_tool_budget':True}]}
    prepared=graph._prepare_tool(seeded)
    seeded.update(prepared)
    if seeded['status'] != 'running':return seeded
    executed=await graph._execute_tool(seeded, runtime)
    seeded.update(executed)
    seeded['decision']=None
    return seeded


def handoff(state, report):
    from app.investigation.report import evidence_catalogue
    catalogue=(report or {}).get('catalogue') or evidence_catalogue(state)
    parsed=((report or {}).get('checks') or {}).get('parsed') or {}
    facts={f['evidence_id']:f for f in catalogue['facts']}
    sources={r['source_id']:r for r in catalogue['runbooks']}
    claims=[]
    for c in parsed.get('conclusions',[]):
        refs=c.get('evidence_ids',[])
        citations=c.get('citations',[])
        claims.append({'conclusion_id':c['conclusion_id'],'statement':c['statement'],
            'fact_sources':{i:deepcopy(facts.get(i)) for i in refs},
            'citation_sources':{x['source_id']:deepcopy(sources.get(x['source_id'])) for x in citations},
            'gap':'Semantic support requires independent statement review; valid IDs alone are insufficient.',
            'normality_claim_requires_threshold_or_valid_baseline':bool(re.search(
                r'正常|可接受|acceptable|healthy|normal',c['statement'],re.I)),
            'semantic_passed':None})
    tools=catalogue['tool_outcomes']
    return {'source':'program:trace_and_catalogue_handoff_v1','not_model_diagnosis':True,
        'reason':'Diagnosis not fully accepted or pending independent review',
        'required':not bool(((report or {}).get('checks') or {}).get('overall_passed')),
        'service':catalogue['service'],'observed_facts':deepcopy(catalogue['facts']),
        'actual_tool_outcomes':deepcopy(tools),'claim_review':claims,
        'unqueried_tools':sorted(set(['query_metrics','query_metric_baseline','query_dependency_metrics','search_runbooks'])
                                 -{t['tool'] for t in tools}),
        'missing_evidence':['Root cause not confirmed; no verified healthy threshold/baseline is established by a handbook.'],
        'recipient':catalogue['service']+' service owner / on-call operator',
        'next_actions':['Check original tool status: no_data is missing coverage, unavailable is tool failure.',
                        'Obtain matching request traces/error logs and configured thresholds or validated baseline; compare alternatives.'],
        'diagnosis_original_preserved':True,'notification_sent':False,'approval_granted':False,
        'warning':'Program summary is not proof of root cause, healthy state, delivered handoff or model success.'}
