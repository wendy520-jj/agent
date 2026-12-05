"""A11 fixture plumbing and fixed comparator. Frozen app code is untouched."""
import asyncio
from copy import deepcopy
from datetime import datetime, timedelta, UTC
from pathlib import Path
from types import SimpleNamespace

from app.investigation.correcting_session import BudgetedManager
from app.investigation.graph import GraphLimits, InvestigationGraph, InvestigationContext
from app.investigation.inputs import InitialAlert
from app.investigation.report import generate_report
from app.persistence.database import initialize_database, get_connection
from app.tools.investigation import create_registry
from app.tools.registry import ToolRegistry, ToolSpec


def make_registry(fixture, database: Path, retriever):
    initialize_database(database)
    with get_connection(database) as conn:
        conn.executemany('INSERT INTO metric_samples(service,metric,value,observed_at) VALUES (?,?,?,?)',
            [(x['service'],x['metric'],x['value'],x['observed_at']) for x in fixture['metric_rows']])
    async def dependency(query):
        return [deepcopy(row) for row in fixture['dependency_rows'] if row['service']==query.service
                and query.start<=datetime.fromisoformat(row['observed_at'])<=query.end][:query.limit]
    registry=create_registry(database,retriever=retriever,dependency_query=dependency)
    if fixture['fault_reads']:
        # Fault fixture swaps only read handlers; the original registry still
        # validates parameters, catches the raised error and records tool_failed.
        replacement=ToolRegistry()
        async def broken(query):raise RuntimeError('Simulated observation backend unavailable')
        for spec in registry._tools.values():
            replacement.register(ToolSpec(spec.name,spec.description,spec.parameters,
                spec.handler if spec.name=='search_runbooks' else broken,spec.timeout))
        registry=replacement
    return registry


async def run_fixed(manager,registry,alert,retriever,budget,checkpoint,task_id):
    bounded=BudgetedManager(manager,budget)
    graph=InvestigationGraph(bounded,registry,GraphLimits(max_model_calls=4,max_tool_calls=2,timeout_seconds=60),
                             history_lookback=True,report_contract=True)
    state={'initial_alert':alert.model_dump(mode='json'),'evidence':[],'trace':[],
           'model_calls':0,'tool_calls':0,'seen_requests':[],'decision':None,'pending_request':None,
           'status':'running','stop_reason':None,'notes':[]}
    at=alert.alert_at
    actions=[{'action':'call_tool','tool':'query_dependency_metrics','parameters':{
        'start':(at-timedelta(minutes=5)).isoformat(),'end':at.isoformat(),'limit':100},'notes':[]},
        {'action':'call_tool','tool':'search_runbooks','parameters':{
            'query':alert.service+' 服务排查方法','top_k':3},'notes':[]}]
    report=None
    try:
        async with asyncio.timeout(110):
            async with asyncio.timeout(60):
                for decision in actions:
                    state['decision']=decision
                    state['trace'].append({'event':'fixed_decision','decision':decision,'not_model_choice':True})
                    state.update(graph._prepare_tool(state))
                    if state['status']!='running':break
                    await checkpoint(state)
                    state.update(await graph._execute_tool(state,SimpleNamespace(context=InvestigationContext())))
                    await checkpoint(state)
            if state['status']=='running':
                state.update(status='needs_review',stop_reason='fixed_workflow_finished')
                bounded.reporting=True
                await checkpoint(state)
                report=await generate_report(bounded,state,retriever,task_id,require_health_support=True,require_handoff=True)
    except TimeoutError:
        state.update(status='failed',stop_reason='fixed_deadline')
    await checkpoint(state)
    return {'state':state,'report':report,'budget':budget,'diagnosis_passed':False}


def visible_state(state):
    """Post-output evidence only: do not infer fixture-wide absence."""
    return [{'tool':r['tool'],'availability':r['availability'],'error_code':r['error_code'],
             'items':r['items']} for r in state['evidence']]
