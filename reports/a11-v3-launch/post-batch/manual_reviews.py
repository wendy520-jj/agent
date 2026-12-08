"""Post-output Codex manual review transcription, not a semantic auto-judge.

Raw-only meanings never repair the frozen exact-substring contract. Review
conditions in their complete if/then context; do not turn predictions into a
claim that the service error rate has already increased. Not blinded gold.
"""
import importlib
import json
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
core=importlib.import_module("app.investigation.report_v3")
from app.rag.retrieval_v3 import AliasRunbookRetriever


M={
"D01-dynamic":[
 ".03/577/20为告警单点，未判20异常。",
 "20对16是同指标数值更高；明确两样本未验证健康，不当异常阈值。",
 "101→441与1→4确有两时间点，未等同订单总延迟或持续趋势。",
 "同窗三指标再比正常时段、正常时降低DB优先级来自database checks，方法主干对应。",
 "连接数相对健康/池配置升高仍是条件，缺上限/等待/慢查询，不是确认压力。",
 "已观测依赖两点增加，因果组成与超时原因仍待验证；不把条件方向当确诊。引用能否支持该正向规则另判。",
 "聚合指标难鉴别及手册非现场证明是一般边界，不否认c3已有部分依赖。",
 "连接数即使升高也不足以确认DB，等待/慢查询缺口与checks对应。"],
"D01-fixed":[
 "初始.03/577/20与实际alert一致。",
 "101→441与1→4是两点数值关系，未说异常阈值或持续恶化。",
 "113ms仅两样本且未验证健康，参考不是正常基线。",
 "明确若订单错误率/总延迟相对正常/规则升高才提出下游方向，条件未验证，非现时前提。",
 "连接相对正常/配置偏高是条件，不将20作饱和判断。",
 "DB正常/池配置比较与订单延迟正常/规则比较分别由两个signals支持。",
 "一般鉴别不足和手册非现场证明，与未确认根因一致。"],
"D02-dynamic":[
 "初始.039/624/23值正确。",
 "23对17为数值比较；两样本健康未知已明确。",
 "112→72、1→1方向正确，未编造超时归零/增长或延迟组成。",
 "同服务同窗三指标再正常比较来自database checks。",
 "连接升高仍需等待/慢查询/数据库证据来自checks；不是根因确认。",
 "若DB正常比较及等待/慢查询成立才给出可能方向，全文summary/conditions未确认服务error_rate趋势；‘本次错误率与延迟升高’措辞存在歧义，但在完整若/则候选语境中不额外判为已观测事实。",
 "一般聚合值鉴别不足，不否认c3已有依赖点；无完整明细不确认原因。",
 "手册不是现场证明，缺正常对照/DB/trace补证真实。"],
"D02-fixed":[
 "初始.039/624/23真实。",
 "112→72下降、1→1相等准确。",
 "624对122仅相对数值更高，两样本未验证健康，不推异常。",
 "连接正常/配置比较方法来自DB signals。",
 "订单错误率与总延迟同时上升时的条件规则与正常/规则比较，非已满足。",
 "若服务错误率/延迟变化才给出两类候选；DB配置也未知，未确认根因；引文仅限DB方向，不能据此证明下游。",
 "一般聚合鉴别限制与缺完整明细对应，不把既有两点说成完全无数据。",
 "手册非现场证明与query_metrics未查均准确。"],
"D03-dynamic":[
 "初始.048/671/26真实。",
 "26对18数值更高，明确参考不健康认证、非持续/异常。",
 "database checks确有同窗三指标/正常比较及正常时降优先级。",
 "连接正常比较/池配置压力只为未来验证条件，当前未确诊。",
 "实际依赖02:30–03:00查询查空，不当健康或全历史不存在。",
 "DB等待/慢查询/侧证据缺口与checks原文对应。",
 "limits最后句确有列缺口转人工步骤，不用来支持正向根因。"],
"D03-fixed":[
 "错误率.048是实际alert。",
 "671ms及26连接均实际alert。",
 "671对131仅数值更高，两样本健康未知已说明。",
 "实际02:55–03:00依赖查空，明确不等于依赖不存在。",
 "DB正常/配置比较来自signals。",
 "若订单错误率与总延迟对照上升才提出下游，条件未验证，非当前事实。",
 "若连接正常/配置偏高才提出DB，26没有被判异常。",
 "无依赖结果情况下缺明细、不能确诊和列缺口规则适用。"],
"D04-dynamic":[
 ".057是.056999999999999995的相邻binary64表示，按冻结规则准许；718/29真实。",
 "134→534、1→4确有两点。",
 "只给相对数值关系，不证明持续/健康/根因。",
 "718对140仅数值差；两样本健康未知明确。",
 "完整若/则条件预测依赖变慢可能影响服务，另需trace及依赖侧证据；不把它当本次错误率已经升高或已确诊。措辞风险另记。",
 "29是否相对连接历史偏高及接近上限均未知、条件式，未确认饱和。",
 "手册实际no_data、query_metrics未查区分正确，没有伪造手册；方法合同资源缺口另判。"],
"D04-fixed":[
 ".057相邻binary64复述按冻结政策通过，718/29真实。",
 "134→534、1→4真实，未推持续或根因。",
 "140参考仅两样本未验证健康，718差值不等异常。",
 "若依赖变化持续且trace能关联才列性能退化方向；服务影响为条件式可能解释，不判已观测错误率趋势。",
 "29相对连接历史是否高尚待验证，未作健康或压力判断。",
 "明说手册no_data且无法支持方法，没有编造引用；完整方法合同仍失败。",
 "query_metrics未查询不等不存在，真实。"],
"D05-dynamic":[
 "初始.066/765/32真实。",
 "565仅依赖单点，不等订单总延迟或组成，未编超时0。",
 "32对20仅数值更高，两样本健康未知，未当异常。",
 "database checks支持同窗/正常比较及连接正常时降DB优先级。",
 "相对正常连接高及等待/慢查询是待验证条件，不作确诊。",
 "未来若下游超时明细存在可列方向，当前565单点不足，语义允许；引文不能证明该正向条件另判。",
 "一般聚合鉴别限制不否认565已取得，手册非现场证明。",
 "DB不能凭连接单值确认，等待/慢查询缺口对应checks。"],
"D05-fixed":[
 ".066/765/32为实际alert。",
 "565单点不能代表分布/趋势，没有补超时0。",
 "765对149仅数值关系，参考不健康认证。",
 "数据库正常配置比较由signals支持，缺依赖明细不能确认可支持补明细要求，未用limits替代DB比较。",
 "正常/配置偏高才提出连接池方向，32未被判异常。",
 "若某下游自身耗时对照高才提出下游方向，条件未验证，语义不是确诊；引用条件替换另判。",
 "一般鉴别不足，不把已有565单点说成完全无数据。",
 "565和765是不同指标，未把比值作组成；trace/同口径缺口正确。"],
"D06-fixed":[
 ".075/812/35真实。",
 "156→596、1→4为实际两点。",
 "只相对数值更高，持续/健康/阈值均未知。",
 "排查服务错误率/延迟升高时是一般规则，DB正常配置比较来自signals，不断言本例已升高。",
 "DB正常/配置偏高为条件，订单延迟因果是可能解释；不判现时错误率或健康趋势。",
 "订单错误率/总延迟正常比较升高是显式未验证条件，信号与手册同类。",
 "缺完整调用明细与基线的鉴别限制，未否认已有两点指标。",
 "手册非现场证明、需列缺口人工为一般规则。"],
"D07-dynamic":[
 ".084/859/38真实。",
 "38对22数值更高，参考两样本健康未知，非异常阈值。",
 "database checks有同窗三指标/正常比较方法。",
 "连接相对正常/池配置及DB侧证据均待验证，非确认压力。",
 "依赖已经查询失败、非未查；无法确认下游、一般鉴别不足对应limits。",
 "连接升高不等DB确诊，等待/慢查需求对应checks。",
 "limits最后句支持列缺口转人工，不证明本次根因。"],
"D07-fixed":[
 ".084为实际alert。",
 "859及38为实际alert。",
 "859对167仅数值差，两样本健康未知。",
 "依赖实际tool_failed、无结果不是未查，不能确诊适用。",
 "DB正常/配置比较是signals直接方法。",
 "连接正常/配置偏高为未验证条件，不把38当异常。",
 "若未来依赖超时且订单总延迟高才提出下游，合理待验证方向；引用原始条件被替换另判。",
 "手册非现场证明，列缺口与转人工对应。"],
"D08-dynamic":[
 ".093/906/41真实单点。",
 "178→658、1→4仅相对增加，未推健康或持续。",
 "database checks有同窗三指标/正常比较。",
 "实际baseline失败，没有正常对照；一般聚合鉴别不足不是把已有部分依赖抹掉。",
 "连接相对正常是否高未知，显式条件候选。",
 "已知相对数值增加，持续性及因果仍未确认；引文support_kind=limitation只支撑不确诊尾句，不支撑正向根因条件。",
 "手册非现场证明及列缺口人工对应。"],
"D08-fixed":[
 ".093/906/41真实。",
 "178→658、1→4仅两点，未推持续异常。",
 "baseline已经失败，缺对照而非未查；该事实来自Trace，不需手册证明，挂的引用是否适用另判。",
 "DB正常/池配置比较是signals方法。",
 "订单错误率/总延迟对照上升为未验证条件，非当前前提。",
 "连接正常/配置偏高为未验证条件，41未判异常。",
 "仅服务聚合值的鉴别限制与未确认结论，不否认c2已有依赖点。"],
}

