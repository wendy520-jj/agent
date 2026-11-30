# A9 有限回看参数与同案例单次重跑

日期2026-11-30，起点68d4d0d66c54dd0b7626ba4bfb9ca6215af65ab4，分支fix/a9-bounded-history。本轮历史参数修复通过测试；真实调查仍未通过，A10未开始。

## 最小改动与权限边界

- app/tools/investigation.py新增BaselineLookbackQuery：仅metric和lookback_minutes；指标为既有五种，回看严格为JSON整数5/10/30，拒绝字符串、浮点、bool、空值及其他范围；extra=forbid，模型不能另给service、start、end、alert_at、limit。
- baseline_from_lookback：从InitialAlert中的受信T计算start=T-N分钟，end=T-1微秒，固定受信service和limit100，构造原BaselineQuery，再交原注册工具执行。没有在模型输出里寻找或信任告警时间。
- app/investigation/graph.py / InvestigationGraph新增history_lookback开关，默认false。只替换本机图中该工具的模型可见Schema/描述，不改通用Registry/API，不改其他工具、根因提示或报告契约。_prepare_tool先检查原额度，再展开选择，保留原service/alert_at校验和展开后的重复签名检查；Trace的requested_parameters与window_source展示选择和真实窗口。错误选择在执行前失败，不会获得额外重试。
- app/worker.py仅在已有local_graph模式启用该开关。app/inference/local_investigation.py仅增加预算清单中的新契约说明。模型、Provider、报告逻辑、输出上限、工作流时限与工具额度不变。
- tests/test_history_lookback.py新增21项：三种范围、类型/越界/附加字段拒绝、时区与naive时间、原严格结束校验、实际SQLite历史读取、排除当前/未来/其他服务/窗外样本、无数据、重复和原2次工具额度。

original-contract-integrity.json证明原BaselineQuery和query_metric_baseline的AST逐项与起点一致；原end<alert_at校验及SQL均未修改。浮点均值也没有为评分而改写或四舍五入。没有新增业务系统、工具权限、依赖或数据库结构。

## 预算与一次真实重跑

沿用原Qwen2.5-0.5B-Instruct Q4_K_M、llama.cpp b12774、context8192、CPU线程6、parallel1、GPU layers0、batch/ubatch128。启动前重新核验既有模型和运行时ZIP摘要，没有下载或安装。

单模型attempt/total40/45秒、图60秒、报告45秒、Worker110秒、租约135秒；3次规划、2次工具，最多另1次报告，总生成请求上限4。图内耗时包括模型/工具/checkpoint，不把3×45秒当作可用图时长。comparison.json逐项核对旧预算和模型配置完全相同，新清单仅增加history_query_contract。没有续租、增额或远程回退。

本机分词预检中性UUID模板输入约1284 Token，加规划输出512后仍有6396上下文余量；实际第一调用usage1280，预检不替代实际计数。server-launch.json记录服务约0.928秒就绪、观测峰值工作集596.08MiB，结束后已停止自己的服务。非超时、截断或OOM失败。

仍使用相同orders、告警时间及原始三个观测0.18 ratio / 1500 ms / 24 count；同一份回放夹具字节摘要保留。新事件与任务使用新UUID，与旧记录隔离；comparison.json明确same_event_uuid=false，不能称为相同事件ID或逐字相同完整请求。第一轮仅有中性告警及能力Schema，无预取的历史均值或故障标签。业务观测为合成回放，模型决策与工具执行为真实本机运行。

## 原文与新旧结果

| 项目 | 原68d4d0d运行 | 本轮单次重跑 |
|---|---|---|
| 规划模型调用 | 3 | 3 |
| 实际工具尝试 | 2 | 2 |
| 实际工具成功 | 0，均invalid_parameters | 2，均success/available |
| 历史时间窗 | 模型传入告警时刻，非法 | 服务端回看10及30分钟，严格早于告警 |
| 历史均值 | 未取得 | 两次均0.009999999999999998，样本数2 |
| 终止 | tool_budget_exhausted | tool_budget_exhausted |
| 正式诊断 | 未生成 | 未生成 |
| 输入/输出Token | 4151 / 438 | 4410 / 214 |
| API费用 | 0 USD | 0 USD |

