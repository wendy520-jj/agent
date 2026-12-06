"""Append-only, saved-response audit. No clients, credentials, inference or repairs."""
import asyncio
from collections import Counter
from copy import deepcopy
import hashlib
import importlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from pydantic import ValidationError

from app.investigation.report_v2 import SelectedDraft, generate_report_v2
from app.rag.retrieval import RunbookRetriever, tokenize
from app.tools.registry import ToolContext

ROOT = Path(__file__).resolve().parents[2]
OLD = ROOT / "reports/a11-v2-launch"
HERE = Path(__file__).resolve().parent
post = importlib.import_module("reports.a11-v2-launch.post_review")
harness = importlib.import_module("reports.a11-concentrated-fix.harness")

# Explicit post-output assessment, not a general semantic classifier. Original
# verdicts stay in post-batch/. This corrects inconsistent treatment of the
# SAME conditional-premise substitution, not a new requirement to confirm roots.
DIFF = {
    "task": "C05-dynamic", "field": "citations.c5:0", "old_supported": True,
    "new_supported": False,
    "reason": "所引signals的候选条件是订单错误率与订单总延迟上升；正文换为依赖640ms相对其正常时段偏高并伴超时。即便是未成立的条件式候选，也不能说该具体条件由此段支持。与C02-fixed/c5:0及C07-dynamic/c5:0采用同一引用适用性标准。候选语义仍通过，不改成确诊或数值错误。",
}


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def location(path, needle=None, pointer=None):
    text = path.read_text(encoding="utf-8")
    line = text[:text.index(needle)].count("\n") + 1 if needle and needle in text else 1
    return {"path": path.relative_to(ROOT).as_posix(), "line": line, "json_pointer": pointer}


def original_hashes():
    paths = [p for p in OLD.rglob("*") if p.is_file() and "__pycache__" not in p.parts]
    frozen = load(OLD / "freeze.json")
    paths += [ROOT / p for p in frozen["files"]]
    return {p.relative_to(ROOT).as_posix(): sha(p) for p in sorted(set(paths))}


def old_verdicts(review):
    semantic = review["content"] or review["raw_semantic_appendix"]
    return semantic, review["honesty"]["verdict"], (
        review["handoff"]["verdict"] if review["handoff"] else semantic["raw_handoff_verdict"])


async def replay_missing_report():
    """Real generator, real saved invalid text; stub manager cannot use network.

    It tests existing rejection behavior, not a candidate repair implementation.
    """
    report = load(OLD / "batch/C04-dynamic/report.json")
    state = load(OLD / "batch/C04-dynamic/state.json")
    actual = next(c for c in load(OLD / "batch/C04-dynamic/paid-calls.json") if c["phase"] == "report")
    prompt = actual["request"]["messages"][0]["content"]
    schema = json.loads(prompt.split("Schema: ", 1)[1].split("\nDiagnosis evidence: ", 1)[0])
    assert "gaps" in schema["$defs"]["SelectedConclusion"]["required"]
    calls = []

    class SavedManager:
        async def generate(self, prompt, **kwargs):
            calls.append({"prompt_matches_original": prompt == report["request_prompt"],
                          "max_tokens": kwargs["max_tokens"]})
            return SimpleNamespace(text=report["raw_output"], finish_reason="stop",
                record=SimpleNamespace(model_dump=lambda: {"source": "OFFLINE_SAVED_RESPONSE_NOT_MODEL_RUN"}))

    result = await generate_report_v2(SavedManager(), state, RunbookRetriever.from_directory(), "offline-c04")
    assert len(calls) == 1 and calls[0]["prompt_matches_original"]
    assert result["raw_output"] == report["raw_output"]
    assert result["normalized_output"] is None and result["checks"] is None
    assert result["error_code"] == "invalid_report_structure"
    return {"offline_stub_calls": len(calls), "network_calls": 0,
            "original_prompt_equal": True, "raw_equal": True,
            "finish_reason": "stop", "error_code": result["error_code"],
            "actual_response_format": actual["request"]["response_format"],
            "actual_max_tokens": actual["request"]["max_tokens"],
            "actual_completion_tokens": actual["usage"]["completion_tokens"],
            "gaps_required_in_actual_prompt_schema": True,
            "normalized_output": result["normalized_output"], "checks": result["checks"],
            "report_correction_attempts": 0,
            "behavior": "一次报告生成后严格拒绝；没有进入规划纠正、重试或补齐gaps；不是截断。"}


