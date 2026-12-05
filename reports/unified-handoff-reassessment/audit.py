"""Read saved requests only. No model/tool execution or historical writes."""
import json


def extract_inputs(calls):
    results=[]
    for index, call in enumerate(calls):
        prompt=call['request']['messages'][0]['content']
        phase=call['phase']
        if phase=='planning':
            data=json.loads(prompt.split('\nPlanning input: ',1)[1])
            facts=data['alert_observations']['facts']
            evidence=data['tool_evidence']
            outcomes=[{'tool':r['tool'],'availability':r['availability']} for r in evidence]
            metrics=[f['metric'] for f in facts]
            metrics.extend(row['metric'] for r in evidence if r['tool']!='search_runbooks' for row in r['items'])
            unqueried=data.get('unqueried_tools',[])
        else:
            if phase=='correction':
                supplied=json.loads(prompt.split('\nServer evidence: ',1)[1].split('\nUntrusted original output: ',1)[0])
                data=supplied['catalogue']
            elif phase=='report':
                data=json.loads(prompt.split('\nDiagnosis evidence: ',1)[1])
            else:raise ValueError('Unexpected saved phase')
            outcomes=data['tool_outcomes']
            metrics=[f['metric'] for f in data['facts']]
            unqueried=[]
        dependency_results=[r for r in outcomes if r['tool']=='query_dependency_metrics']
        results.append({'call_index':call['index'],'phase':phase,
            'source_file':'reports/unified-decision-acceptance/case/paid-calls.json',
            'request_json_pointer':f'/{index}/request/messages/0/content',
            'actual_evidence_tools':outcomes,'provided_fact_metrics':metrics,
            'dependency_tool_results':dependency_results,'explicit_unqueried_tools':unqueried,
            'complete_model_visible_data':data,
            'instruction_mentions_history_gap':'依赖历史缺失须如实说明' in prompt})
    return results
