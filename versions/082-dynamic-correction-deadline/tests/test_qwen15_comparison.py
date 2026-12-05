import asyncio
import json
from copy import deepcopy
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from app.inference.local_investigation import dependency_records, local_investigation_config
from app.inference.local_probe import MODEL_ALIAS, QWEN15_ALIAS, QWEN_STRUCTURED_ALIASES
from app.investigation.inputs import build_initial_alert
from app.investigation.report import DiagnosisDraft, local_report_prompt
from app.investigation.generation import report_generation_schema, generation_contract_issues
from app.tools.investigation import DependencyQuery

ROOT = Path('reports/a9-qwen15-comparison/cases')


@pytest.mark.parametrize('name,count', [('available', 2), ('no_data', 0), ('partial', 1)])
def test_independent_observation_adapter_and_neutral_input(name, count):
    records = json.loads((ROOT / (name + '.json')).read_text(encoding='utf-8'))
    at = datetime.fromisoformat(records['alert_at'])
    query = DependencyQuery(service=records['service'], start=at-timedelta(minutes=5), end=at)
    rows = asyncio.run(dependency_records(records, query))
    assert len(rows) == count
    alert = build_initial_alert(event_id='00000000-0000-4000-8000-000000000001',
        service=records['service'], alert_at=at, samples=records['alert_samples']).model_dump_json()
    assert all(x not in alert for x in ['scenario_id', 'fixture_id', 'dependency_mode', 'dependency_latency_ms'])
    query = query.model_copy(update={'service': 'other'})
    assert asyncio.run(dependency_records(records, query)) == []


def test_tool_failure_is_raised_not_fake_no_data():
    records = json.loads((ROOT / 'tool_failure.json').read_text(encoding='utf-8'))
    at = datetime.fromisoformat(records['alert_at'])
    with pytest.raises(RuntimeError, match='unavailable'):
        asyncio.run(dependency_records(records, DependencyQuery(service='orders', start=at, end=at)))


def test_profiles_share_constraints_but_do_not_replace_baseline():
    assert MODEL_ALIAS == 'aiops-local-qwen05'
    assert {MODEL_ALIAS, QWEN15_ALIAS} == QWEN_STRUCTURED_ALIASES
    a, b = local_investigation_config(), local_investigation_config(model=QWEN15_ALIAS)
    assert a.model != b.model
    for config in [a, b]:
        assert config.retries == 0 and config.attempt_timeout == 40 and config.total_timeout == 45
        assert config.api_key.get_secret_value() == ''


def test_unknown_handbook_sections_do_not_imply_semantic_role_or_force_cause():
    catalogue = {'service': 'payments', 'facts': [{'evidence_id':'alert:0','value': 11.0,
        'unit':'count','metric':'db_connections','kind':'measurement'}],
        'runbooks':[{'source_id':'payments#custom','text':'检查连接池日志。'}], 'tool_outcomes':[]}
    before = deepcopy(catalogue)
    schema = report_generation_schema(catalogue, DiagnosisDraft.model_json_schema())
    assert 'dependency_' not in json.dumps(schema)
    assert 'handbook_roles' not in local_report_prompt(catalogue)
    body = {'facts':[{'evidence_id':'alert:0','value':11.0,'unit':'count'}], 'conclusions':[
        {'kind':'method','conclusion_id':'method','statement':'检查连接池日志。','evidence_ids':[],
         'citations':[{'source_id':'payments#custom','quote':'检查连接池日志。'}],'gaps':[]},
        {'kind':'limitation','conclusion_id':'limitation','statement':'未查询日志，不能确诊。',
         'evidence_ids':[], 'citations':[{'source_id':'payments#custom','quote':'检查连接池日志。'}],
         'gaps':['未查询连接池日志；需服务负责人核查。']}]}
    assert generation_contract_issues(body, schema) == []
    # Passing generation shape is not semantic support or original overall approval.
    body['conclusions'][1]['conclusion_id'] = 'candidate'
    assert 'conclusion_id_mismatch:1' in generation_contract_issues(body, schema)
    assert catalogue == before
