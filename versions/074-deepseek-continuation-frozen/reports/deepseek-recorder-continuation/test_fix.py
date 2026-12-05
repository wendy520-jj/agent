import asyncio
import importlib
import httpx
import pytest

m=importlib.import_module('reports.deepseek-dynamic-validation.run')


@pytest.mark.parametrize('status',[200,500])
def test_unbound_response_status_and_usage(tmp_path,status):
    async def run():
        def reply(req):
            # Deliberately no request=, matching real AsyncHTTPTransport.
            return httpx.Response(status,json={'model':'deepseek-flash',
                'usage':{'prompt_tokens':10,'completion_tokens':2},
                'choices':[{'finish_reason':'stop','message':{'content':'{}'}}]})
        t=m.PaidTransport(tmp_path/'calls.json',httpx.MockTransport(reply))
        async with httpx.AsyncClient(transport=t) as client:
            body={'model':'deepseek-flash','thinking':{'type':'disabled'},'max_tokens':512,
                  'response_format':{'type':'json_object'},'messages':[{'role':'user','content':'JSON'}]}
            if status==500:
                with pytest.raises(httpx.HTTPStatusError):await client.post(m.ENDPOINT,json=body)
                assert t.stopped
            else:
                response=await client.post(m.ENDPOINT,json=body)
                assert response.status_code==200 and t.calls[0]['usage']['prompt_tokens']==10
                assert t.calls[0]['actual_model']=='deepseek-flash'
        assert len(t.calls)==1
    asyncio.run(run())
