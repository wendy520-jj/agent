# 面试演示与代码导读

## 30 秒介绍

我做了一个单机模拟运维 Agent，研究模型能否在三次工具预算内取得可复核证据。调查用 LangGraph 编排，程序保存工具结果、证据编号和模型原文。做对照时，我发现模型会提前结束，也会在缺少基线时把单点值写成“偏高”。我因此拆开评估查询覆盖、报告结构和语义支持，并将模拟修复放到独立审批入口。

## 演示顺序与现场追问

从仓库根目录运行 `python -X utf8 -B -m interview_demo`。以下路径都可以在面试时直接打开。

### 1. 为什么任务成功却不能自动执行？

[演示入口](../interview_demo.py) 调用 [调查演示](../aiops_evidence/__main__.py)，直接向 IncidentService 投入两次合成样本，经 Worker 处理后用 TestClient 调用任务详情。展示者应分别指出任务完成、报告待审、动作未批准三个状态。模拟规划是固定脚本，不用它评价模型。

- [检测](../app/monitor/detector.py) 默认规则按服务、指标和规则维护状态。错误率连续两次严格大于 0.05 触发，连续两次严格小于 0.03 恢复。双阈值减少边缘反复开关。该规则不会自动成为任意历史报告可引用的证据。
- [数据库](../app/persistence/database.py) 用活动指纹唯一索引防止并发重复事件。事件关闭后相同指纹可以形成新事件。`tasks.incident_id` 唯一，重复提交同一事件不会生成多份任务。
- [任务服务](../app/tasks/service.py) 的 claim、save_progress、finish 把认领与长耗时调查分离。租约超时后可能重新执行。提交时检查当前认领身份与有效期，防止旧 Worker 覆盖新结果。检查点用于追踪，不能据此宣称任意节点都能无损续跑。

### 2. 程序和模型分别决定什么？

[EvidenceGraph](../aiops_evidence/worker.py) 使用 [LangGraph 基础图](../app/investigation/graph.py)。纯动态模式由模型提出查询或 finish。固定组由程序按依赖、延迟基线、手册的顺序读数据。混合组只为 orders 预取五分钟依赖和手册，保留一次可选查询。预取仍经过参数、服务范围、重复请求、额度及持有权检查。尝试查询不保证查到数据。

**为什么还要保留固定组？** 两个已测条件中固定组覆盖了相同的依赖状态，调用更少。若业务目标是固定检查清单，优先选固定组。混合模式的价值需要在确实存在多种补证路径的任务中验证。不要将固定查询解释为模型主动改道。

**一次慢请求会怎样？** [InferenceManager](../app/inference/manager.py) 用实例级信号量限制并发，总时限包括等待和退避，单次请求另设超时。多个进程或 Manager 没有共享限流。调查图、任务、租约分别限制不同范围。演示 Worker 使用 Mock，云端评测直接跑图与报告，不能用云端结果宣称已验证真实长任务的租约续期。

**为什么检索命中仍会答错？** [手册检索](../app/rag/retrieval.py) 按词频、逆文档频率及长度归一化打分，[别名层](../app/rag/retrieval_v3.py) 处理查询词。项目没有训练向量模型。手册能支持方法或条件规则，现场数值要查观测。规则写着“错误率升高时”不能证明这次错误率已升高。引用存在、原文相符、主张受支持、规则适用是四个问题。

### 3. 如何避免重复执行，如何验证恢复？

[审批](../app/approvals.py) 与 [模拟执行](../app/simulation.py) 使用独立的本机入口。审批绑定单调发布版本，A→B→A 仍是新发布。执行事务复查批准、过期、撤销、版本与上下文。不同审批可以有不同收据，数据库用事件和动作的唯一约束限制效果。失败回滚数据库写入，这一保证不涵盖外部服务。

[恢复演示](../app/recovery_demo.py) 使用独立的受控审批夹具。首次效果记录样本 ID 水位，验证还要求时间严格晚于效果，同服务同指标。旧样本、一个新样本、重复时间分别得到 pending。第二个合格新样本后 verified，重放仍只留一条记录。恢复与模拟动作在时间上相关，未证明因果。

### 4. 用真实失败说明如何评测

打开 [R2 原始请求与回答](../evaluations/hybrid_v1/live/R2-hybrid/paid-calls.json) 与 [Trace 和证据目录](../evaluations/hybrid_v1/live/R2-hybrid/result.json)。先看依赖工具的失败记录，再找规划备注和报告中的 `cand-db-pressure`。错误率 0.15、延迟 590ms 都是单点。报告一边承认缺少对照，一边使用“同时偏高”。这是语义缺陷，JSON 合法并不能排除它。

- 动态组没查依赖，故障应记为覆盖未验证。混合组实际遇到失败且正确报告失败，这一点可以单独记分。
- [工具定义](../app/tools/investigation.py) 中依赖观测只有耗时和超时次数。服务状态、连接池配置应由接手人去对应系统核查，不能承诺现有工具能返回。
- [核验脚本](../versions/122-a11-hybrid-pair/verify.py) 检查原始回答、状态和费用。[逐例复核](../versions/122-a11-hybrid-pair/REVIEW.md) 单列语义问题。两组历史案例已反复调试，不能据此声称泛化。

## 快速定位接口与存储

| 操作 | 入口 | 持久化位置 |
|---|---|---|
| 手动采样、触发检测 | GET /api/v1/metrics/simulated，POST /api/v1/detections/run | metric_samples、detector_states、incidents、incident_evidence |
| 事件入队与任务详情 | POST /api/v1/incidents/{incident_id}/tasks，GET /api/v1/tasks/{task_id} | tasks、task_steps |
| 取消与复核记录 | POST /api/v1/tasks/{task_id}/cancel，GET /api/v1/tasks/{task_id}/reviews | tasks、diagnosis_reviews |
| 通知及审批记录 | GET /api/v1/tasks/{task_id}/notifications 和 /repair-requests（同前缀） | notification_records、repair_requests、repair_decisions、repair_revocations、knowledge_releases |
| 模拟效果及恢复 | 本机 CLI，见 README 的 A8 章节 | simulated_repair_effects、simulation_executions、recovery_records |

路径与参数以 [FastAPI 路由](../app/main.py) 为准。模拟采样 GET 会写数据库，演示请优先使用临时库入口。

## 简历可用表述

**AI SRE Agent｜Python、FastAPI、LangGraph、SQLite**

- 实现模拟告警检测、活动事件去重、任务租约与调查 Trace，按服务范围校验工具参数，记录模型调用延迟、Token 和费用估算。
- 实现基于运维手册与观测证据的调查流程，比较动态、固定、混合三种取证策略。通过历史回答回放定位提前结束、缺少对照的比较和引用不匹配问题。
- 在独立模拟修复流程中实现审批版本复查、撤销、事务幂等与恢复取证，验证两张执行收据只产生一次模拟效果。

## 交付边界与后续优先级

1. **未具备生产闭环。** 当前展示分两条路径。若要连通，首先定义新版草稿与人工复核记录的绑定、失效及拒绝路径，不能让草稿直接触发执行。
2. **证据质量未解决。** 保留原始失败，后续优先验证候选条件和工具能力边界。不要在新案例出结果前承诺准确率提升。
3. **部署有前提。** 演示依赖仓库中的手册和历史文件，需从完整检出目录运行。单机 SQLite、模拟采样和本地操作人标签不能替代高可用调度、身份认证或真实变更审计。
