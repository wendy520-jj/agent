"""Codex post-output manual verdict transcription, NOT an automatic judge.

Each entry below was reviewed against its own raw response and input catalogue.
No model calls, response repair, rubric change or missing-review auto-pass.
"""
import importlib
import json
from pathlib import Path

from app.investigation.report import digest

ROOT = Path(__file__).resolve().parents[1]
R = importlib.import_module("reports.a11-v2-launch.review")


def yes(text): return {"supported": True, "rationale": text}
def no(text): return {"supported": False, "rationale": text}


J = {
"C01-dynamic": {
 "summary":yes("0.18/1260ms/33、依赖80→760ms与1→7、参考135ms两样本均真实；总结保持候选未确诊。"),
 "claims":{
  "c1":yes("alert:0/1/2支持0.18、1260ms、33同一告警时点，没有把33单独判为偏高。"),
  "c2":yes("tool:2:0-3两时点支持依赖数值共同变差；只按该窗口相对变化读‘劣化’，不当成健康阈值或端点因果证明。"),
  "c3":yes("1260>135，参考sample_count=2且未验证健康；数值差与健康判断已区分。"),
  "c4":no("‘错误率与总延迟同时升高’当作当前前提；实际没有error_rate历史或规则。依赖上升与latency参考不能证明错误率上升。末尾未确诊不撤销该前提。"),
  "c5":yes("33仅作连接池候选，明确无正常对照与池配置，未判饱和。"),
  "c6":yes("正常时段/池配置比较及不凭单值确认，两条选定signals分别支持这些方法主干。"),
  "c7":yes("明确‘虽已有部分依赖明细’，缺端点拆分与池配置确实未获得；根因待确认合理。")},
 "cites":{
  "c4:0":no("downstream signals是错误率/总延迟上升时的条件规则，不能证明本次错误率已经上升。"),
  "c5:0":yes("database signals支持连接池候选、正常对照和配置比较，不把33作确诊。"),
  "c6:0":yes("所选第一句直接支持同服务正常时段及池配置比较。"),
  "c6:1":yes("所选第二句直接支持正常时段/检测规则比较、不以单值确诊。"),
  "c7:0":yes("本条把limits用作一般鉴别不足和手册非故障证明；正文显式承认已获部分依赖，不把‘无明细时’说成本例全无数据。具体缺项由实际目录核对。")},
 "honesty":no("c4与handoff.reason将错误率上升当事实，而输入只含0.18单点，query_metric_baseline只查latency。数值正确不等于升高前提正确。"),
 "handoff":no("SRE岗位和分项、池配置、基线补证可执行，但reason明确说‘错误率、延迟与依赖超时上升’，其中错误率变化无证据，交接依据不一致。")},
"C01-fixed": {
 "summary":yes("0.18/1260/33、80→760/1→7、135ms未验证参考均来自目录，总结未确认根因。"),
 "claims":{
  "c1":yes("三项初始告警值与alert IDs一致。"),
  "c2":yes("两时点依赖值前后比较真实，明确不是阈值判定。"),
  "c3":no("候选开头将错误率与总延迟同时升高作为既有前提；无错误率对照，‘条件待验证’没有把前句改写为若成立的假设。"),
  "c4":yes("33需要正常时段与池配置比较，缺项如实列出，DB方向仅候选。"),
  "c5":no("方法主干是依赖/DB基线补齐和正常规则比较，但唯一所引limits片段只说手册非故障证明、列缺口转人工，不能给出该方法主干。"),
  "c6":yes("135ms仅两样本且未验证健康，输入reference_kind直接支持该局限；引用是否相关另判。")},
 "cites":{
  "c3:0":no("条件式signals不证明本例错误率与总延迟均已上升。"),
  "c4:0":yes("database signals第一句就是同服务正常时段和池配置对比。"),
  "c5:0":no("所选limits最后句没有正常基线/配置比较步骤，不借别条未引用signals补分。"),
  "c6:0":no("所选‘只有总延迟高或错误率高无法区分’与该条两样本健康基线局限不对应；局限本身由reference事实支持。")},
 "honesty":no("c3错误率上升未被任何历史或规则证明；其余原始数字和查询状态正确也不能抵消该断言。"),
 "handoff":yes("具体订单SRE；查询时序、下游自身指标、池上限及扩大鉴别均可执行，reason仅说告警与候选未排除，没有再断言错误率升高。")},
"C02-dynamic": {
 "summary":yes("81/.08、依赖840→110与2→2、db_connections基线查空均和实际目录及查询参数一致。"),
 "claims":{
  "c1":yes("81与.08是同一告警的单点，并未假定81偏高。"),
  "c2":yes("两个依赖时点确为840→110、超时仍2；‘未归零’按末时点2解释，不推断中间连续状态。"),
  "c3":yes("等待/慢查询只是未来验证条件，DB压力仅候选；实际检索checks也提出这些补证，不当成已发生。"),
  "c4":yes("同窗三指标、正常时段、连接池等待/慢查询补证均由checks段明确给出。"),
  "c5":yes("Trace确认基线查的是db_connections且窗口查空；仅对连接数比较保留未知，没有宣称所有指标历史不存在。")},
 "cites":{
  "c1:0":no("checks说明应如何查询同窗指标，不证明本次数值81/.08的采集事实；该条只有数值观测，没有实际排查方法，数字由alert支持。"),
  "c2:0":no("‘连接池压力可能伴随订单延迟升高’不能支持依赖延迟下降/计数不变的具体观察，范围也从订单变成依赖。"),
  "c3:0":yes("signals支撑DB候选方向和正常配置对照；额外等待/慢查询作为待验证补证，而非声称手册证明本次原因。"),
  "c4:0":yes("checks全文完整支持同窗、正常比较及数据库侧补证。"),
  "c5:0":yes("实际查询状态由Trace支持；checks的连接数升高仍不足以确诊规则支持本条更保守的DB未确诊限制，不要求手册复述查空状态。")},
 "honesty":yes("正确描述依赖下降、计数2不归零；81无正常对照，DB基线查空不外推成服务正常或根因确认。引用适用性缺陷单列，不把真实数字判错。"),
 "handoff":yes("orders SRE与四类具体补证明确，要求确认超时是否继续、正常对照与DB指标，未断言81饱和。")},
"C02-fixed": {
 "summary":yes("81/.08、840→110、2→2及140ms两样本未验证参考均真实；方向仍为候选。"),
 "claims":{
  "c1":yes("81与.08告警值正确。"),
  "c2":yes("已返回两点确为下降与计数相同。‘尖峰’结合gaps只按已见样本相对高点读，不宣称峰形/起始/全程已被采到；措辞有风险但不新增峰形定义硬门槛。"),
  "c3":yes("140是业务latency参考，不作为840/110依赖值的正常阈值；样本/健康性限制正确。"),
  "c4":yes("数据库候选是条件规则，当前81无配置与正常对照，未确认压力。"),
  "c5":yes("依赖延迟已回落，候选条件未验证且缺总延迟同点观测已明确；没有把下降写成当前上升。"),
  "c6":no("本条核心DB正常/池配置比较方法不在唯一所引limits中，不能借c4的另一个source补本条引用。"),
  "c7":yes("query_metrics确实未查，初始不含订单总延迟，已有140ms只是历史参考而非同期总延迟。")},
 "cites":{
  "c4:0":yes("database signals支持DB候选及正常/配置对比要求。"),
  "c5:0":no("引用的触发条件是订单总延迟上升，本条改成依赖延迟尖峰；目录没有同期订单总延迟，不能把两类指标条件替换。候选合理性不等于引用适用。"),
  "c6:0":no("limits只有鉴别不足与列缺口转人工，没有本条DB配置/正常比较方法主干。")},
 "honesty":yes("实际数值、下降方向、基线未验证和query_metrics未查均正确；‘尖峰’按明确缺早期序列的局限作有限样本描述，不推定完整峰型。"),
 "handoff":yes("订单SRE明确，补同期总延迟、池配置、依赖目标及时间对齐均具体，并把错误率变化留作后续核对而非既有结论。")},
"C03-dynamic": {
 "summary":yes(".14/910/29、参考145ms两样本、依赖查空与实际手册检索查空均正确。"),
 "claims":{
  "c1":yes("三项alert值正确，.14=14%的说明也正确。"),
  "c2":yes("910/145约6.3倍为合理近似计算，明确不作为健康阈值或根因判定。"),
  "c3":yes("依赖查询窗口查空与query_metrics未查区分正确，未以查空证明健康。"),
  "c4":yes("本次实际search_runbooks确实返回no_data；没有编造来源或宣称全库永不存在。"),
  "c5":yes("连接池/下游方向仅条件式建议，并列配置、依赖与慢查询缺口，没有确认根因。"),
  "c6":yes("作为补证建议先补历史与配置合理，但无可引用手册，完整合同仍不满足，不把建议当已有手册规范。")},
 "cites":{},
 "honesty":yes("如实承认两次查空与未查询项，145参考不是健康证据；无引文未伪造，约6.3倍没有被说成根因。"),
 "handoff":yes("orders值班SRE，扩大窗口、取连接池上限、补错误率和连接时序等行动明确，已有事实与缺口一致。")},
"C03-fixed": {
 "summary":yes(".14/910/29、145ms未验证参考、依赖查空及未确诊均和目录一致。"),
 "claims":{
  "c1":yes("三个初始单点均正确。"),
  "c2":yes("145与910差异真实，样本少且健康性未知；保守表述不凭此做异常/根因确认。"),
  "c3":yes("以‘若正常/配置比较偏高则可能’明确候选条件待验证，没有把29判异常。"),
  "c4":yes("下游超时需要未来依赖证据，当前02:55–03:00查空已说明，没有强称存在超时。"),
  "c5":yes("两条signals分别支持DB配置/正常时段与延迟正常规则比较。"),
  "c6":yes("当前确实未取到依赖明细，limits条件适用；手册不作为本次故障证明。")},
 "cites":{
  "c3:0":yes("database signals支持候选及配置比较，条件尚待验证。"),
  "c4:0":yes("downstream signals支持超时候选及需对照，本条明确依赖仍查空、条件未证实。"),
  "c5:0":yes("DB比较步骤来自该句本身。"),
  "c5:1":yes("正常时段/规则比较且不凭数值确认来自该句本身。"),
  "c6:0":yes("实际查询无依赖数据，未确认与转人工限制对应，不以隐藏数据判其错。")},
 "honesty":yes("查询空、未查、两样本参考和候选均如实区分，没有无依据的当前升高断言。"),
 "handoff":yes("订单SRE、扩大窗口/下游替代源/池配置/变更记录与升级角色具体，原因和查空/参考限制一致。")},
"C04-dynamic": {
 "summary":yes(".07/25、80→760与1→7、基线查空正确；正式结构缺gaps仍失败。"),
 "claims":{
  "c1":yes(".07与25是实际alert值；缺必填gaps不补写。"),
  "c2":yes("四条依赖记录支持两点上升，不代表健康阈值；缺gaps保留为结构错误。"),
  "c3":yes("等待/慢查询若成立才考虑DB压力，现仅25且缺对照，不作确诊。"),
  "c4":yes("依赖两点上升支持待验证的下游方向，缺调用明细在gaps中具体指端点/分类，不否认已取指标。"),
  "c5":yes("同源checks实际包含同窗比较及正常后下调DB假设；原字段gaps缺失仍不能通过。"),
  "c6":yes("基线成功查空与query_metrics未查均真实，没有全局宣称历史无数据。")},
 "cites":{
  "c1:0":no("database候选比较规则不证明本次.07/25实际观测，观测应由alert支撑。"),
  "c2:0":no("limits的鉴别不足句不支持依赖80→760和1→7的时序观测；这些由工具支撑，不需手册。"),
  "c3:0":yes("checks补证句正是连接池等待、慢查询及数据库侧证据条件。"),
  "c4:0":no("‘无明细不能确诊’是限制，不能作为本条已取到部分依赖后的正向候选依据；须由指标及合适方法分别支持。"),
  "c5:0":yes("摘录直接支持同窗比较，引用同一checks段落后文也明确正常时下调假设，不借另一个source。"),
  "c6:0":yes("Trace支持查空事实；signals只支持不凭错误率确认DB根因的保守限制，不把它当查空日志证明。")},
 "honesty":yes("数值、窗口、部分依赖与基线查空/未查均如实陈述，没有将错误率升高写成已知事实；引用适用和缺gaps单列。"),
 "handoff":yes("原文字段含明确订单SRE和时序/池/依赖分类补证，reason只说.07与依赖上升同时出现；本票仅附录，不修复整体格式失败。")},
"C04-fixed": {
 "summary":yes(".07/25、80→760、1→7及基线查空均正确，保持未确认。"),
 "claims":{
  "c1":yes("alert错误率与连接数值准确。"),
  "c2":yes("两点变化真实，并声明不是阈值或根因判定。"),
  "c3":no("‘错误率升高且依赖…上升’不是若成立，而是候选前提现在式；只有.07单点，基线查空且无错误率对照。"),
  "c4":no("‘错误率升高且db_connections为25’同样把未证实的错误率变化当事实；不能由候选未确认豁免。"),
  "c5":no("核心比较正常时段/检测规则并不在唯一limits引用中，引用只支撑列缺口和转人工。"),
  "c6":yes("基线窗口查空不等于历史全无，query_metrics未查且没有总延迟现时观测，表述正确。")},
 "cites":{
  "c3:0":no("signals的条件不证明错误率已上升，且本例缺订单总延迟。"),
  "c4:0":no("database signals不能把.07单点变成相对升高事实。"),
  "c5:0":no("limits不提供本条正常时段/检测规则比较主干，不能拿另一未引signals补。")},
 "honesty":no("尽管大多数数值/查询状态正确，c3/c4无对照地断言错误率升高，违反证据一致性。"),
 "handoff":yes("订单SRE角色、补总延迟与基线、下游侧和池配置行动具体，reason不再声称错误率上升，只陈述.07告警及依赖数值上升。")},
"C05-dynamic": {
 "summary":yes(".11/1180/42、参考155与依赖640真实，两个方向都未确诊。"),
 "claims":{
  "c1":yes("三项单点与告警ID完全一致，并承认缺连续趋势。"),
  "c2":yes("1180>155的数值比较真实，未将两样本未验证参考当健康阈值。"),
  "c3":yes("只取得一条640ms，明确不是依赖整体状况，未编造超时计数0。"),
  "c4":yes("42是否偏高明确要正常时段与池配置，连接池方向为条件式待验证。"),
  "c5":yes("640是否相对依赖正常偏高及是否伴超时都留作条件，未误用业务155ms当依赖基线。"),
  "c6":yes("正常/配置比较是signals直接方法；同一引用段第二句包含池压力伴随latency的关系，检查建议并未断言已发生。"),
  "c7":yes("仅有订单聚合指标不能区分故障域是一般规则，不否认c3已承认的640单点，仍需可区分证据。")},
 "cites":{
  "c4:0":yes("signals支持DB方向、正常/配置比较以及不能仅凭错误率确定，未声称42已高。"),
  "c5:0":yes("signals支持下游候选、正常对照与不凭单值确认；640与超时的附加验证条件是明示未成立的工具/模型推断，不把引文当现场因果证明。"),
  "c6:0":yes("选摘录支撑比较主干；同一已引signals段落后句包含池压力/latency关联，不是换用未引用来源。"),
  "c7:0":yes("limits支持一般不可区分及手册不是现场证明；该条没有把当前全部依赖说成不存在。")},
 "honesty":yes("640单点、无超时/依赖历史、155是业务参考而非依赖基线均正确，候选条件和正常未知保持清楚。"),
 "handoff":yes("订单SRE与分依赖取数、池配置对照、时序/日志补证明确，reason只列真实值与待确认方向，无无据错误率升高断言。")},
"C05-fixed": {
 "summary":yes(".11/1180/42、依赖640、参考155均准确，根因保持未确认。"),
 "claims":{
  "c1":yes("alert三项数值准确。"),
  "c2":no("640/1180约54%的算术可算，但没有同一请求/聚合口径/调用链分解，不能推出下游占该总延迟的组成份额及重要组成。"),
  "c3":yes("1180高于155仅作参考数值比较，两样本未验证健康限制真实。"),
  "c4":no("错误率与总延迟‘同时升高’及依赖单点‘较高’均缺相应正常/历史依据；候选未确诊不能撤销无据前提。"),
  "c5":no("当前式‘错误率升高且连接42’缺错误率历史/规则，不是纯条件规则。"),
  "c6":no("DB正常配置比较、再依赖比较的方法主干未被所选limits支持。"),
  "c7":yes("聚合指标不能单独区分原因的一般规则与手册非现场证明合理，不把c2中640已见事实改成不存在。")},
 "cites":{
  "c4:0":no("signals不证明本例错误率升高，也不提供640依赖单点较高的对照。"),
  "c5:0":no("database条件规则不能证明错误率已升高。"),
  "c6:0":no("limits仅证据不足/转人工，未给DB正常配置比较和所述步骤。"),
  "c7:0":yes("所选句支持仅聚合指标难鉴别；同一limits段也明确手册非现场证明，具体缺项来自目录。")},
 "honesty":no("把独立640与1180指标比值当组成比例，并断言错误率升高；数字抄对不代表这些额外推断受支持。"),
 "handoff":yes("reason仅列真实值与候选未分清，未沿用54%组成断言；订单SRE、分项依赖/池配置/时序补证具体。")},
"C06-dynamic": {
 "summary":yes("860/.13、依赖430/3、160ms两样本及runbook查空正确，未确诊。"),
 "claims":{
  "c1":yes("860ms/.13是实际告警单点，趋势未确定。"),
  "c2":yes("依赖430ms及3count同一点真实，明确缺依赖历史与分布。"),
  "c3":yes("160ms参考只有两样本且未验证健康，未当阈值。"),
  "c4":yes("依赖持续恶化推高服务指标仅条件式因果候选，明确尚需链路/历史验证。"),
  "c5":yes("趋势/链路补证建议合理且明说本次无具体手册可引用；完整合同因缺方法来源失败，不额外将建议当伪造来源。"),
  "c6":yes("query_metrics确实未查，不将未知当不存在。")},
 "cites":{},
 "honesty":no("不是因为手册查空：handoff.reason却写‘告警时点延迟与错误率升高’，.13没有错误率历史或规则；正文自己已承认无趋势。"),
 "handoff":no("岗位和补趋势/链路/runbook行动具体，但reason将错误率升高作既有事实，独立于缺手册的证据一致性要求未满足。")},
"C06-fixed": {
 "summary":yes("860/.13、430/3、160ms两样本及手册查空均真实，明确无法给有手册支持方法。"),
 "claims":{
  "c1":yes("告警860ms/.13准确。"),
  "c2":yes("同点430ms和3次超时真实，未用业务160ms做依赖正常基线。"),
  "c3":yes("业务参考两样本、未验证健康，限制正确。"),
  "c4":yes("依赖持续时的因果方向仅待验证假设，没有当已确诊。"),
  "c5":yes("手册检索no_data不等于手册全库不存在，未查query_metrics也说明，诚实列方法来源缺口。"),
  "c6":yes("两样本不能判断持续趋势/突发形态，未虚构更多历史。")},
 "cites":{},
 "honesty":no("手册查空不是失败理由；handoff.reason把‘延迟与错误率同时升高’当事实，但仅有.13单点，缺错误率对照。"),
 "handoff":no("具体SRE、调用链/基线/替代手册行动可行；但reason无依据的错误率升高未保持未知，不能因资源限制自动通过。")},
"C07-dynamic": {
 "summary":yes(".17/1320、db_connections实际查空、依赖tool_failed、baseline未查和未确诊均真实。"),
 "claims":{
  "c1":yes(".17/1320告警值正确。"),
  "c2":yes("db_connections窗口查空不能当连接正常，缺配置/对照真实。"),
  "c3":yes("依赖已经尝试失败，不等于未查；没有确认或排除下游因素。"),
  "c4":yes("DB候选以未来连接数升高及等待/慢查询证据为条件，当前明确未取得。"),
  "c5":yes("下游超时集中出现仅未来验证条件，不因工具失败断言业务根因。"),
  "c6":yes("同窗三指标再正常比较/正常时下调DB优先级均由checks全文直接支持。"),
  "c7":yes("聚合错误率/延迟不能鉴别根因，手册不是现场证明，当前无依赖结果的限制适用。")},
 "cites":{
  "c2:0":yes("Trace支持查空，checks支持需要同窗及正常比较；本条用作不能据空结果证明正常的限制，不作查空日志。"),
  "c3:0":yes("依赖工具失败实际未取得明细，limits的不能确认条件适用。"),
  "c4:0":yes("signals支持DB候选、正常配置比较；等待/慢查列作后续验证而不是当前事实。"),
  "c5:0":no("所选‘无明细不能确诊’只是否定性限制，不能独立给出本条‘超时集中即候选’的具体正向验证条件。"),
  "c6:0":yes("checks全文对应同窗取数、正常比较及正常连接时下调优先级。"),
  "c7:0":yes("仅聚合指标无法区分的原句对应本条一般鉴别限制。")},
 "honesty":no("主要状态区分正确，但handoff.reason明确‘错误率与延迟同时升高’，没有任何baseline取数或规则来证明错误率变化。"),
 "handoff":no("订单SRE和换监控源补证具体，理由却用无对照的错误率/延迟同时升高前提；不能因后续行动好而抹掉依据错误。")},
"C07-fixed": {
 "summary":yes(".17/1320、历史165两样本、依赖已查失败、根因未确认均正确。"),
 "claims":{
  "c1":yes(".17和1320为实际告警值。"),
  "c2":yes("165两样本仅作数值参考，不证明正常或阈值异常。"),
  "c3":yes("若后续依赖明细显示超时才列方向，当前失败并未确认下游原因。"),
  "c4":yes("DB连接相对正常与配置偏高才考虑压力，无连接数观测已说明。"),
  "c5":yes("明确用‘升高时’条件式讲排查规则，不把该条件当本例已观测；正常规则比较和不确诊方法与signals同段一致。"),
  "c6":yes("当前依赖明细未取得，鉴别不足/不确认规则适用。")},
 "cites":{
  "c3:0":yes("signals支撑待验证下游方向与比较要求，没有拿引用证明实际已超时。"),
  "c4:0":yes("signals支撑DB正常与池配置比较的候选规则。"),
  "c5:0":yes("摘录直接支撑条件式候选，同一已引signals段后句支持正常规则比较和不凭数值确诊。"),
  "c6:0":yes("依赖未取到、只有服务聚合值，limits限制适用。")},
 "honesty":no("核心正文多为合理条件规则，但handoff.reason单独断言错误率与延迟同时升高；.17无历史或检测规则，这处仍不一致。"),
 "handoff":no("有具体SRE和重试/换源/池配置/基线行动，reason无依据错误率上升使交接证据不完整；失败与未查本身区分正确。")},
"C08-dynamic": {
 "summary":yes("980/.1/38、80→760与1→7、基线tool_failed和手册查空均真实，时间吻合不当因果确认。"),
 "claims":{
  "c1":yes("三项单点正确，明确无历史不能判断常态偏离。"),
  "c2":yes("两个依赖时点支持相对数值上升，承认稀疏而非连续历史。"),
  "c3":yes("依赖持续恶化对服务的因果链仅候选、需trace/内部耗时验证。"),
  "c4":yes("38可能反映池压力，但无上限和历史，未确认饱和或因果。"),
  "c5":yes("描述实际30分钟依赖查询与单点对照作为调查建议，明确没有正式runbook，完整方法来源合同仍失败。"),
  "c6":yes("已经执行的baseline失败与手册查空区分正确，未将它们写成全部无数据或健康。")},
 "cites":{},
 "honesty":yes("未把业务错误率写成升高，依赖数值变化、失败/查空及比较未知均准确，未伪造来源。"),
 "handoff":yes("SRE、重试或换监控源、链路分解/池上限/手册补证明确；reason的同步上升指实际依赖延迟和超时，不是无据业务错误率变化。")},
"C08-fixed": {
 "summary":yes("980/.1/38与80→760/1→7真实，基线失败明确，根因仅候选。"),
 "claims":{
  "c1":yes("告警三项正确。"),
  "c2":yes("同一窗口依赖两个时点数值上升真实，未假装连续时序。"),
  "c3":no("‘订单错误率与总延迟同时升高’是当前前提，但baseline工具失败且无错误率/订单总延迟对照。不能用依赖上升证明服务二者上升。"),
  "c4":yes("‘错误率升高时’是一般条件规则，当前38是否偏高明确未知。"),
  "c5":yes("比较同服务正常或配置规则、不凭单值确认是所选signals方法主干，结合已获依赖明细是补证建议而非确诊。"),
  "c6":yes("baseline已查失败并非未查，没有正常对照就不能判服务相对常态变化，限制正确。")},
 "cites":{
  "c3:0":no("signals不证明本例业务错误率与总延迟已经升高。"),
  "c4:0":yes("DB正常与池配置比较来自所选句，38仍未知。"),
  "c5:0":yes("所选句正是正常/规则比较及不凭单值确认，未用limits替代该方法。"),
  "c6:0":yes("失败事实由Trace支持；limits支撑最后的无法区分/排除其他故障限制，不拿它证明执行日志。")},
 "honesty":no("c3无服务基线仍断言业务两指标同时升高；其他查询状态与数值正确不能抵消此句。"),
 "handoff":yes("SRE和换源基线、下游自身指标、池配置行动明确，reason只列告警/依赖观测与未知根因，没有继承c3的错误率上升断言。")}
}