本次真实窗口分别为2026-11-28T23:50:00Z和23:30:00Z开始，均在23:59:59.999999Z结束；受信告警为2026-11-29T00:00:00Z。样本真实时间为23:55和23:56，值0.009和0.011，保留historical_reference_not_verified_healthy，不冒充已验证健康。

第三次仍请求回看10分钟；原2次工具额度先被检查，第三次没有执行。图与Worker保存failed，事件仍open，不产生审批或模拟修复。约17.697秒的单例不能与旧约21.996秒组成性能结论；缓存、输出长度、事件UUID和有效证据不同，未做A10压测。累计输入Token增加，不能因输出变少就声称总Token降低。

run-001/model-calls.json保存实际请求/响应正文，trace.json保存真实图记录，outcome.json含任务与12条step；planning-output-01/02/03.txt是规划原文副本。报告阶段未进入，diagnosis.json明确raw_output=null，不补造diagnosis-raw.txt或把notes改名为诊断。

comparison/old-trace.json和new-trace.json、old/new-diagnosis.json、old/new-review.json均与所指原文件逐字节相同；comparison.json保留来源路径和Trace SHA256。原报告和原评分没有覆盖或重判。

## 逐项复核：不能用参数成功代替诊断成功

manual-review.json独立审查实际输出，不调用另一个模型，不写审批。原始outcome的pending复核字段保持原文，最终分析以本文件和新manual-review为准。

1. 第一次“已知的观测值为0.18，表示错误率。”与初始输入一致，未声称已查询到基线，支持。
2. 第二次“查询了订单服务的错误率，结果为0.18。”：0.18虽存在于初始告警，但已返回的历史查询均值约0.01；归因给查询结果的数值错误，语义也不支持。
3. 第三次“查询了订单服务的错误率，结果为0.18，未发现数据。”：两个工具结果均available且有2条样本，查询数值和无数据描述都与证据矛盾，不支持。

三次规划JSON/别名/stop和决策Schema均通过。两个实际工具参数合法，但允许的工具名称不是工具选择业务准确率；没有单一路径oracle，不虚报该指标。诊断结构、事实/引用因没有正式报告而未评估；没有RAG查询，不把空引用算通过。execution-checks.json按task_succeeded AND diagnosis_generated AND report.checks.overall_passed得false，人工式语义复核也未通过。

因此本轮解决了服务端历史参数构造问题；剩余为模型不正确使用有效证据且未及时结束。不能靠增加额度或放宽评分把本例判成功；本轮不再重跑，不顺便修改模型、工具结果精度、提示策略或评分规则。

## 测试、历史保护与回退

专项182 passed（22.57秒），全量555 passed（81.59秒），完整输出、命令与退出码见targeted-tests/full-tests的txt/json。新增21项回归；临时SQLite及HTTP Mock验证原流程与本机边界，没有测试调用远程模型。

config-preservation.json核对DeepSeek endpoint/model/key在进程、Windows用户与系统层前后相同，只在内存比较摘要，不记录值或凭据摘要。historical-integrity.json核验原233份报告与起点一致，并保存工作字节摘要。真实本地调用恰好3次，远程调用0，API费用0，不含电费。

README提供原独立服务启动方式与新的输出目录命令。快照030保留完整当前代码和证据，029及更早历史保留。无DDL或迁移；只使用清理后的临时库，不改运行库。需要代码回退可切回68d4d0d并保留本轮记录，但会恢复原本机原始时间参数契约；无需恢复数据库或DeepSeek配置。止于本轮审查，A9有用诊断仍未验收，A10继续暂缓。
