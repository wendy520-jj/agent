# A9 结束校验与中性告警真实调查

日期2026-11-30。起点f2aee3c235478ea1baab40af053f8642bc83169c；分支feat/a9-local-graph-validation。本轮完成代码修正和一次真实本机尝试，业务诊断未通过；没有进入A10。

## 代码与结束契约

- app/inference/local_probe.py / LocalProbeProvider.complete：普通成功必须有stop；length交由原InferenceManager拒绝以保留Token统计，其余原因（包括空值、空串、tool_calls、content_filter和未知值）返回completion_unconfirmed，原文和finish_reason保留。别名检查不放宽。
- stream_probe：先接收当前事件正文再处理它的stop；已有stop后，任何后续非空content（包括空白）返回stream_content_after_stop，保留该原始行但不拼接到合格正文。usage和[DONE]允许；此前length→stop仍失败。流式只是能力探针，不用于本轮非流式Agent决策。
- app/worker.py / Worker.__init__新增显式local_graph开关，未开启时保留原Mock限制。本机模式校验固定endpoint、模型别名、空Key、并发1和不重试，以及model→graph→handler→lease预算；声明前先校验，错误配置不领取任务。_investigate只在该模式使用LocalProbeProvider，仍由InferenceManager统一计时、Token、错误处理；_investigation_result区分实际本机模式和HTTP Mock。
- app/inference/local_investigation.py：独立本机配置和单事件CLI，使用TemporaryDirectory内SQLite、原IncidentService/TaskService/Worker/LangGraph与只读工具。LocalRecordingTransport拒绝非固定目标、Authorization、错误模型和超过4次生成，保存请求/响应正文及异常类型，不保存HTTP头。真实调用不使用Mock、不读取ModelConfig.from_env，不改DeepSeek。失败没有云端回退或自动重跑。
- tests/test_local_probe.py、test_local_investigation.py及test_worker_investigation.py：结束条件、传输边界、配置隔离、预算拒绝及完整Mock持久化路径。新增23个测试实例，没有降低既有评分或成功标准。

## 模型、内存与预算预检

仍为已下载的官方Qwen2.5-0.5B-Instruct Q4_K_M与llama.cpp b12774 CPU；启动前重新核验GGUF和ZIP的官方SHA256。没有下载或安装新依赖。

只读系统复核确认CPU为用户的Ryzen 5 7530U，系统可见物理总量15.31GiB；最初可用2.42GiB，宿主CIM复查约2.33GiB。可用量是瞬时余量，不能误写为机器总容量或模型分配量；没有关闭用户进程。memory-inspection.json保留说明。本次模型进程峰值工作集595.99MiB，不是整机峰值。本例失败不是OOM。

context从前一步2048调整为8192，仅用于容纳工具Schema与证据，threads=6、parallel=1、GPU layers=0、batch/ubatch=128不变。server-launch.json记录实际命令、加载/停止及内存；约1.521秒health就绪，完成后已停止本轮独有服务。结束码1来自主动terminate，调查CLI退出码2来自业务失败。

| 层 | 配置 | 约束和实际意义 |
|---|---|---|
| 模型 | attempt40s / total45s；retries0、并发1 | 每次调用包括排队，规划输出512，报告上限2048 Token |
| 图 | 60s；规划最多3次、工具最多2次 | 包含模型、工具和checkpoint，不是3×45秒的执行承诺 |
| 报告 | 图结束后最多45s | 仅图进入needs_review状态后才开始，不代表已实际人工审查；本例未进入 |
| Worker | handler110s | 60+45=105，另留5秒外围处理；现有检查要求至少4秒 |
| 租约 | 135s | 比handler多25秒，满足既有严格大于handler+10秒；不靠续租 |
| 请求总数 | 最多4次生成 | 最多3次规划加1次报告；本例实际3次 |

preflight.json：只用本机/apply-template及/tokenize进行不生成文本的预检，中性UUID模板输入约1346 Token，预留512输出后仍有6334上下文余量。实际任务UUID/模板处理可有差异，第一请求实际usage为1340输入，不能用估计值替代。后续报告输入尚未产生，不伪造预检数值。原Manager的16000字符输入限制保留。

## 一次真实调查的原文与结果

run-001/initial-alert.json仅含新生成中性事件UUID、orders、告警时间及当时三个指标：error_rate=0.18 ratio、latency_ms=1500 ms、db_connections=24 count。run-001/model-calls.json保存每次实际请求和完整HTTP响应。execution-checks.json实际解析第一请求，确认它等于该告警且没有Tool results、scenario_id或fixture_id。正常基线/依赖观测只可能通过后续工具获得，未预取进首轮提示。

