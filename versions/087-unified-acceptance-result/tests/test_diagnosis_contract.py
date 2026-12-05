import asyncio
import importlib
import json


def test_offline_real_tools_contract_and_budget_paths(tmp_path,monkeypatch):
    module=importlib.import_module('reports.diagnosis-contract-alignment.offline')
    monkeypatch.setattr(module,'ROOT',tmp_path)
    asyncio.run(module.main())
    result=json.loads((tmp_path/'verification.json').read_text(encoding='utf-8'))
    assert result['model_calls']==0
    assert result['default_prompt_byte_identical_to_original']
    assert result['three_categories_need_at_least_three_queries']
    assert result['current_fixture_dependency_times']==1
    assert json.loads((tmp_path/'current_two.json').read_text())['state']['stop_reason']=='tool_budget_exhausted'


def test_report_acceptance_and_original_record_are_not_relaxed():
    import ast
    from pathlib import Path
    import subprocess
    path=Path('app/investigation/report.py')
    old=subprocess.check_output(['git','show','63434f8:app/investigation/report.py']).decode('utf-8')
    def definitions(text):
        return {n.name:ast.get_source_segment(text,n) for n in ast.parse(text).body if hasattr(n,'name')}
    before,after=definitions(old),definitions(path.read_text(encoding='utf-8'))
    for name in ['assess_report','DiagnosisDraft','ReportReview','ReportFact','ReportConclusion']:
        assert before[name]==after[name]
