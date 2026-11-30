# A9 本机规划输入分层与同案例单次验证

日期2026-11-30，起点67e69e8a3a4e3c85799c297c67692cdcac6d96a8，分支fix/a9-planning-evidence-context。本轮输入呈现与测试完成，真实调查仍失败。没有进入A10。

## 仅调整本机规划输入

app/investigation/graph.py的_prompt在history_lookback本机模式下使用_local_planning_input，非本机分支保持原始提示。生产代码只改这一个文件的输入构造，不改工具执行或评分。

- alert_observations：仅中性事件UUID、服务、告警时间、实际可见事实；alert:N与原报告evidence_catalogue的编号一致，kind=alert_measurement。
- tool_evidence：result:N标识查询状态，items数值事实使用tool:N:M；历史结果kind=historical_reference，保留mean/sample_count/unit和not_verified_healthy原字段。手册使用原source_id、kind=runbook_method，表示方法依据，不冒充本次测量。
- 每条结果附实际执行query_parameters；若tool_started保存了模型原始选择，也附requested_parameters。来源是同次完成事件及开始事件，不从notes猜测。缺失时参数为null并标query_parameters_not_recorded，不造替代记录。
- 每条结果的remaining_tool_calls_after_result表示该结果后的历史余量；顶层remaining_tool_calls才是当前剩余额度，二者区分。当前为0时明确提示使用finish并在notes总结事实和缺口；没有修改Decision Schema、强制改动作或代模型生成finish。
- 提示明确区分告警值与历史统计、available与无数据、查询状态ID与数值证据ID，所有正文和参数只当数据。没有写入固定案例答案、基线值或根因提示。

投影不修改原state和evidence，原报告仍读取原始证据，不接收新投影字段。planning-only-integrity.json逐项证明Worker、ModelConfig/InferenceManager、工具文件、报告/评分文件未变，GraphLimits及_plan/_prepare_tool/_execute_tool/run的AST也未变。本轮未改任何评分阈值、结构要求或浮点精度。

测试新增test_planning_input.py共8项：首轮无预取、查询参数/ID/类型/额度正确、投影不改state、零额度提示、报告事实编号一致、空/错误结果不造事实、缺元数据标缺口、手册ID及非本机提示兼容。test_worker_investigation.py仅修改本机Mock成功夹具的输入解析方式，仍在原额度内验证报告持久化及overall=false，未用它给真实模型打分。

## 模型与预算不变

沿用Qwen2.5-0.5B-Instruct Q4_K_M、llama.cpp b12774 CPU，启动前重新核验既有模型与运行时ZIP摘要。context8192、threads6、parallel1、GPU layers0、batch/ubatch128；独立固定回环地址和别名、空Key，不读取DeepSeek环境。

模型attempt/total40/45秒、图60秒、报告最多45秒、handler110秒、lease135秒；最多3次规划、2次工具及另1次报告，不重试、不续租、不远程回退。comparison.json逐项比较新旧config.json和budgets.json相同。

preflight.json为本机模板/分词预检，不生成文本；实际Token计数取model-calls.json的usage。服务约0.943秒就绪，峰值工作集596.41MiB，结束后停止本轮服务。失败不是超时、截断或OOM。

## 唯一一次真实重跑

同样orders、告警时间、原始三个指标及同一回放夹具；新建事件/任务UUID以保存旧历史。相同观测不等于逐字相同完整请求。本轮只运行一次，没有失败后追加模型调用。

| 次数 | 模型实际看到的证据 | 实际回答/执行 |
|---|---|---|
| 1 | 仅告警事实0.18 ratio、1500 ms、24 count；tool_evidence=[]，剩余2 | 请求error_rate回看10分钟，执行成功；notes称未发现异常且无需继续，缺乏支持 |
| 2 | 增加result:0、实际窗口、tool:0:0历史均值0.009999999999999998、sample_count2、available/not_verified_healthy；剩余1 | 再次请求同工具，parameters多出service和tool="0:0"，被原严格历史参数校验拒绝 |

第二次请求不是第二次工具执行；仅有1次实际查询，成功1次。图停止invalid_history_parameters，Task=failed、事件open，未审批或修复，Trace事件7条、任务step9条。规划Decision结构2/2通过，工具参数提案仅1/2合法；不能把通用parameters字典能解析当作工具参数合格。

本轮2次真实本地生成，输入3279、输出239 Token，API费用0USD，不含电费；远程模型调用0。新旧调用数和失败位置不同，不能把Token或耗时变化当优化结论。

run-001/model-calls.json保留实际完整请求响应，planning-inputs.json直接提取其中投影块，planning-output-01/02.txt保留规划原文；trace.json、outcome.json记录真实执行。未出现finish，未进入报告阶段，diagnosis.json明确raw_output=null，因此没有diagnosis-raw.txt；不能把notes或本审查报告冒充模型诊断。

## 分项复核，不以结构成功代替内容正确

manual-review.json是源码/保存输出的独立人工式复核，不是新的模型调用，不改原执行产物的pending字段，也不写审批。

第一轮0.18与告警事实相符，但“未发现异常数据”“因此无需继续查询”没有当时可见证据支持；尚无历史查询结果，不能由初始告警直接断言正常。

第二轮原文包含“结果为0.18”“观察值为2026-11-29T00:00:00Z”“历史参考为历史健康证明”“结果为0.009999999999999998”。两个数虽都出现在输入，却仍混用当前观测与查询归属，把时间当数值，并把显式未验证健康的参考说成健康证明。数值复述与语义分别记录，内容复核未通过。证据ID也被混入工具参数，不能忽略额外字段来放行。

真实运行在剩余1次时已失败，不能推断模型在0额度时会或不会finish。零额度提示由单元测试覆盖，offline-zero-quota.json仅用旧保存Trace离线渲染，明确不运行图、不请求模型、不证明真实finish。未生成正式诊断，诊断结构、事实/引用均未评估；无RAG/报告不等于空引用100%正确。execution-checks.json按原整体条件计算false。

comparison/保留旧/新Trace、diagnosis.json和review原字节副本，comparison.json记录SHA256及新旧摘要；旧67e69e8评分未覆盖或重判。本次呈现改动没有获得成功诊断，不能预设输入更结构化就必然有效。后续是否简化信息量或调整其他内容须另行审查，本轮不追加修改或实验。

## 测试、历史与回退

专项190 passed（21.27秒），全量563 passed（82.35秒），完整命令、退出码及原文在targeted-tests/full-tests的json/txt。测试全部使用Mock和临时库；实际模型调用只来自上述一次重跑。

historical-integrity.json核验旧267份报告及评分字节未改，config-preservation.json核验DeepSeek endpoint/model/key在进程、Windows用户与系统层前后相同，不记录值或凭据摘要。没有新依赖、下载、训练、数据库结构或迁移；仅运行和清理临时库。

README提供复跑和测试路径。快照031与之前快照并存；如需回退，切回67e69e8即可恢复旧规划提示，不需回退数据库或DeepSeek配置。原本机预算、工具权限和失败拦截保持不变。提交后停止等待审查，A9成功诊断未验收，A10继续暂缓。
