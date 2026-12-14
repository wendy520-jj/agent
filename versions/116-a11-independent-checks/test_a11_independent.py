import asyncio

import httpx
import pytest

from evaluations.independent_v1 import run as m


def test_pairing_and_actual_exposure(tmp_path):
    out = tmp_path / "mock"
    rows = asyncio.run(m.batch(out))
    labels = m.load(m.ROOT / "oracle.json")
    assert len(rows) == 24
    assert {(r["case"], r["arm"]) for r in rows} == {
        (case, arm) for case in labels for arm in ("dynamic", "fixed")}
    for row in rows:
        assert row["seen"] == [labels[row["case"]]["target"]]
        assert not row["failure"]
        folder = out / (row["case"]+"-"+row["arm"])
        result = m.load(folder/"result.json")
        assert not result["approval_granted"]
        assert result["compact_draft"]["attempts"][0]["assessment"]["axes"]["complete_report_contract"] == "pending_review"
        calls = m.load(folder/"paid-calls.json")
        assert len(calls) == (5 if row["arm"] == "dynamic" else 1)
        for call in calls:
            prompt = call["request"]["messages"][0]["content"]
            assert row["case"] not in prompt and "expected_dependency" not in prompt
    with pytest.raises(FileExistsError):
        asyncio.run(m.batch(out))


def test_unqueried_does_not_count_as_no_data():
    assert m.exposure({"evidence":[]}) == []
    assert m.exposure({"evidence":[dict(tool=m.DEP,availability="no_data",items=[])]}) == ["no_data"]


@pytest.mark.parametrize("calls,reserved,changed", [(96,"0",False),(1,"7.999",False),(0,"0",True)])
def test_stop_before_send(tmp_path,calls,reserved,changed):
    ledger = dict(calls=calls,reserved_cny=reserved,freeze="changed" if changed else m.fingerprint(),stop_reason=None)
    budget = m.SharedBudget(call_cap=6)
    budget.records.append(dict(prompt="probe",reserved_cny="0.08",phase="report"))
    def fail(request):
        pytest.fail("sent past limit")
    recorder = m.Recorder(tmp_path,budget,ledger,inner=httpx.MockTransport(fail))
    request = httpx.Request("POST",m.rec.ENDPOINT,json={"messages":[{"role":"user","content":"probe"}]})
    with pytest.raises(httpx.TransportError):
        asyncio.run(recorder.handle_async_request(request))
    assert ledger["stop_reason"] == ("integrity" if changed else "batch_budget")
    assert ledger["calls"] == calls