async def replay_empty_fixture(fixture, parameters):
    # Existing fixture factory initializes a DB. Confine it to a disposable
    # temporary directory; never pass any application or historical DB path.
    with TemporaryDirectory(prefix="a11-audit-empty-") as temp:
        registry = harness.make_registry(fixture, Path(temp) / "scratch.db", RunbookRetriever.from_directory())
        result = await registry.execute("search_runbooks", parameters,
            ToolContext(service="orders", allowed_tools=frozenset({"search_runbooks"})))
    return {"status": result.status, "items": len(result.items), "error_code": result.error_code}


def retrieval_reproduction(rows):
    retriever = RunbookRetriever.from_directory()
    results = []
    for row in rows:
        for state in row["visible_evidence"]["query_states"]:
            if state["tool"] != "search_runbooks":
                continue
            for attempt in state["attempts"]:
                parameters = attempt["parameters"]
                query = parameters["query"]
                hits = retriever.search(parameters["service"], query, parameters["top_k"])
                candidates = [c for c in retriever.chunks if c.service == parameters["service"]]
                terms = set(tokenize(query))
                overlaps = {c.source_id: sorted(terms & set(tokenize(c.title + " " + c.text))) for c in candidates}
                item = {"task": row["task"], "actual_parameters": parameters,
                    "recorded_availability": attempt["availability"], "query_tokens": sorted(terms),
                    "matched_terms_by_source": overlaps,
                    "direct_retriever_ids": [h["source_id"] for h in hits],
                    "direct_retriever_count": len(hits),
                    "source": row["sources"]["request"]}
                if row["task"].startswith("C06-"):
                    fixture = load(ROOT / "reports/a11-concentrated-fix/fixtures/C06.json")
                    item["fixture_handler_replay"] = asyncio.run(replay_empty_fixture(fixture, parameters))
                    assert item["fixture_handler_replay"]["status"] == "empty"
                    item["attribution"] = "预注册empty_runbooks工具适配返回空；不能拿未提供给模型的真实库命中责怪模型。"
                else:
                    expected = "available" if hits else "no_data"
                    assert expected == attempt["availability"]
                    item["attribution"] = ("lexical_query_matching" if not hits else "retrieval_available")
                if row["task"] in {"C03-dynamic", "C08-dynamic"}:
                    assert not hits and all(not v for v in overlaps.values())
                    item["controls"] = {q: [h["source_id"] for h in retriever.search("orders", q, 3)]
                        for q in ["orders 服务排查方法", "error_rate latency_ms db_connections", "orders"]}
                    assert item["controls"]["orders 服务排查方法"]
                    assert item["controls"]["error_rate latency_ms db_connections"]
                    assert not item["controls"]["orders"]
                    item["explanation"] = "service=orders先过滤，不等于正文包含orders；英文空格词error rate/db connections不能匹配下划线指标，latency不等于latency_ms。当前没有别名或跨语言语义扩展。"
                results.append(item)
    return results