业务观测来自现有合成回放夹具，不是真实生产系统；模型输出、动态路由、数据库任务和工具执行是本次真实运行。模型使用原图提示词，只启用Provider已有json_object输出选项，未强制根因或工具答案。

| 调用 | 模型动作 | 真实结果 | Token 输入/输出 |
|---|---|---|---|
| 1 | query_metric_baseline，error_rate，start=end=告警时刻 | end必须严格早于alert_at，原BaselineQuery.historical_only拒绝，invalid_parameters | 1340 / 142 |
| 2 | 再查相同时间的基线，显式加入limit100 | 再次invalid_parameters；没有返回任何基线数据 | 1389 / 146 |
| 3 | 再次提出同样基线查询 | 已耗尽2次工具额度，未执行第三次工具，图停止tool_budget_exhausted | 1422 / 150 |

三个响应HTTP200、别名正确、finish_reason=stop、Decision Schema通过。这只说明调用/结构成功，不说明工具参数和诊断正确。合计输入4151、输出438 Token；后两次原始usage有缓存详情，Manager通用cache字段仍为null，不虚填0。约21.996秒的单例包含缓存复用，不能作为吞吐或性能实验。

run-001/outcome.json和trace.json保留原任务结果、3次模型记录与2次工具错误，任务failed、事件open、未授权审批或修复。任务导出包含12条step。本次实际生成3次，无远程调用，API费用0USD，不含电费。没有为改善结果再次运行。

报告阶段在图失败后按原控制流跳过。run-001/diagnosis.json的raw_output=null、not_generated_reason=tool_budget_exhausted，因此没有diagnosis-raw.txt；不能把规划notes重命名为成功诊断。三个planning-output-NN.txt是规划原文副本，不是新增报告。

## 分项复核与失败归因

manual-review.json是本次独立源码/证据人工式复核，不是另一个LLM评分，也没有写入审批或篡改原outcome的pending状态。

- 结构/结束：三次规划通过；没有正式诊断，所以诊断结构未评估。
- 数值：0.18、1500、24都能在初始告警中找到，第二次notes“已知的观测值”与输入一致。
- 语义：第一次“Baseline observation for error rate is 0.18.”无基线来源；第三次“已查询到告警时已知的观测”暗示查询取得了数据，但两次工具均错误。数值复述对不能抵消支持来源错误，均明确记为不支持。
- 引用：没有进行RAG查询、未生成引用或正式诊断，标为未评估，不能把空引文算100%正确。
- 工具：2次实际执行请求参数合法数0；第三次只提出未执行。工具名称在允许集合不等于工具选择业务正确率；没有单一路径oracle，不编造准确率。
- 整体：execution-checks.json按task_succeeded AND diagnosis_generated AND report.checks.overall_passed计算为false；人工复核也未通过。不是模型HTTP失败、截断、超时或OOM。

根本暴露的是历史时间窗口参数推理失败和错误后不调整，以及不受证据支持的表述。次数上限正确阻止了继续消耗，不把扩大预算当本轮修复。后续可单独审查字段级错误反馈和剩余额度提示；不在本轮改工具契约、改评分或重跑实验。A9“有用真实诊断”尚未验收，A10继续暂缓。

## 测试、历史与回退

修复前结束校验新增9个实例，7失败/2正常对照通过，完整before-fix-tests.txt/.json保留。第一次专项150通过/1失败：成功Mock策略原要3次工具，超过本轮2次预算；仅调整测试成功夹具为依赖→手册→finish，真实模型提示和服务端额度均未改，失败输出targeted-tests.txt保留。最终专项151 passed（19.06秒），全量534 passed（76.64秒），命令和退出码见对应json/txt。

README给出独立启动、CLI和测试命令。原202份报告、历史评分与预算账本未改；historical-integrity.json保留逐文件字节摘要。config-preservation.json核对三个DeepSeek变量在进程、Windows用户/系统层前后相同，不记录值或凭据摘要。

未改数据库结构，无迁移；仅新建并清理临时库，原任务持久化和租约栅栏不改。代码回退可切回f2aee3c，保留029快照和本轮报告；回退会恢复旧结束校验误报，不应继续用旧探针作严格验收。无需回退数据库或环境配置。

官方接口参考（2026-11-30核对）：https://github.com/ggml-org/llama.cpp/blob/b12774/tools/server/README.md ，/apply-template及/tokenize只作格式化和分词，不是额外生成请求。没有Python依赖安装、训练、GPU实例或任何RL项目变更。本轮提交后停止，等待审查。
