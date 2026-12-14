import asyncio
import importlib
import json
import shutil
from decimal import Decimal

import httpx
import pytest

trial = importlib.import_module("reports.a11-method-trial.run")
offline = importlib.import_module("reports.a11-report-compact.offline")


def test_private_runtime_and_readiness():
    runner = trial.launcher()
    assert runner is not trial.old and runner.ROOT != trial.old.ROOT
    assert runner.PLAN_ID != trial.old.PLAN_ID
    assert runner.AliasRunbookRetriever.from_directory().corpus_sha256 != trial.old.AliasRunbookRetriever.from_directory().corpus_sha256
    status = trial.preflight(runner)
    assert status["first_input_upper"] == 28884
    with pytest.raises(PermissionError):
        runner.verify_approval(trial.old.ROOT / "approval.json")


def test_recorded_body_and_single_revision(tmp_path, monkeypatch):
    async def blocked(*args, **kwargs):
        raise AssertionError("Network prohibited")
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", blocked)
    runner = trial.launcher()
    status = trial.preflight(runner)
    for filename in ("freeze.json", "catalogue.json", "prompt.txt"):
        shutil.copyfile(trial.ROOT / filename, tmp_path / filename)
    runner.ROOT = tmp_path
    approval = tmp_path / "mock.json"
    runner.save(approval, dict(approved=True, **status))
    cat = runner.load(tmp_path / "catalogue.json")
    quote = next(q for q in cat["quote_options"] if q["source_id"] == "orders-downstream#checks" and q["start"] == 0 and q["quote"].count("。") == 1)
    draft = {"conclusions": [{"kind": "method", "statement": "同窗查询并对齐依赖耗时和订单总延迟。", "conclusion_id": "m",
             "citations": [{k: quote[k] for k in ("source_id", "excerpt_id")}]}],
             "handoff": {"role": "订单服务值班SRE", "actions": ["核对调用链。"]}}
    bodies = []
    def mock(request):
        bodies.append(json.loads(request.content))
        text = "{}" if len(bodies) == 1 else json.dumps(draft, ensure_ascii=False)
        return httpx.Response(200, json={"model": "offline", "usage": {"prompt_tokens": 10, "completion_tokens": 10},
            "choices": [{"finish_reason": "stop", "message": {"content": text}}]})
    kwargs = dict(config_loader=offline.config, inner_factory=lambda: httpx.MockTransport(mock))
    result = asyncio.run(runner.execute(approval, **kwargs))
    assert result["calls"] == len(bodies) == 2 and result["revision_used"]
    assert result["status"] == "awaiting_independent_review_after_revision"
    assert bodies[0]["messages"] == [{"role": "user", "content": runner.report.prompt(cat)}]
    for body in bodies:
        assert body["max_tokens"] == 2048 and body["thinking"]["type"] == "disabled"
        assert quote["quote"] in body["messages"][0]["content"]
    ledger = runner.load(tmp_path / "live/global-budget.json")
    assert Decimal(ledger["reserved_cny"]) <= Decimal(".30")
    assert not runner.load(tmp_path / "live/user-view.json")["verification"]["axes"]["fully_qualified"]
    with pytest.raises(FileExistsError):
        asyncio.run(runner.execute(approval, **kwargs))
    assert len(bodies) == 2
    assert trial.preflight(trial.launcher()) == status
