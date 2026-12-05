import asyncio
import importlib
import json
from pathlib import Path
import subprocess
import sys

import httpx
import pytest

from app.inference.manager import ModelConfig, CompatibleProvider, InferenceManager
from app.tools.investigation import create_registry

m=importlib.import_module('reports.cloud-contract-acceptance-preparation.run')


def test_without_approval_cannot_send_or_create_case(monkeypatch,tmp_path):
    monkeypatch.setattr(m,'ROOT',tmp_path)
    monkeypatch.setattr(m.base,'setting',lambda name:pytest.fail('Must not read key before approval'))
    with pytest.raises(PermissionError,match='not approved'):asyncio.run(m.execute())
    assert not (tmp_path/'case').exists()


def test_contract_enabled_and_neutral_first_input(tmp_path):
    config=ModelConfig(model='deepseek-flash',retries=0,json_output=True,thinking_mode='disabled')
    client=httpx.AsyncClient(transport=httpx.MockTransport(lambda req:pytest.fail('No model call')))
    graph=m.ContractGraph(InferenceManager(CompatibleProvider(config,client)),create_registry(tmp_path/'unused.db'),history_lookback=True)
    graph.structured_planning=True
    alert=json.loads((m.ROOT/'initial-alert.json').read_text(encoding='utf-8'))
    state={'initial_alert':alert,'evidence':[],'trace':[],'model_calls':0,'tool_calls':0,
           'seen_requests':[],'decision':None,'pending_request':None,'status':'running','stop_reason':None,'notes':[]}
    prompt=graph._prompt(state);data=json.loads(prompt.split('\nPlanning input: ',1)[1])
    assert graph.report_contract and not graph.hybrid
    assert 'kind=method' in prompt and '接手角色' in prompt
    assert data['tool_evidence']==[] and data['completed_queries']==[]
    assert len(data['alert_observations']['facts'])==3
    assert all(k not in prompt for k in ['scenario_id','fixture_id','SIMULATED_not_cloud_result'])
    assert '不强制先查基线' in prompt


def test_default_launcher_is_only_prepared_message():
    proc=subprocess.run([sys.executable,'-X','utf8','-B','-m','reports.cloud-contract-acceptance-preparation.run'],
                        check=True,capture_output=True,encoding='utf-8')
    result=json.loads(proc.stdout)
    assert result['paid_requests']==0 and result['status']=='prepared_waiting_for_explicit_new_approval'
