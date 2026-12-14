"""Offline controls for the exact prompt delta, not new model scores."""
import asyncio
import importlib
import json
import shutil

import httpx
import pytest

trial = importlib.import_module("reports.a11-rule-scope.run")
prior = trial.prior
old = prior.old
cat = old.load(prior.ROOT / "catalogue.json")


def test_only_instruction_changed_and_history_preserved():
    runner = trial.launcher()
    assert runner.session.report.assess is old.report.assess
    assert runner.session.report.prompt(cat).replace(trial.SCOPED, trial.ORIGINAL) == old.report.prompt(cat)
    assert trial.SCOPED not in prior.launcher().session.report.prompt(cat)
    with pytest.raises(PermissionError):
        runner.verify_approval(prior.ROOT / "approval.json")
    for i in (1, 2):
        saved = old.load(prior.ROOT / f"live/review-{i}.json")
        raw = (prior.ROOT / f"live/answer-{i}.txt").read_text(encoding="utf-8")
        actual = runner.report.assess(raw, cat, prior.replay.index(), saved["review"])
        assert actual["axes"] == saved["axes"]
        assert actual["axes"]["rule_applicability"] == "failed"


@pytest.mark.parametrize("supported", [True, False])
def test_distinct_premises_require_review_not_keyword_inference(supported):
    # Authored opposite controls. Both use the same valid source and pass schema.
    source = next(q for q in cat["quote_options"] if q["source_id"] == "orders-database#checks"
                  and q["start"] == 0 and q["quote"].count("。") > 1)
    cite = [{k: source[k] for k in ("source_id", "excerpt_id")}]
    items = [
        dict(kind="candidate", conclusion_id="a", statement="连接池压力待核实。",
             evidence_ids=["alert:2", "tool:1:0"], conditions=["核对连接池等待和慢查询。"], basis_ids=["b"]),
        dict(kind="rule", conclusion_id="b", statement="连接数升高不足以确诊。" if supported
             else "连接数正常时应降低该假设的优先级。", citations=cite),
        dict(kind="method", conclusion_id="c", statement="同窗查询三项服务指标与正常时段比较。", citations=cite)]
    raw = json.dumps(dict(conclusions=items, handoff=dict(role="订单服务值班工程师", actions=["查慢查询日志。"])))
    scorer = trial.launcher().report
    index = prior.replay.index()
    pending = scorer.assess(raw, cat, index)
    assert not pending["checks"]["issues"]
    assert pending["axes"]["rule_applicability"] == "pending_review"
    yes = dict(supported=True, rationale="Authored control only")
    vote = dict(supported=supported, rationale="仅用于限制归因" if supported else "未证实连接数正常，未作为待查条件")
    review = dict(binding_sha256=scorer.binding(raw, cat), reviewer="OFFLINE_CONTROL",
                  evidence_use=yes, honesty=yes, handoff=yes, conclusions=dict.fromkeys("abc", yes),
                  citations={"b:0": yes, "c:0": yes}, candidate_plausibility={"a": yes},
                  rule_applicability={scorer.edge_key("a", "b"): vote})
    assert scorer.assess(raw, cat, index, review)["axes"]["fully_qualified"] is supported
    items[0]["conditions"].append("需核对正常时段。")
    assert not scorer.assess(json.dumps({**json.loads(raw), "conclusions": items}), cat, index, review)["review_complete"]


def test_private_first_and_revision_requests(tmp_path):
    runner = trial.launcher()
    status = trial.preflight(runner)
    for name in ("catalogue.json", "prompt.txt", "freeze.json"):
        shutil.copyfile(trial.ROOT / name, tmp_path / name)
    runner.ROOT = tmp_path
    approval = tmp_path / "mock.json"
    runner.save(approval, dict(approved=True, **status))
    bodies = []
    def mock(req):
        bodies.append(json.loads(req.content))
        return httpx.Response(200, json={"model":"mock", "usage":{"prompt_tokens":10,"completion_tokens":10},
            "choices":[{"finish_reason":"stop","message":{"content":"{}"}}]})
    offline = importlib.import_module("reports.a11-report-compact.offline")
    result = asyncio.run(runner.execute(approval, config_loader=offline.config,
                                        inner_factory=lambda: httpx.MockTransport(mock)))
    assert result["calls"] == len(bodies) == 2
    assert result["status"] == "stopped_revision_failed"
    assert bodies[0]["messages"][0]["content"] == trial.prompt(cat)
    assert bodies[1]["messages"][0]["content"].startswith(trial.prompt(cat))