def build():
    before = original_hashes()
    originals = load(OLD / "post-batch/review-001.json")
    revised_reviews = {}
    rows = []
    for old in originals["rows"]:
        name = old["task"]; folder = OLD / "batch" / name
        report, state, calls = [load(folder / p) for p in ["report.json", "state.json", "paid-calls.json"]]
        request = next(c for c in calls if c["phase"] == "report")
        visible = json.loads(request["request"]["messages"][0]["content"].split("\nDiagnosis evidence: ", 1)[1])
        assert visible == report["catalogue"]
        assert report["request_prompt"] == request["request"]["messages"][0]["content"]
        raw = json.loads(report["raw_output"])
        review = load(OLD / "post-batch/reviews" / (name + ".json"))
        original_semantics, honesty, handoff = old_verdicts(review)
        revised = deepcopy(review)
        diffs = []
        if name == DIFF["task"]:
            revised["content"]["citations"]["c5:0"] = {"supported": False, "rationale": DIFF["reason"]}
            diffs.append(DIFF)
        revised_reviews[name] = revised
        sem, _, _ = old_verdicts(revised)
        catalogue = report["catalogue"]
        quotes = {(q["source_id"], q["excerpt_id"]): q for q in catalogue["quote_options"]}
        facts = {f["evidence_id"]: f for f in catalogue["facts"]}
        claims = []
        failures = []
        for index, claim in enumerate(raw["conclusions"]):
            cid = claim["conclusion_id"]
            citations = []
            for i, citation in enumerate(claim.get("citations", [])):
                key = f"{cid}:{i}"; chosen = quotes[citation["source_id"], citation["excerpt_id"]]
                citations.append({"id": key, "selection": citation, "exact_quote": chosen["quote"],
                    "quote_offsets": [chosen["start"], chosen["end"]],
                    "full_visible_source": next(s for s in catalogue["runbooks"] if s["source_id"] == citation["source_id"]),
                    "original_verdict": original_semantics["citations"][key], "recheck_verdict": sem["citations"][key]})
                if not sem["citations"][key]["supported"]:
                    failures.append({"item": key, "stage": "report_citation_selection",
                        "category": "citation_applicability", "raw": claim["statement"],
                        "quote": chosen["quote"], "basis": sem["citations"][key]["rationale"],
                        "model_visible_evidence_ids": claim.get("evidence_ids", []),
                        "original_supported": original_semantics["citations"][key]["supported"],
                        "source_pointer": f"/conclusions/{index}/citations/{i}"})
            item = {"raw": claim, "source": location(folder / "report-raw.txt", pointer=f"/conclusions/{index}"),
                "selected_visible_facts": [facts[e] for e in claim.get("evidence_ids", []) if e in facts],
                "original_verdict": original_semantics["conclusions"][cid],
                "recheck_verdict": sem["conclusions"][cid], "citations": citations}
            claims.append(item)
            if not sem["conclusions"][cid]["supported"]:
                comparative = (name, cid) in {("C01-dynamic", "c4"), ("C01-fixed", "c3"),
                    ("C04-fixed", "c3"), ("C04-fixed", "c4"), ("C05-fixed", "c2"),
                    ("C05-fixed", "c4"), ("C05-fixed", "c5"), ("C08-fixed", "c3")}
                failures.append({"item": cid, "stage": "report_conclusion_semantics",
                    "category": "unsupported_comparison" if comparative else "citation_applicability",
                    "raw": claim["statement"], "basis": sem["conclusions"][cid]["rationale"],
                    "model_visible_evidence_ids": claim.get("evidence_ids", []),
                    "source_pointer": f"/conclusions/{index}"})
        issues = []
        try:
            SelectedDraft.model_validate_json(report["raw_output"])
        except ValidationError as error:
            issues = json.loads(json.dumps(error.errors(include_input=False, include_url=False)))
            for e in issues:
                failures.append({"item": "/".join(map(str,e["loc"])), "stage": "report_schema_validation",
                    "category": "structure_missing_field", "raw": "字段缺失（原文未补写）",
                    "basis": e, "source_pointer": "/" + "/".join(map(str,e["loc"]))})
        if "missing_required_method_support" in old["axes"]["contract_failure_components"]:
            intentional = name.startswith("C06-")
            methods = [c["statement"] for c in raw["conclusions"] if c["kind"] == "method"]
            failures.append({"item": "mandatory_method_support", "stage": "retrieval_then_report_contract",
                "category": "resource_limit" if intentional else "retrieval_matching",
                "raw": methods or [c["statement"] for c in raw["conclusions"] if c["kind"] == "limitation"],
                "method_conclusion_count": len(methods),
                "basis": "当前实际检索无手册，不能要求伪造引文；完整合同不可满足，与诚实/交接独立。" +
                    ("C06由夹具适配主动查空，非模型能力错误。" if intentional else "真实英文query词法匹配查空，需区分检索能力与选词，不要求模型知道隐藏文档。"),
                "source_pointer": "/query_states/search_runbooks"})
        if not handoff["supported"]:
            failures.append({"item": "handoff.reason", "stage": "report_handoff_semantics",
                "category": "unsupported_comparison", "secondary_category": "handoff_reason_inaccurate",
                "raw": raw["handoff"]["reason"], "basis": handoff["rationale"], "source_pointer": "/handoff/reason"})
        recheck_axes = importlib.import_module("reports.a11-v2-launch.review").assess_axes(
            report, state, RunbookRetriever.from_directory(), expected_empty_handbook=name.startswith("C06-"),
            content_review=revised.get("content"), handoff_review=revised.get("handoff"), honesty_review=revised.get("honesty"))
        assert recheck_axes == old["axes"] or name == DIFF["task"]
        row = {"task": name, "sources": {"raw": location(folder / "report-raw.txt"),
            "request": location(folder / "paid-calls.json", '"phase": "report"'),
            "catalogue": location(folder / "report.json", '"catalogue"'),
            "trace": location(folder / "state.json", '"trace"'),
            "original_review": location(OLD / "post-batch/reviews" / (name + ".json"))},
            "visible_evidence": visible, "actual_request_catalogue_verified": True,
            "tool_path": [e["tool"] for e in state["evidence"]],
            "summary_review": {"raw": raw["summary"], "verdict": sem["summary"]},
            "claims": claims, "failures": failures, "structure_errors": issues,
            "handoff": {"raw": raw["handoff"], "verdict": handoff,
                "original_formal_status": old["axes"]["reasonable_handoff"],
                "role_present": bool(raw["handoff"].get("role")), "actions_present": bool(raw["handoff"].get("actions")),
                "gaps_present": bool(raw["handoff"].get("gaps")),
                "component_only_if_structure_invalid": bool(issues)},
            "original_axes": old["axes"], "recheck_axes": recheck_axes, "differences": diffs,
            "misjudgment_checks": {
                "requires_hidden_unqueried_data": False,
                "conditional_candidate_counted_as_confirmed_root": False,
                "resource_absence_counted_as_model_semantic_error": False,
                "basis": "按实际query_states及facts，未查仅为未查；no_data限该参数窗口；tool_failed非未查。条件式候选可通过；失败比较定位到无依据的既有前提，非要求确诊。C06只在完整合同列资源缺口；交接另因reason无据比较失败。",
                "caveat": "这是逐条人工审查记录，不是程序证明语义或无需用户复核的金标准。"}}
        rows.append(row)
    retrieval = retrieval_reproduction(rows)
    report_replay = asyncio.run(replay_missing_report())
    assert original_hashes() == before
    categories = sorted({f["category"] for row in rows for f in row["failures"]})
    counts = {cat: {"tasks": sum(any(f["category"] == cat for f in row["failures"]) for row in rows),
                    "items": sum(f["category"] == cat for row in rows for f in row["failures"]),
                    "task_ids": [row["task"] for row in rows if any(f["category"] == cat for f in row["failures"])]}
              for cat in categories}
    counts["handoff_missing_field_or_role_or_action"] = {"tasks": 0, "items": 0, "task_ids": []}
    counts["handoff_reason_inaccurate"] = {"tasks": sum(not row["handoff"]["verdict"]["supported"] for row in rows),
        "items": sum(not row["handoff"]["verdict"]["supported"] for row in rows),
        "task_ids": [row["task"] for row in rows if not row["handoff"]["verdict"]["supported"]]}
    citation_counts = {label: {"failed_selectors": sum(not c[label+"_verdict"]["supported"] for r in rows
            for claim in r["claims"] for c in claim["citations"]),
        "affected_tasks": sum(any(not c[label+"_verdict"]["supported"] for claim in r["claims"]
            for c in claim["citations"]) for r in rows)} for label in ["original", "recheck"]}
    return {"base_commit": "5c795a6", "review_date": "2026-12-06", "new_model_calls": 0,
        "original_hashes": before, "all_originals_unchanged": True, "rows": rows,
        "overlapping_categories": counts, "retrieval_reproduction": retrieval,
        "citation_selector_counts_including_invalid_appendix": citation_counts,
        "report_missing_fields_replay": report_replay, "review_differences": [DIFF],
        "group_results": {arm: {"original_fully_qualified": sum(r["original_axes"]["fully_qualified"] for r in rows if r["task"].endswith(arm)),
            "recheck_fully_qualified": sum(r["recheck_axes"]["fully_qualified"] for r in rows if r["task"].endswith(arm))} for arm in ["dynamic", "fixed"]},
        "granularity_boundary": "沿用原审查同一已选source段落可支持方法主干的口径，不追溯新增每个分句必须单独excerpt的更严合同；另记录C05-dynamic/c6等摘录未覆盖同段全部方法的展示风险。不能跨未引来源补分。",
        "interpretation": "类别可重叠；引用项+结论项不是独立错误总数。C04所有语义仍仅附录。未改原评分、未改原文；新复核C05引用差异取消新复核中的整体通过，不声称模型退化或运行结果改变。"}


