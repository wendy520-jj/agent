"""Prepared fresh acceptance. No paid execution without a separate approval record."""
import argparse
import asyncio
from functools import partial
import hashlib
import importlib
import json
from pathlib import Path

base=importlib.import_module('reports.deepseek-dynamic-validation.run')
ROOT=Path(__file__).resolve().parent
OriginalGraph=base.ValidationGraph
OriginalTransport=base.PaidTransport
original_build_alert=base.build_initial_alert
original_report=base.generate_report


class ContractGraph(OriginalGraph):
    def __init__(self,*args,**kwargs):
        kwargs['report_contract']=True
        super().__init__(*args,**kwargs)


class GuardedTransport(OriginalTransport):
    async def handle_async_request(self,request):
        body=json.loads(await request.aread())
        upper,_=base.reservation(body)
        if upper>65536:
            import httpx
            raise httpx.TransportError('Input reservation exceeds frozen upper bound')
        return await super().handle_async_request(request)


def approval_valid():
    approval=ROOT/'execution-approval.json'
    if not approval.exists():return False
    a=json.loads(approval.read_text(encoding='utf-8'))
    return (a.get('explicit_user_approval') is True
        and a.get('frozen_manifest_sha256')==hashlib.sha256((ROOT/'freeze.json').read_bytes()).hexdigest()
        and a.get('model')=='deepseek-flash' and a.get('thinking')=='disabled'
        and a.get('max_paid_calls')==4 and a.get('max_tools')==2 and a.get('budget_cny')==1
        and a.get('automatic_retries')==0)


async def execute():
    if not approval_valid():raise PermissionError('New paid allowance not approved; no request sent')
    freeze=json.loads((ROOT/'freeze.json').read_text(encoding='utf-8'))
    assert all(hashlib.sha256(Path(p).read_bytes()).hexdigest()==h for p,h in freeze['files'].items())
    alert=json.loads((ROOT/'initial-alert.json').read_text(encoding='utf-8'))
    def build(*args,**kwargs):
        kwargs['event_id']=alert['event_id']
        return original_build_alert(*args,**kwargs)
    base.ROOT=ROOT
    base.ValidationGraph=ContractGraph
    base.PaidTransport=GuardedTransport
    base.build_initial_alert=build
    base.generate_report=partial(original_report,require_handoff=True)
    await base.main()


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--execute-approved',action='store_true')
    args=parser.parse_args()
    if args.execute_approved:asyncio.run(execute())
    else:print(json.dumps({'status':'prepared_waiting_for_explicit_new_approval','paid_requests':0,
        'max_paid_calls':4,'max_tools':2,'budget_cny':1,'report_contract':True}))
