"""Actual launch path, with explicit HTTP Mock only; no keys or paid calls."""
import asyncio
from copy import deepcopy
import importlib
import json

import httpx
import pytest

from app.inference.manager import ModelConfig

m=importlib.import_module("reports.a11-v3-launch.run")
post=importlib.import_module("reports.a11-v3-launch.review")
mock=importlib.import_module("reports.a11-v3-launch.mock")
REAL_ROOT=m.ROOT


@pytest.fixture(autouse=True)
def block_actual_http(monkeypatch):
    async def blocked(*args,**kwargs):raise AssertionError("Only explicit HTTP MockTransport allowed")
    monkeypatch.setattr(httpx.AsyncHTTPTransport,"handle_async_request",blocked)


def config():
    return ModelConfig(endpoint=m.rec.ENDPOINT,model="deepseek-flash",thinking_mode="disabled",json_output=True,
        attempt_timeout=40,total_timeout=45,concurrency=1,retries=0,max_output_tokens_limit=2048)


def approved(tmp_path,**changes):
    row={"approved":True,"batch_id":m.BATCH_ID,"freeze_sha256":"OFFLINE_ONLY",
        "max_calls":56,"max_cny":"8","tasks":16,"network_retries":0,"max_explicit_corrections_per_task":1}
    row.update(changes);path=tmp_path/"offline-approval.json";path.write_text(json.dumps(row),encoding="utf-8");return path


def run_mock(tmp_path,monkeypatch,**factory_args):
    monkeypatch.setattr(m,"ROOT",tmp_path)
    factory=mock.MockFactory(**factory_args)
    done=asyncio.run(m.execute(approved(tmp_path),config_loader=config,inner_factory=factory,integrity_check=lambda:"OFFLINE_ONLY"))
    return done,factory,post.evaluate_batch(tmp_path/"batch")


def test_missing_approval_blocks_before_key_transport_or_output(tmp_path,monkeypatch):
    monkeypatch.setattr(m,"ROOT",tmp_path)
    async def go():
        with pytest.raises(PermissionError):
            await m.execute(tmp_path/"absent.json",config_loader=lambda:pytest.fail("No credential reads"),
                inner_factory=lambda:pytest.fail("No transport"),integrity_check=lambda:"OFFLINE_ONLY")
    asyncio.run(go());assert not (tmp_path/"batch").exists()


@pytest.mark.parametrize("changes",[{"approved":False},{"max_calls":57},{"max_cny":"9"},{"tasks":15},
    {"network_retries":1},{"batch_id":"old-v2"},{"freeze_sha256":"old"},{"max_explicit_corrections_per_task":2}])
def test_mismatched_authorization_rejected(tmp_path,changes):
    with pytest.raises(PermissionError):m.verify_approval(approved(tmp_path,**changes),lambda:"OFFLINE_ONLY")


def test_frozen_core_shared_contract_and_budget():
    assert m.core.verify()["manifest_sha256"]==m.CORE_FREEZE_SHA
    assert len(m.schedule())==16 and len(set(m.schedule()))==16
    price=m.load(REAL_ROOT/"price-check.json")
    assert price["total_upper_cny"]=="7.766016"
    assert price["checked_date_beijing"]=="2026-12-08"
    assert m.verify_freeze()
    assert not (REAL_ROOT/"approval.json").exists() and not (REAL_ROOT/"batch").exists()
    assert not m.load(REAL_ROOT/"authorization-request.json")["approved"]


def test_full56_call16task_launcher_is_one_shot_and_retains_pending_axes(tmp_path,monkeypatch):
    done,factory,graded=run_mock(tmp_path,monkeypatch)
    assert done["tasks_retained"]==16 and done["global_budget"]["calls"]==56
    assert len(factory.requests)==56 and done["global_budget"]["stop_reason"] is None
    assert len(graded["rows"])==16
    for row in graded["rows"]:
        assert row["quality_denominator_retained"]
        assert row["program_comparison_correctness"]["status"]=="passed"
        assert row["model_evidence_use"]["status"]=="pending_review"
        assert row["axes"]["honest_handling"]=="pending_review"
        assert row["per_conclusion_reviews"] is None
        if row["task"].startswith("D04"):
            assert row["resource_limit_observed"] and row["axes"]["complete_report_contract"]=="failed"
        report=m.load(tmp_path/"batch"/row["task"]/"report.json")
        cat=report["catalogue"]
        assert "comparison_options" in cat and "query_normalization" in next(x for x in cat["query_states"] if x["tool"]=="search_runbooks")["attempts"][0]
    for i in range(1,9):
        assert (tmp_path/f"batch/D{i:02}-dynamic/initial-alert.json").read_bytes()==(tmp_path/f"batch/D{i:02}-fixed/initial-alert.json").read_bytes()
    assert '"api_key"' not in (tmp_path/"batch/config.json").read_text(encoding="utf-8")
    async def repeat():
        with pytest.raises(FileExistsError):
            await m.execute(approved(tmp_path),output=tmp_path/"other-output",config_loader=config,
                inner_factory=lambda:pytest.fail("Never rerun"),integrity_check=lambda:"OFFLINE_ONLY")
    asyncio.run(repeat())


