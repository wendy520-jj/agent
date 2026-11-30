# A9 本机规划：动作说明与回答格式分离

基线 586103e，功能分支 fix/a9-planning-response-format。仅本机规划输入、相关离线回归和审查材料；A10 继续暂缓。没有依赖、数据库结构或远程配置修改。

## 原始失败逐字段定位

依据：`../a9-completed-query-planning/run-001/model-calls.json` 第一项的 `request.messages[0].content` 与 `raw_response -> choices[0].message.content`；原错误在 `../a9-completed-query-planning/execution-checks.json`。原文件不覆盖，本轮抽取副本为 `previous-first-request.txt`、`previous-first-answer.txt`，机器可核对映射在 `source-field-audit.json`。

|原回答字段|实际来源与原校验结果|
|---|---|
|action=call_tool、tool=search_runbooks|合法 Decision 字段；选择查询并不意味着查询已执行。|
|parameters_schema_ref|与输入 available_actions 的 search_runbooks 项完全相同；extra_forbidden。|
|constraint|与该工具项 constraint 完全相同；extra_forbidden。|
|notes|原样等于 finish 项 instruction，类型为字符串；list_type。|
|parameters 缺省|Decision 默认空字典，不能谎称这也是当时顶层 Schema 错误；原运行尚未到工具参数校验。|

`app/investigation/graph.py` 的 InvestigationDecision 原本已有 notes 的 array/items:string/maxItems:5，额外校验每项不超过200字符；提示文字是“finish仅给notes”。但可选动作对象混有 parameters_schema_ref/constraint/instruction，长得像回答，且没有具体 notes 列表示例。这是输入呈现混淆的证据，不是放宽 Schema 的理由。

## 最小修正及不变项

只改 graph.py 的 `_prompt` 本机分支和 `_local_planning_input`：模型可见输入改成工具名称列表 available_tools、未完成历史参数组合 uncompleted_history_parameters、finish_allowed；保留 completed_queries、原查询参数、证据来源、数值、状态及额度。内部 `_local_action_context` 候选生成和去重完全不变，不再把动作元数据对象序列化给模型。

提示分为“动作说明，不是回答模板”“回答格式”“中性格式示例”“本次调查输入”。明确 call_tool 的 action/tool/parameters 和 finish 的 action/notes；notes 是最多5项、每项最多200字符的 JSON 字符串列表，不能是单个字符串。示例不包含本例服务、数值、证据编号或根因：

```json
{"action":"call_tool","tool":"search_runbooks","parameters":{"query":"通用排查步骤"},"notes":["准备查询通用资料。"]}
{"action":"finish","notes":["证据仍不完整，待人工复核。"]}
```

两行各是独立格式示例，模型应输出一个对象，不是同时输出两行；示例不要求模型选该工具。service 仍由原服务端注入，未改变工具 Schema。非本机提示保留原内容。

`execution-contract-integrity.json` 记录 AST 与文件对比：Decision、_plan、_prepare_tool、_execute_tool、run、候选生成、Manager、Worker、工具、报告校验及评分均保持不变。不修复或强制转换非法回答，不把重复请求转成成功。

## 离线回归

`first-input.*`、`frozen-second-input.*` 是离线渲染，不是新增真实调用。冻结源仍为 `../a9-second-plan-ab/frozen-state.json`；其中原历史 notes 保留，不能将其中未受支持的旧措辞视为本轮结论。

首轮15组历史参数可选；冻结第二轮剩14组，已完成 error_rate/10min 排除，其他查询和 finish 保留。额度0仅可 finish。原重复请求仍被 repeated_tool_request 拦截；其他查询可返回 no_data 而不会被伪造为正常。旧非法回答分别在首轮和冻结第二轮回放，仍为 invalid_model_output，无额外工具执行。新中性示例通过原 Decision Schema；本轮真实第一、第二轮回答也保存离线参数回放测试。

真实测试输出：`targeted-tests-final.txt` **101 passed**；`full-tests.txt` **583 passed in 85.94s**，使用临时测试库，无运行库迁移。命令和退出码见同名 JSON。初次99项的输出单独保留在 targeted-tests.txt。

## 同案例完整调用一次的实际结果

使用既有 local_investigation CLI、同一中性告警和观测数据，仅事件/任务 UUID 新建。CPU Qwen2.5-0.5B-Instruct Q4_K_M，模型及运行包 SHA 校验通过；6线程、8192上下文、规划输出512、报告2048，最多3次规划/2次工具、零重试。调用40秒、Manager45秒、Graph60秒、报告45秒、handler110秒、租约135秒保持原值。预检对首轮和冻结第二轮计数为1989/2389 Token（包含聊天模板，与真实新 UUID 请求略有差别），加512均低于8192；预检没有生成。

1. **首轮合法且实际查询成功**：`planning-output-01.txt` 为 query_metric_baseline，parameters={metric:error_rate, lookback_minutes:5}，notes=[准备计算告警率。]。服务端展开告警前5分钟窗口，查到2条样本；均值 0.009999999999999998 ratio，最小0.009、最大0.011。该历史参考不证明当时健康；告警0.18仍在 alert:0。
2. **第二轮实际再次选择相同查询**：`planning-output-02.txt` 为 query_metric_baseline，parameters={service:orders, metric:error_rate, lookback_minutes:5}，notes=[准备查询历史误差率。]。顶层 Decision 合法，但多了本应由服务端注入的 service。BaselineLookbackQuery 的 extra_forbidden 首先拒绝，Graph 以 invalid_history_parameters 停止；没有执行第二次工具，未到重复指纹判断。不能说“去重判定成功”，也不能说模型已学会避免重复。
3. **任务 failed，事件 open，未生成诊断**。第三轮/finish、报告结构、报告事实、引文支持和人工语义均**未验证**。两条 notes 只说明拟查询事项，没有复述0.18或历史均值；因此没有充分依据宣称模型已能在诊断中区分二者，也没有报告可评分。原 CLI 的 manual_review_status=pending 保留，本轮 reached-step 人工复核另存 manual-review.json。

原文、实际请求、Trace 和任务状态见 `run-001/`，规划输入/输出逐轮另存。`execution-checks.json` 保留两轮 Schema/参数检查错误及 Token；`manual-review.json` 如实记录未到达步骤，没有伪造诊断或追加真实调用。

合计2次本机生成，输入 **4371**、输出 **85** Token，真实 Worker 任务约 **19.07秒**；远程调用0，API费用0。模型服务已停止。DeepSeek 进程/用户/系统级配置前后哈希一致，未记录密钥或输出其内容。

## 历史、快照、回滚与限制

371份既有报告字节不变，旧评分不重判；依据 historical-integrity.json 和 historical-hashes-before.json。敏感信息扫描结果见 credential-scan.json。原始项目记录不做脱敏覆盖；ZIP只对导出副本脱敏。

新增独立快照 `versions/034-stage2-a9-planning-response-format`，保留此前快照。无DDL、无迁移、无需旧数据升级；如需回滚代码，可从586103e创建回滚分支，保留新历史报告。此轮仅修正回答格式呈现，首轮格式改善不等于重复查询问题或完整诊断验收通过。停在A9本小步，A10未开始。

复现离线：`.venv\Scripts\python.exe -B -m pytest -q -p no:cacheprovider`。`run-local-once.py` 为已执行的一次性本机实验封装，会拒绝覆盖本轮结果，不应再次调用。后续重跑需新的用户指令和新输出目录。
