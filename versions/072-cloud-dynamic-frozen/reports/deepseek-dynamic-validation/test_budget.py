import asyncio
from decimal import Decimal
import importlib
import json
import httpx
import pytest

m=importlib.import_module('reports.deepseek-dynamic-validation.run')


def body():
    return {'model':'deepseek-flash','thinking':{'type':'disabled'},'max_tokens':512,
        'response_format':{'type':'json_object'},'messages':[{'role':'user','content':'JSON测试'}]}


def test_limit_reserve_and_keep_raw_without_headers(tmp_path):
    async def run():
        count=[]
        def reply(req):
            count.append(1)
            return httpx.Response(200,json={'model':'actual-server-version','usage':{'prompt_tokens':100,'completion_tokens':10},
                'choices':[{'finish_reason':'stop','message':{'content':'{}'}}]},request=req)
        t=m.PaidTransport(tmp_path/'calls.json',httpx.MockTransport(reply))
        async with httpx.AsyncClient(transport=t) as client:
            for _ in range(4):await client.post(m.ENDPOINT,json=body(),headers={'Authorization':'Bearer placeholder'})
            with pytest.raises(httpx.TransportError):await client.post(m.ENDPOINT,json=body())
        assert len(count)==4 and len(t.calls)==4
        assert t.spent==4*m.money(100,10)
        assert 'Authorization' not in (tmp_path/'calls.json').read_text()
        assert all(Decimal(x['reserved_cny'])>=m.money(100,10) for x in t.calls)
    asyncio.run(run())


@pytest.mark.parametrize('mode',['budget','wrong-model','thinking','web','remote'])
def test_reject_before_network(tmp_path,mode):
    async def run():
        def forbidden(req):pytest.fail('Must reject before network')
        t=m.PaidTransport(tmp_path/'calls.json',httpx.MockTransport(forbidden));b=body()
        if mode=='budget':t.spent=Decimal('.9999')
        if mode=='wrong-model':b['model']='other'
        if mode=='thinking':b['thinking']={'type':'enabled'}
        if mode=='web':b['tools']=[{'type':'deepseek_web_search'}]
        async with httpx.AsyncClient(transport=t) as client:
            with pytest.raises(httpx.TransportError):await client.post('https://example.com' if mode=='remote' else m.ENDPOINT,json=b)
        assert not t.calls
    asyncio.run(run())


def test_failed_response_stops_without_retry_and_keeps_reservation(tmp_path):
    async def run():
        def reply(req):return httpx.Response(500,text='failure',request=req)
        t=m.PaidTransport(tmp_path/'calls.json',httpx.MockTransport(reply))
        async with httpx.AsyncClient(transport=t) as client:
            with pytest.raises(httpx.HTTPStatusError):await client.post(m.ENDPOINT,json=body())
            with pytest.raises(httpx.TransportError):await client.post(m.ENDPOINT,json=body())
        assert len(t.calls)==1 and t.spent==m.reservation(body())[1]
        assert t.calls[0]['raw_response']=='failure'
    asyncio.run(run())