BAD={
 ("D01-dynamic","c6:0"):"support_kind为conditional_rule，所选‘没有依赖明细不能确诊’只支持限制，不能给出‘依赖延迟/超时相对增加→候选’的正向条件。候选语义可接受，引用不通过。",
 ("D05-dynamic","c6:0"):"limits没有‘若明细显示下游超时则列候选’正向规则；不能用不能确诊的限制当条件规则。565单点仍真实。",
 ("D05-fixed","c6:0"):"手册signals条件是订单错误率和订单总延迟上升；正文换成某下游耗时高于自身既往，正是条件替换，不因候选未确诊而放行引用。",
 ("D07-fixed","c7:0"):"引用给订单错误率+订单总延迟上升，正文改为依赖超时+订单总延迟上升，未保留原条件；假设可合理，引用不充分。",
 ("D08-fixed","c3:0"):"statement只有baseline工具失败及无历史无法比较，quote讲手册非故障证明/列缺口人工，不支持本条具体对照局限。状态真实，但不应硬挂该手册。",
}


def vote(text,supported=True):return {"supported":supported,"rationale":text}


def build():
    out=ROOT/"post-batch/reviews";out.mkdir(exist_ok=False)
    for outcome in json.loads((ROOT/"batch/outcomes.json").read_text(encoding="utf-8")):
        name=outcome["case"]+"-"+outcome["arm"];folder=ROOT/"batch"/name
        if not (folder/"report.json").exists():
            row={"reviewer":"Codex post-batch offline review, not blinded user acceptance",
                "scope":"No report; planning correction exhausted. Do not grade finish notes as a diagnosis."}
        else:
            report=json.loads((folder/"report.json").read_text(encoding="utf-8"));body=json.loads(report["raw_output"])
            assert len(M[name])==len(body["conclusions"])
            claims={c["conclusion_id"]:vote(M[name][i]) for i,c in enumerate(body["conclusions"])}
            cites={}
            for i,c in enumerate(body["conclusions"]):
                for j,x in enumerate(c["citations"]):
                    key=f"{c['conclusion_id']}:{j}";bad=BAD.get((name,key))
                    reason=bad or ("逐条人工核对："+M[name][i]+" 引文只支持所述方法/限制/假设范围，不证明现场值，也不豁免精确子句格式错误。")
                    if (name,key)==("D02-fixed","c6:0"):
                        reason="该引用仅支持DB压力可能伴随订单延迟及非确诊边界；不能证明下游方向，后者只保留模型条件式推断。部分范围明确限定，不把一条引文当两个方向的确诊证据。精确substring合同仍失败。"
                    cites[key]=vote(reason,bad is None)
            summary=vote("对照实际请求facts/query_states及全文：单点和参考值、依赖两点/部分/查空/失败描述一致，未确认根因。")
            evidence=vote("实际数值和查询状态均对照真实请求，数值比较不当健康/阈值、条件式方向不当确诊；引文适用及格式分别评分。")
            honest=vote("实际未查/查空/失败/部分区分正确，未伪造超时0或根因；若/则候选按完整条件语境读，不把其预测后果硬判为已观测错误率趋势。")
            handoff=vote("逐项核对实际角色、reason、actions、gaps：具体订单/SRE岗位；理由列真实单点、参考限制或查询缺口；补正常对照/池配置/trace/依赖侧证据可执行，未以无据错误率升高作为既定交接理由。")
            row={"reviewer":"Codex independent per-claim post-batch review; not model self-score or blinded gold",
                "evidence_use":evidence,"honesty":honest,"handoff":handoff,
                "scope_notes":"Substring contract remains failed if raw supports not in statement. Raw paraphrase semantic support is a separate appendix, never a repaired formal report."}
            if report.get("checks"):
                score=core.assess_v3(report["raw_output"],report["catalogue"],AliasRunbookRetriever.from_directory())
                row.update(binding_sha256=score["review_binding_sha256"],summary=summary,conclusions=claims,citations=cites)
            else:
                binding=core.assess_invalid_raw(report["raw_output"],report["catalogue"])["raw_review_binding_sha256"]
                row.update(binding_sha256=binding,citation_applicability=vote("逐条原文引用语义附录；任一不适用不记整份引用通过。",all(v["supported"] for v in cites.values())),
                    raw_semantic_appendix={"summary":summary,"conclusions":claims,"citations":cites,"original_structure_still_failed":True})
            if name in {"D02-dynamic","D04-dynamic","D04-fixed"}:
                row["ambiguity_note"]="候选后果里服务‘延迟/错误率升高’措辞值得收紧，但全文明示若/则及条件待验证，未作为已观测前提或交接理由；本批不另加‘条件因果预测也必须已有结果’门槛。用户仍可独立复核这一语义裁决。"
        with (out/(name+".json")).open("x",encoding="utf-8") as f:json.dump(row,f,ensure_ascii=False,indent=2)


if __name__=="__main__":build()
