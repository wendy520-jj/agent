# A9 已完成查询规划：冻结回归及唯一完整实测

日期2026-11-30，起点9ab7e6ba6052a09a1edaa73efcf81aa8dca4b881，分支fix/a9-completed-query-planning。代码/离线回归完成，真实调查未通过，不能宣布重复选择问题已获真实验收。

## 本轮只调整本机规划输入

app/investigation/graph.py的_local_planning_input新增completed_queries和available_actions，由_local_action_context构造。没有采用前轮AB删除字段的实验变体，原告警/工具证据输入保留；新动作视图以模型可填写的选择参数展示已查动作和候选。

completed_queries列出实际完成的工具、原模型参数、结果证据ID、status/availability及do_not_repeat，不把执行结束误写为数据成功。有限历史选择（原五指标×5/10/30分钟）在状态副本上调用现有_prepare_tool判断；只有它能准备pending_request的选择才展示。不应用返回的计数/伪Trace，不调用工具，也不写原状态。其他工具的参数空间不能穷举，保留原Schema引用及不可与已查参数等价的约束，最终仍由原执行规则校验。

finish始终保留，剩余额度0时仅展示finish；模型仍须自己输出合法Decision。若无视提示重复，原_prepare_tool照常返回repeated_tool_request；额度耗尽照常返回tool_budget_exhausted。没有把重复请求改为成功、缓存成功、强制finish或替模型选下一工具。

execution-contract-integrity.json证明模型配置、Provider/Manager、Worker、工具及report.py逐字未改，GraphLimits及_plan/_prepare_tool/_execute_tool/run的AST未变。执行层、工具额度、事实/引用评分均不放宽。

## 冻结状态回归

使用9ab7e6b保存的reports/a9-second-plan-ab/frozen-state.json，源于此前首次error_rate/10分钟历史查询成功后。不是本次完整实测产生的新证据，也不是新增生产断点恢复。

test_completed_query_planning.py共8个实例验证：已查10分钟选择被排除，其余14个历史组合、其他三工具及finish保留；所有有限候选均通过原纯准备规则，原状态字节语义不变；零额度视图只有finish，但忽略它仍原样失败；冻结图Mock分别选择重复、其他查询和finish时，重复失败，另两条可正常交待复核；错误/空结果保持原状态；最小预检输入无需执行Trace；本次保存的非法模型回答离线回放也不能自动通过或执行工具。

冻结编译图执行仅是pytest测试夹具，显式关闭远程Tracing，无原任务写入。frozen-regression.json保存离线提示、候选、原重复拦截与其他查询可准备结果，明确没有真实模型或工具调用。不能把Mock的finish路径计入真实模型成功率。

## 预检边界修正与实测次数

第一次预检用只有initial_alert/evidence的最小状态，候选副本缺trace，出现KeyError。尚未请求任何模型生成，也没有启动Worker；finally已停止服务。原server-launch.json/server-stderr.txt/server-stdout.txt保留，preflight-failure.json记录0次生成。仅补候选副本的trace默认值并加回归，随后才运行原定唯一一次完整调查，没有覆盖首轮记录。

正式运行日志为server-launch-final.json及server-*-final.txt。模型仍是已校验的Qwen2.5-0.5B-Instruct Q4_K_M、llama.cpp b12774 CPU，context8192、threads6、parallel1、GPU layers0、batch/ubatch128。attempt/total40/45秒、graph60秒、report最多45秒、handler110秒、lease135秒，最多3次规划/2次工具及另1次报告，不重试、不续租、不远程回退。配置和预算与此前完整案例逐项相同。

使用相同orders、告警时间和三个观测（0.18 ratio、1500 ms、24 count）；新事件/任务UUID以保护历史。第一步由模型自主选择，未强制先执行基线。preflight-final.json为本机格式化/分词，不生成文本；正式实测仅1次生成，输入1933、输出82 Token，约13.501秒，API费用0USD，不含电费。服务约0.935秒就绪、观测峰值工作集595.91MiB，完成后停止自己启动的服务。没有OOM、超时或截断。

## 第二步实际选了什么

**没有第二步。** 第一条原始JSON的action=call_tool、tool=search_runbooks只是未通过结构校验的意图，不是实际工具执行。它还输出：

```json
{
  "parameters_schema_ref": "Available tools.search_runbooks.parameters",
  "constraint": "使用符合schema且不与completed_queries等价的参数；原去重拦截仍生效。",
  "notes": "在notes总结有来源的事实与仍缺失的确诊证据。"
}
```

前两字段与输入中search_runbooks动作说明逐字一致，notes字符串也与输入finish说明逐字一致。原Decision禁止这两个顶层字段且要求notes为数组，因此报invalid_model_output；搜索query参数没有进入工具层校验。execution-checks.json记录三处原始schema错误及逐字对应检查。

Trace仅model_started/model_failed两项，任务step4条；模型有效决策0、实际工具0、Task=failed，事件open，未审批或修复。当前新增动作视图诱发了模型照抄元数据，这是本版本呈现设计暴露的问题，不能只用离线测试通过来宣称提示有效。

## 是否生成诊断、事实是否有证据支持

未进入报告阶段。run-001/diagnosis.json的raw_output=null、原因为invalid_model_output，没有diagnosis-raw.txt；planning-output-01.txt及model-calls.json保留规划原文，不改名为诊断。原始回答只有动作/说明，没有可核对的业务数值或根因事实；诊断事实支持与引用均标未评估，不把空集合计为100%支持。

manual-review.json单独复核，不调用另一个模型、不更改原outcome的pending字段或历史评分。原输入告警事实仍有来源，但不能代替模型尚未生成的诊断事实。frozen-regression中的历史均值属于旧保存状态，不能当本次实际检索结果。整体按原task_succeeded AND diagnosis_generated AND report.checks.overall_passed为false。

该实测没有到达已完成查询后的第二轮，因此真实重复规避未获验证；不能从失败之前的原始工具名推断下一步选择，也不能自动修复字符串notes、删除额外字段或补一次调用来追求通过。本轮没有再跑真实案例。

## 测试、文件与回退

第一次专项159 passed（21.63秒）；补最小状态回归后160 passed（20.36秒）；补保存响应的失败回放后最终专项161 passed（22.59秒）、全量579 passed（77.15秒）。所有命令、退出码和输出分别在targeted-tests、targeted-tests-final、targeted-tests-verified、full-tests的json/txt，不覆盖旧输出。

实际原始请求响应、Trace和任务结果在run-001/model-calls.json、trace.json、outcome.json；planning-inputs.json提取实际输入，comparison.json明确第二步未到达。README提供既有CLI入口，复跑时需新输出目录。新增033完整快照保留本轮代码与失败证据；此前快照均保留。

historical-integrity.json核验原335份报告未改；config-preservation.json核验DeepSeek三个变量在进程与Windows用户/系统层前后相同，不记录值或凭据摘要。没有远程模型调用、依赖安装、下载、数据库结构或迁移；只使用既有临时库并在导出后清理。代码回退9ab7e6b可恢复旧规划视图，不需要恢复数据库或环境配置；保留失败报告供后续审查。本轮结束，A9真实诊断未验收，A10继续暂缓。