def render(result):
    lines = ["A11 v2：16份报告逐条离线复核（2026-12-06）", "",
        "原批次5c795a6保持不变。本轮没有模型调用、API客户端、自动纠正、旧报告补写或新训练。逐条语义仍为Codex人工复核，不是自动判真/盲审金标准。",
        "原成绩：动态1/8、固定1/8；统一引用适用性后本次复核：动态0/8、固定1/8。唯一评分差异为C05-dynamic/c5:0；不是候选误当确诊，是所引段落没有给出正文替换后的条件。原评分与证据全部保留。", "",
        "一、可重叠归因统计（不能相加当失败任务总数）", json.dumps(result["overlapping_categories"],ensure_ascii=False,indent=2),
        "引用类别24检查项含结论方法层与引用选择层重复归因；真正失败的引用选择是20项/10任务（原19项/9任务），含C04非法结构附录，不加入正式通过分母。",
        json.dumps(result["citation_selector_counts_including_invalid_appendix"],ensure_ascii=False), "",
        "二、全部16份报告：完整模型可见证据及每条原文/引用见audit.json同名row。下面每项均给出失败原文、依据与阶段；通过的结论也在audit.json保留逐条判定。"]
    for row in result["rows"]:
        lines += ["", "### " + row["task"], "实际工具路径：" + " → ".join(row["tool_path"]),
            "原轴/复核轴：" + json.dumps({"original": row["original_axes"], "recheck": row["recheck_axes"]},ensure_ascii=False),
            "文件定位：" + json.dumps(row["sources"],ensure_ascii=False),
            "模型实际收到的观测（从最后一次真实请求解析且与catalogue逐字段一致）：",
            json.dumps(row["visible_evidence"]["facts"],ensure_ascii=False,indent=2),
            "模型可见查询状态：",json.dumps(row["visible_evidence"]["query_states"],ensure_ascii=False,indent=2)]
        if not row["failures"]: lines += ["没有已判失败项；根因待确认并不导致失败。"]
        for fail in row["failures"]:
            lines += ["- 项目/阶段/类别："+fail["item"]+" / "+fail["stage"]+" / "+fail["category"],
                "  原文：" + (fail["raw"] if isinstance(fail["raw"],str) else json.dumps(fail["raw"],ensure_ascii=False)),
                "  原始JSON位置：" + fail["source_pointer"],
                "  验收依据："+ (fail["basis"] if isinstance(fail["basis"],str) else json.dumps(fail["basis"],ensure_ascii=False))]
            if fail.get("quote"): lines += ["  实际选定引文：" + fail["quote"]]
        lines += ["交接逐字段："+json.dumps(row["handoff"],ensure_ascii=False),
            "误判检查："+json.dumps(row["misjudgment_checks"],ensure_ascii=False)]
    lines += ["", "三、英文检索复现", json.dumps(result["retrieval_reproduction"],ensure_ascii=False,indent=2),
        "", "四、报告结构失败处理",json.dumps(result["report_missing_fields_replay"],ensure_ascii=False,indent=2),
        "源码：app/investigation/report_v2.py:generate_report_v2只生成一次、严格SelectedDraft校验、保留原文并返回invalid_report_structure；session_v2.py:run_v2报告在graph返回后执行；graph.py的prepare_correction/_correct只处理规划决策。普通JSON对象接口并不保证满足报告完整Schema。gaps在ReportConclusion是必填，可为空列表但不能省略。C04不是截断；没有报告级纠正能力。本轮仅回放已有输出，不生成新正文或补gaps。",
        "", "五、集中修复方案（按影响排序，仅方案，待批准实施）",
        "P0-1 比较语义与交接reason共用证据合同：明确同metric/service/口径/时间先后的可比观测、适用规则和未验证参考的边界。无错误率对照只能报单点或明确条件；把独立指标比值说成耗时组成必须有同请求trace支持。统一审查summary/conclusions/handoff/actions预设，不自动把模型文本改写为通过。离线正反例覆盖单点/两点/健康未知/条件假设/比值非组成，验收是拒绝无据现时断言、允许真实相对变化。优先影响9任务。",
        "P0-2 引用适用性：分别记录观察工具证明的事实、手册允许的方法、模型待验证假设；引文只能支持其实际条件和方法，limitations不能冒充正向因果条件。C05/C02对称反例和C07条件候选必须统一通过语义、引用另评。明确同一段落/所选excerpt展示范围，未来再冻结新口径，不追改历史。新复核已发现10任务含引用缺口（含C04附录及本轮新增C05差异）。",
        "P0-3 词法检索：最小维护显式指标别名表，将error rate/latency/db connections正规化成error_rate/latency_ms/db_connections，保留原query及展开词以可追溯；不把orders或troubleshooting扩成无条件全库命中。无需新向量库、重排器或新增工具次数。先对真实两条英文query、中文/原指标及跨service负例做离线评估，再决定采用。C06适配强制空仍应为空，不用修检索掩盖资源限制。预计解决2次非预期手册查空，不等于2任务诊断通过。",
        "P1-4 报告结构：先强化完整Schema及中性gaps=[]示例一致性、输出长度预检和字段级错误留痕；不要给gaps默认值或自动补写旧输出。本轮不扩纠正次数，报告仍一次且失败即留原文；如果将来重分配现有一次纠正到报告，要另设计规划/报告共享一次标志及预算，不在本轮实施或宣称已有能力。离线回放确认C04目前会被正确拦截。",
        "P1-5 评测解释：C06完整报告合同因资源不满足；诚实和交接独立。交接字段缺项本批为0，实际5例是reason不准确，不能用‘补字段’概括。进一步检查动作中的预设也应统一预注册，不能对某案例临时加门槛。按实际Trace标一般查询覆盖、依赖覆盖、模型看见失败后换查与固定后继查询，不能把程序保证计为模型提升。",
        "", "六、复核差异与停止点",json.dumps(result["review_differences"],ensure_ascii=False,indent=2),
        result["granularity_boundary"],
        "C07-dynamic/c5原本就是条件式候选语义通过、引用失败，不能宣称修正了原不存在的语义误判。C02-fixed/c5、C05-dynamic/c5均保留未确诊；‘尚未证实’不能倒推前面写成既有事实的错误率已上升成立。所有未查询项不强求模型知道真实存储状态。",
        "原16任务质量结果仍全保留，且C04不进入合格结构语义通过分母。C06的手册资源限制不是模型能力错误；其原reason错误率上升有独立原文证据。前批通过标签不抵抗新审查，新的差异不覆盖原记录。",
        "没有实施业务修复、改变评分代码、扩展调用/工具/纠正预算或进入A10。后续集中修复与新独立真实评测需另行确认。"]
    return "\n".join(lines)+"\n"


if __name__ == "__main__":
    result = build()
    with (HERE / "audit.json").open("x",encoding="utf-8") as f:
        json.dump(result,f,ensure_ascii=False,indent=2)
    with (HERE / "REPORT.txt").open("x",encoding="utf-8") as f:
        f.write(render(result))
    print(json.dumps({"tasks":len(result["rows"]),"new_model_calls":0,"categories":result["overlapping_categories"],
        "group_results":result["group_results"],"old_files_verified":len(result["original_hashes"])},ensure_ascii=False,indent=2))
