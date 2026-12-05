"""Post-batch metrics from saved evidence and independent bound reviews only."""
from decimal import Decimal
import json
from pathlib import Path
from statistics import mean


ROOT=Path(__file__).resolve().parent


def summarize():
    if not (ROOT/'batch/finished.json').exists():raise RuntimeError('Do not analyze an unfinished batch')
    verdicts={r['run']:r for r in json.loads((ROOT/'post-batch/task-verdicts.json').read_text(encoding='utf-8'))}
    results=[]
    for name in sorted(verdicts):
        path=ROOT/'batch'/name;outcome=json.loads((path/'outcome.json').read_text(encoding='utf-8'))
        def read(p,default):return json.loads(p.read_text(encoding='utf-8')) if p.exists() else default
        calls=read(path/'paid-calls.json',[])
        state=read(path/'state.json',{'evidence':[],'trace':[]})
        score=read(ROOT/f'post-batch/{name}-scored.json',{})
        review=read(ROOT/f'post-batch/{name}-review.json',{'conclusions':{},'citations':{}})
        body=score.get('parsed') or {'conclusions':[]}
        known=[c for c in calls if c.get('usage') is not None]
        unknown=[c for c in calls if c.get('usage') is None]
        held=sum(Decimal(c['reserved_cny']) for c in unknown)
        inp=sum(c['usage']['prompt_tokens'] for c in known);output=sum(c['usage']['completion_tokens'] for c in known)
        hit=sum(c['usage'].get('prompt_cache_hit_tokens',0) for c in known)
        miss=sum(c['usage'].get('prompt_cache_miss_tokens',c['usage']['prompt_tokens']) for c in known)
        peak=(Decimal(inp)*2+Decimal(output)*8)/1000000+held
        off=(Decimal(hit)*Decimal('.02')+Decimal(miss)+Decimal(output)*4)/1000000+held
        dep=next((r for r in state['evidence'] if r['tool']=='query_dependency_metrics'),None)
        candidates=[c for c in body['conclusions'] if c['kind']=='candidate']
        selects=[t['decision'] for t in state['trace'] if t.get('event') in ('model_decision','fixed_decision','format_corrected')
                 and t.get('decision',{}).get('action')=='call_tool']
        prep_errors={'invalid_history_parameters','invalid_tool_context','tool_not_allowed','repeated_tool_request','tool_budget_exhausted'}
        rejected=sum(t.get('event')=='tool_completed' and t['result'].get('error_code')
            in {'invalid_parameters','permission_denied','unknown_tool'} for t in state['trace'])
        rejected+=int(state.get('stop_reason') in prep_errors)
        results.append({**verdicts[name], 'arm':outcome['arm'],'case':outcome['case'],'report_generated':outcome['report_generated'],
          'elapsed_seconds':outcome['elapsed_seconds'],'paid_calls':len(calls),'corrections':outcome['corrections'],
          'input_tokens':inp,'output_tokens':output,'cache_hit_tokens':hit,'cache_miss_tokens':miss,
          'usage_unknown_calls':len(unknown),'token_totals_are_lower_bounds':bool(unknown),'unknown_usage_reserved_cny':str(held),
          'estimated_cny_peak_no_cache':str(peak),'estimated_cny_offpeak_with_cache':str(off),
          'structure_passed':score.get('structure_passed',False),'integrity_passed':score.get('integrity_passed',False),
          'facts_passed':sum(x['passed'] for x in score.get('fact_checks',[])),'facts_total':len(score.get('fact_checks',[])),
          'citations_literal_passed':sum(x['valid'] for x in score.get('citation_checks',[])),
          'citations_supported_passed':sum(x['valid'] and review['citations'][x['citation_id']]['supported'] for x in score.get('citation_checks',[])),
          'citations_total':len(score.get('citation_checks',[])),
          'candidate_items_supported':sum(review['conclusions'][c['conclusion_id']]['supported'] for c in candidates),
          'candidate_items_total':len(candidates),'selected_read_decisions':len(selects),
          'accepted_read_selections':len(selects)-rejected,'tool_parameter_rejections':rejected,
          'selected_tools':[r['tool'] for r in state['evidence']],
          'dependency_queried':dep is not None,'dependency_rows_obtained':len(dep['items']) if dep else 0,
          'dependency_times_obtained':len({x['observed_at'] for x in dep['items']}) if dep else 0,
          'dependency_query_state':dep['availability'] if dep else 'unqueried',
          'choice_source':'model' if outcome['arm']=='dynamic' else 'program_fixed_policy'})
    arms={}
    for arm in ['dynamic','fixed']:
        rows=[r for r in results if r['arm']==arm]
        total=lambda key:sum(r[key] for r in rows)
        arms[arm]={'runs':len(rows),'task_passed':total('task_passed'),'report_assess_passed':total('report_assess_passed'),
          'reports_generated':total('report_generated'),'machine_integrity_passed':total('integrity_passed'),
          'handoff_passed':total('handoff_passed'),'query_state_accurate':total('query_state_accurate'),
          'facts_passed':total('facts_passed'),'facts_total':total('facts_total'),
          'citations_literal_passed':total('citations_literal_passed'),'citations_supported_passed':total('citations_supported_passed'),
          'citations_total':total('citations_total'),'candidate_items_supported':total('candidate_items_supported'),
          'candidate_items_total':total('candidate_items_total'),'accepted_read_selections':total('accepted_read_selections'),
          'tool_parameter_rejections':total('tool_parameter_rejections'),'paid_calls':total('paid_calls'),
          'average_calls':mean(r['paid_calls'] for r in rows),'average_latency_s':mean(r['elapsed_seconds'] for r in rows),
          'input_tokens':total('input_tokens'),'output_tokens':total('output_tokens'),
          'usage_unknown_calls':total('usage_unknown_calls'),'token_totals_are_lower_bounds':bool(total('usage_unknown_calls')),
          'estimated_cny_peak_no_cache':str(sum(Decimal(r['estimated_cny_peak_no_cache']) for r in rows)),
          'estimated_cny_offpeak_with_cache':str(sum(Decimal(r['estimated_cny_offpeak_with_cache']) for r in rows)),
          'dependency_queried_runs':total('dependency_queried'),'dependency_rows_obtained':total('dependency_rows_obtained'),
          'caution':'n=4 synthetic cases, one run each. Legitimate tool choice is not optimal evidence coverage; root confirmation not required.'}
    return {'runs':results,'arms':arms,'total_calls':sum(r['paid_calls'] for r in results),
      'total_peak_estimate_cny':str(sum(Decimal(r['estimated_cny_peak_no_cache']) for r in results)),
      'total_offpeak_cache_estimate_cny':str(sum(Decimal(r['estimated_cny_offpeak_with_cache']) for r in results)),
      'actual_invoice_available':False,'new_judge_model_calls':0,'development_case_included_in_denominator':False}


if __name__=='__main__':
    result=summarize()
    (ROOT/'post-batch/metrics.json').write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    print(json.dumps({k:v for k,v in result.items() if k!='runs'},ensure_ascii=False,indent=2))