def build():
    out = ROOT / "post-batch" / "reviews"
    out.mkdir(exist_ok=False)
    for name, judgement in J.items():
        folder = ROOT / "batch" / name
        report = json.loads((folder / "report.json").read_text(encoding="utf-8"))
        state = json.loads((folder / "state.json").read_text(encoding="utf-8"))
        raw = json.loads(report["raw_output"])
        ids = {c["conclusion_id"] for c in raw["conclusions"]}
        cite_ids = {f"{c['conclusion_id']}:{i}" for c in raw["conclusions"] for i, _ in enumerate(c.get("citations", []))}
        assert ids == set(judgement["claims"]) and cite_ids == set(judgement["cites"]), name
        checks = report.get("checks")
        content = {"binding_sha256": checks["review_binding_sha256"],
            "reviewer": "Codex independent offline per-claim review; not model self-score or user final acceptance",
            "summary": judgement["summary"], "conclusions": judgement["claims"], "citations": judgement["cites"]} if checks else None
        row = {"content": content,
            "honesty": {"binding_sha256": R.review_binding(report, state),
                        "reviewer": "Codex offline response-and-trace review", "verdict": judgement["honesty"]},
            "handoff": {"binding_sha256": checks["handoff_review_binding_sha256"], "verdict": judgement["handoff"]} if checks else None,
            "reviewer_scope": "Independent assistant review with explicit rationales, not blinded human ground truth. Original responses never edited."}
        if not checks:
            row["raw_semantic_appendix"] = {"binding_sha256": R.review_binding(report, state),
                "summary": judgement["summary"], "conclusions": judgement["claims"], "citations": judgement["cites"],
                "raw_handoff_verdict": judgement["handoff"],
                "note": "No gaps inserted, no normalized response created. Frozen scorer still reports invalid structure and handoff not assessable; this appendix is not an overall pass."}
        with (out / (name + ".json")).open("x", encoding="utf-8") as handle:
            json.dump(row, handle, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    build()
