"""Read saved batch results; no live calls or output repair."""
from decimal import Decimal
import hashlib
import importlib
import json
from pathlib import Path

from app.investigation.report import assess_report
from app.rag.retrieval import RunbookRetriever

ROOT=Path('reports/a11-multicase')
s=importlib.import_module('reports.a11-multicase.summarize')


def load(path):return json.loads(path.read_text(encoding='utf-8'))


def test_frozen_inputs_and_all_raw_results_unchanged_after_batch():
    frozen=load(ROOT/'freeze.json');integrity=load(ROOT/'post-batch/integrity.json')
    assert all(hashlib.sha256(Path(p).read_bytes()).hexdigest()==h for p,h in frozen['files'].items())
    assert all(hashlib.sha256(Path(p).read_bytes()).hexdigest()==h for p,h in integrity['raw_file_sha256'].items())
    calls=[]
    for case in ['N01','N02','N03','N04']:
        assert (ROOT/f'batch/{case}-dynamic/initial-alert.json').read_bytes()==(ROOT/f'batch/{case}-fixed/initial-alert.json').read_bytes()
        for arm in ['dynamic','fixed']:
            folder=ROOT/'batch'/(case+'-'+arm)
            rows=load(folder/'paid-calls.json');calls.extend(rows)
            assert len(rows)<=5
            assert all('EVALUATOR_ONLY_CANARY' not in json.dumps(r['request']) for r in rows)
            assert all(r['model_call']['attempts']==1 for r in load(folder/'budget.json')['records'])
    assert len(calls)==load(ROOT/'batch/finished.json')['global_budget']['calls']==21
    assert Decimal(load(ROOT/'batch/budget.json')['reserved_cny'])<=4


def test_original_assessor_and_strict_failures_are_reproducible():
    retriever=RunbookRetriever.from_directory()
    for p in (ROOT/'batch').iterdir():
        if not p.is_dir():continue
        report=load(p/'diagnosis.json');review=load(ROOT/f'post-batch/{p.name}-review.json')
        score=assess_report(report['raw_output'],report['catalogue'],retriever,review)
        assert score==load(ROOT/f'post-batch/{p.name}-scored.json')
    d=load(ROOT/'batch/N01-dynamic/diagnosis.json')
    assert str(d['catalogue']['facts'][-1]['value'])=='95.55000000000001'
    assert str(d['checks']['parsed']['facts'][-1]['value'])=='95.55'
    assert not d['checks']['integrity_passed']
    for case in ['N02-fixed','N03-fixed']:
        assert any(c['error_code']=='quote_not_in_source' for c in load(ROOT/f'batch/{case}/diagnosis.json')['checks']['citation_checks'])
    metrics=s.summarize()
    assert metrics==load(ROOT/'post-batch/metrics.json')
    assert metrics['arms']['dynamic']['task_passed']==1 and metrics['arms']['fixed']['task_passed']==0
    assert metrics['total_calls']==21 and not metrics['development_case_included_in_denominator']


def test_missing_report_and_unknown_usage_are_not_dropped_or_counted_as_free(tmp_path,monkeypatch):
    monkeypatch.setattr(s,'ROOT',tmp_path)
    (tmp_path/'batch').mkdir();(tmp_path/'post-batch').mkdir()
    (tmp_path/'batch/finished.json').write_text('{}')
    verdicts=[]
    for arm in ['dynamic','fixed']:
        name='Z-'+arm;folder=tmp_path/'batch'/name;folder.mkdir()
        (folder/'outcome.json').write_text(json.dumps({'arm':arm,'case':'Z','report_generated':False,'elapsed_seconds':1,'corrections':0}))
        (folder/'paid-calls.json').write_text(json.dumps([{'usage':None,'reserved_cny':'.1'}]))
        verdicts.append({'run':name,'task_passed':False,'report_assess_passed':False,'handoff_passed':False,'query_state_accurate':False})
    (tmp_path/'post-batch/task-verdicts.json').write_text(json.dumps(verdicts))
    result=s.summarize()
    assert len(result['runs'])==2
    for row in result['runs']:
        assert not row['report_generated'] and not row['structure_passed']
        assert row['usage_unknown_calls']==1 and row['token_totals_are_lower_bounds']
        assert Decimal(row['estimated_cny_peak_no_cache'])==Decimal('.1')
        assert row['facts_total']==row['citations_total']==0
