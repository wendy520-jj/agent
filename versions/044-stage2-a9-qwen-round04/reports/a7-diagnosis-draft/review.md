# A7：当前调查证据到结构化报告草稿（2026-11-30）

本步仅在独立功能分支增加显式启用的HTTP Mock报告阶段。真实模型API调用0次、费用0元，既有请求、回答、评分及费用账本不改写。未安装依赖、修改DDL或访问运行数据库；演示和测试使用临时SQLite。

## 调用关系与职责

```mermaid
flowchart LR
    W[Worker领取任务及租约] --> G[只读LangGraph调查]
    G --> C[从本次实际结果建立证据目录]
    C --> M[同一Inference Manager生成报告草稿]
    M --> S[严格Schema与事实检查]
    S --> P[逐结论引文出处校验]
    P --> R[等待独立语义复核]
    R --> T[任务API返回结果及Trace]
```

- `app/investigation/report.py`：DiagnosisDraft、证据目录、提示词、生成封装与核心评分函数。输入来自当前调查，不复用早期固定五项事实常量。ReportReview是可信服务端复核数据契约，不是模型输出，更不是操作审批。
- `app/investigation/report_mock.py`：受控离线策略。根据实际查询结果选择后续工具，并生成仅包含观测、方法与证据缺口的草稿；不伪造根因。不代表真实模型的规划或诊断能力。
- `app/worker.py`：可选report_mode，报告前再次保存进度并校验所有权，报告后保存原文、请求prompt、调用记录及检查结果。报告为Worker独立阶段，trace.phase=diagnosis_report，不计入graph.model_calls；所有请求数应另加报告调用。
- `app/inference/manager.py`：返回finish_reason；已收到的有效ProviderReply发生截断或格式错误时，错误对象可以携带原始文本。日志仍只有调用元数据，不记录原文、凭据或HTTP错误正文。
- `app/investigation/worker_demo.py`：增加可选with_report，旧行为不变。`report_demo.py`输出新的有数据/无数据案例及受控评分反例，拒绝覆盖已有目录。
- `tests/test_diagnosis_report.py`：38项新增用例；原Worker、任务、图、API、推理、检索与历史评分测试一起回归。

## 事实、出处、语义分别检查

1. 事实：value必须为严格有限JSON数字，unit独立。ID、数值、单位与本次输入一致，初始指标必须全部报告；按Decimal比较数值，不因想要通过而放宽。历史参考是reference，不等于健康。无数据结果只记录availability，不补数值。
2. 引用关系：每条结论有独立ID，引用已报告且核对正确的事实；候选至少引用观测，不能只依赖历史参考。排查方法没有手册时必须写明缺口，但不能因此整体通过。
3. 出处：只接受本次检索返回、service匹配、当前捕获的语料快照中真实存在的来源，核对版本、正文及逐字引文。手册支持方法，不要求它包含本次具体指标值。
4. 语义：事实正确和出处有效都不能证明因果推断正确；需要分别审核摘要、每条结论以及每次引文条件是否适用。复核绑定报告与完整证据目录的哈希，内容变动或缺项使复核失效。
5. 总闸门：`assess_report()`内部直接计算integrity、方法支持完整性、复核完整性、结论语义、全部引文语义的逻辑与。不存在调用者事后补AND才挡住错误引用的问题。无引文时total=0，并显式empty_is_not_accuracy，不能称100%。

`demo/gate-counterexamples.json`包含同一受控草稿的两组构造复核：全支持可通过，四条引文之一不适用时为3/4、overall_passed=false。这些是门禁测试输入，不是原v3真实回答的重评分，也不是真人对新模型的评分。旧v3代码、原3/4及9/10审查材料原样保留。

## 实际演示结果

| 项目 | found | no-data |
| --- | --- | --- |
| 模型请求（全部Mock） | 5（图4+报告1） | 4（图3+报告1） |
| 已报告/可用数值事实 | 6/6 | 3/3 |
| 引文出处通过 | 1/1 | 1/1 |
| task_steps数量 | 18 | 14 |
| 任务状态 | succeeded | succeeded |
| 报告结构、事实及出处 | 通过 | 通过 |
| 报告状态 | needs_review | needs_review |
| overall_passed | false | false |

found的依赖查询和历史窗口均有记录；no-data只是依赖查询无记录，后续仍能查到手册，不能描述成所有工具都无数据。两例事件均open、approval_granted=false。报告没有宣称诊断已正确；任务succeeded只表示程序完成。

Mock响应未提供usage，Token和估算成本为null，usage_complete=false，不能伪造Token统计或把它写成0 Token。原真实调用预算累计估算不改变，不重新计算或重置20元上限。

## 超时、异常与保存

报告模式图12秒 + 单次模型总预算2秒，低于handler20秒预留4秒后的上限；租约45秒，重试0，输出上限2048。配置不匹配时领取前拒绝。2048不是对未来真实输出长度的保证，正式模型调用仍须先估算完整结构与累计预算。本步只允许HTTP Mock。

错误JSON、错误事实或模型自评分字段使任务failed，保留已收到的原文；finish_reason=length单独记truncated_output，不自动重试。HTTP 503正文不写入结果。手册无结果但如实列缺口可以完成草稿，状态needs_evidence、整体false。

取消或失去所有权后不能覆盖任务；在途请求可能完成，取消案例只保留最后合法partial快照，不能承诺其返回原文仍保存到被取消任务。最后进度写入失败时，若终态写入仍可用，则通过InvestigationTaskError保留已完成报告；数据库持续不可用不保证落盘。报告生成没有扩大工具权限或增加副作用动作。

## 测试与复跑

全量真实输出：`offline-tests.txt`，314 passed in 28.69s；包装脚本墙钟31.42秒，退出码0，见offline-tests.json。新增38项覆盖严格数值、事实ID/单位/完整性、变更输入、防伪引文、跨服务、来源快照、3/4总闸门、因果语义、旧复核失效、缺手册、截断留存、取消、持久化失败、配置预算及CLI隔离真实环境。

```powershell
.\.venv\Scripts\python.exe -B -m app.investigation.report_demo --output reports/a7-diagnosis-draft/demo-next
.\.venv\Scripts\python.exe -B -m pytest -q -p no:cacheprovider
```

## 学习与验收问题

- 为什么Task成功、事实核对成功和诊断语义通过是三件事？为什么不能通过模型自报overall_passed？
- 为什么必须按具体结论审核引文条件，而不是只检查quote是否存在？3/4为何不能整体通过？
- 为什么旧复核不能用于改过的报告，绑定哈希又为什么不能代替认证？
- 为什么调用前、保存后都校验租约，外部调用时不持有SQLite写锁？
- 为什么历史均值不是健康证明，未知数据不能补零？

## 回退和边界

没有DDL迁移或新依赖；旧数据不需升级。停Worker后可从1255a5a或016快照恢复代码并显式指向原数据库；保留原始数据、费用账本及历史报告，不通过删除记录回退。旧版本不解读新报告字段也不影响原表结构。017是本次完整文本快照，不改动001—016。

尚未实现：可信复核提交/认证API、审批与修复、真实动态模型质量评估、LangGraph节点级resume。ReportReview当前只能由可信Python调用者传入，并非生产安全边界。模型候选根因仅有结构与门禁测试，不能声称已经测得根因准确率。功能分支供验收，main仍在096fa4b，不擅自合并本轮。