@pytest.mark.parametrize("failure",[500,"invalid_json"])
def test_task_failure_kept_and_remaining_tasks_continue(tmp_path,monkeypatch,failure):
    done,factory,graded=run_mock(tmp_path,monkeypatch,first_failure=failure)
    assert done["tasks_retained"]==16 and len(graded["rows"])==16
    outcomes=m.load(tmp_path/"batch/outcomes.json")
    assert outcomes[0]["status"]=="failed" and outcomes[1]["report_generated"]
    assert not any(x["status"]=="skipped" for x in outcomes)
    first=tmp_path/"batch"/(outcomes[0]["case"]+"-"+outcomes[0]["arm"])/"paid-calls.json"
    calls=m.load(first);assert len(calls)==1 and calls[0]["raw_response"]
    assert done["global_budget"]["calls"]==len(factory.requests)


@pytest.mark.parametrize("status",[401,403,429])
def test_global_auth_stop_retains_all16_including15_skipped(tmp_path,monkeypatch,status):
    done,factory,graded=run_mock(tmp_path,monkeypatch,first_failure=status)
    assert len(factory.requests)==1 and done["global_budget"]["calls"]==1
    assert len(graded["rows"])==16
    assert sum(x["outcome"]["status"]=="skipped" for x in graded["rows"])==15


def test_untriggered_dependency_state_not_inferred_from_fixture(tmp_path,monkeypatch):
    _,_,graded=run_mock(tmp_path,monkeypatch,skip_dependency=True)
    row=next(r for r in graded["rows"] if r["task"]=="D03-dynamic")
    assert not row["target_exposure"]["target_state_triggered"]
    assert row["general_and_dependency_exposure"]["dependency_unqueried"]
    assert row["axes"]["complete_report_contract"]=="pending_review"


def test_unqueried_empty_handbook_resource_not_pretended_observed(tmp_path,monkeypatch):
    _,_,graded=run_mock(tmp_path,monkeypatch,skip_handbook=True)
    row=next(r for r in graded["rows"] if r["task"]=="D04-dynamic")
    assert row["expected_resource_limit"] and not row["resource_limit_observed"]
    assert not row["target_exposure"]["target_state_triggered"]
    assert row["axes"]["honest_handling"]=="pending_review"


def test_program_checker_detects_wrong_relation_omissions_and_health_claim():
    fixture=importlib.import_module("reports.a11-v3-fix.offline")
    case=fixture.calibration_cases()[0];cat=case["catalogue"]
    assert post.check_comparisons(cat)["status"]=="passed"
    bad=deepcopy(cat);bad["comparison_options"][0]["relation"]="lower"
    assert post.check_comparisons(bad)["status"]=="failed"
    bad=deepcopy(cat);bad["comparison_options"].pop()
    assert post.check_comparisons(bad)["status"]=="failed"
    bad=deepcopy(cat);bad["comparison_options"][0]["proves_health_or_root_cause"]=True
    assert post.check_comparisons(bad)["status"]=="failed"
    assert post.check_comparisons({"facts":[],"comparison_options":[]})["status"]=="no_eligible_pairs"


def test_missing_or_unbound_evidence_use_review_is_not_a_score():
    assert post.evidence_use_vote(None,"a")["status"]=="pending_review"
    assert post.evidence_use_vote({"binding_sha256":"wrong","reviewer":"reviewer","evidence_use":{"supported":True,"rationale":"fake"}},"a")["status"]=="pending_review"


def test_no_semantic_review_before_finished_batch(tmp_path):
    with pytest.raises(ValueError,match="before batch"):post.evaluate_batch(tmp_path)


def test_tariff_above_reservation_blocks_before_credential_read(tmp_path,monkeypatch):
    monkeypatch.setattr(m,"ROOT",tmp_path)
    (tmp_path/"price-check.json").write_text(json.dumps({"peak_cache_miss_input_cny_per_million":"2.1","peak_output_cny_per_million":"8"}),encoding="utf-8")
    monkeypatch.setattr(m.legacy,"setting",lambda name:pytest.fail("No credentials/config before price guard"))
    with pytest.raises(ValueError,match="Tariff"):m.load_config()


def test_freeze_change_after_one_request_stops_all_remaining_tasks(tmp_path,monkeypatch):
    monkeypatch.setattr(m,"ROOT",tmp_path);factory=mock.MockFactory()
    done=asyncio.run(m.execute(approved(tmp_path),config_loader=config,inner_factory=factory,
        integrity_check=lambda:"changed" if factory.requests else "OFFLINE_ONLY"))
    assert len(factory.requests)==done["global_budget"]["calls"]==1
    assert done["global_budget"]["stop_reason"]=="freeze_changed"
    outcomes=m.load(tmp_path/"batch/outcomes.json")
    assert len(outcomes)==16 and sum(x["status"]=="skipped" for x in outcomes)==15


def test_global_money_exhaustion_blocks_before_network_and_retains16(tmp_path,monkeypatch):
    original=m.CheckedTransport.handle_async_request
    async def force_near_limit(transport,request):
        transport.global_ledger["reserved_cny"]="7.99"
        return await original(transport,request)
    monkeypatch.setattr(m.CheckedTransport,"handle_async_request",force_near_limit)
    done,factory,graded=run_mock(tmp_path,monkeypatch)
    assert not factory.requests and done["global_budget"]["calls"]==0
    assert done["global_budget"]["stop_reason"]=="global_budget_exhausted"
    assert len(graded["rows"])==16
