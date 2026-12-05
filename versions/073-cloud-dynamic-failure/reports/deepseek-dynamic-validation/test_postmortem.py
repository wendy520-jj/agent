"""Reproduce the recorded client failure offline, not a repair or a model retry."""
import asyncio
import importlib
import json
import httpx
import pytest

m=importlib.import_module('reports.deepseek-dynamic-validation.run')


def test_unbound_transport_response_reproduces_failure_and_prevents_second_call(tmp_path):
    async def run():
        attempts=[]
        def unbound(req):
            attempts.append(1)
            return httpx.Response(200,json={'model':'deepseek-flash','usage':{
                'prompt_tokens':876,'completion_tokens':100},'choices':[{
                'finish_reason':'stop','message':{'content':'{}'}}]})
        t=m.PaidTransport(tmp_path/'offline.json',httpx.MockTransport(unbound))
        body={'model':'deepseek-flash','thinking':{'type':'disabled'},'max_tokens':512,
              'response_format':{'type':'json_object'},'messages':[{'role':'user','content':'JSON'}]}
        async with httpx.AsyncClient(transport=t) as client:
            with pytest.raises(RuntimeError,match='request instance has not been set'):
                await client.post(m.ENDPOINT,json=body)
            with pytest.raises(httpx.TransportError):await client.post(m.ENDPOINT,json=body)
        assert len(attempts)==1 and t.stopped
        saved=json.loads((tmp_path/'offline.json').read_text())
        assert json.loads(saved[0]['raw_response'])['usage']['prompt_tokens']==876
    asyncio.run(run())
