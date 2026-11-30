# A7 调查图接入单机Worker（2026-11-30）

本步完成事件任务入队、Worker领取、真实LangGraph执行、SQLite进度/Trace保存和既有任务API查询的离线闭环。模型决策全部为HTTP Mock，真实模型API调用0次、费用0元。历史实验评分不变，没有安装依赖，没有数据库结构或运行数据库变更。

## 调用关系与学习重点

```mermaid
flowchart LR
    I[Incident创建时同事务入队] --> C[Worker领取attempt和租约]
    C --> S[中性InitialAlert]
    S --> G[LangGraph调查循环]
    G --> P[短事务保存进度并校验所有权]
    P --> M[HTTP Mock模型或只读工具]
    M --> G
    G --> F[最终租约校验及任务完成]
    P --> API[GET任务接口查询partial]
    F --> API
```

app/worker.py选择图模式并管理总时限；app/investigation/graph.py通过Runtime context接收私有进度回调和task_id；app/tasks/service.py复用原表保存进度与不可改写Trace；worker_demo.py演示业务链路；test_worker_investigation.py覆盖20项新增集成用例。Runtime回调闭包持有claim，不进入prompt、GraphState或JSON；模型调用记录仅关联中性task_id，不暴露租约token。

核心原则：**领取/持久化是短事务，模型或工具await期间不持有写锁；保存与完成都须核对当前所有权。** Runtime依赖与模型可见状态分离，才能同时保留进度与防止模型伪造任务身份。

## 状态和保存语义

| 情况 | tasks.status | 调查结果 |
| --- | --- | --- |
| 图正常结束 | succeeded | 图needs_review，diagnosis_quality=not_evaluated，approval_granted=false |
| 模型错误、循环或预算耗尽 | failed | 保留原因和已有证据，不自动再次请求模型 |
| 用户取消 | cancelled | 保留最后拥有任务时的partial快照，不能由迟到返回覆盖 |
| 租约过期后重新领取 | running，新attempt | 当前result清空，旧attempt快照留在steps，新图从初始告警重新开始 |

任务succeeded不是诊断正确、审批通过或事件恢复。partial只区分运行中快照与最终记录，不代表证据完整。取消后partial可能仍显示最后记录时的图状态，外层任务cancelled才是当前权威状态；approval_granted=false也不是已实现审批系统。

save_progress()在BEGIN IMMEDIATE短事务中同时校验status、attempt、lease token和到期时间，再原子写入快照和新Trace。复用原表：

- tasks.result_json保存当前attempt快照；领取新attempt时清空。
- task_steps/investigate为执行头步骤。
- task_steps/investigation_progress为本attempt最新快照，过期或取消后仍保留。
- task_steps/investigation_event_NNN逐条保存Trace，status=recorded只表示事件已落库，不表示该模型/工具动作成功。唯一约束去重；已保存前缀不能缩短或修改。

保存点在每次外部调用前及图结束时；上一调用完成结果随下一保存点或最终保存写入，并非所有节点输出立即落库。进程在保存点之间退出可能丢失未提交结果。没有LangGraph checkpointer或节点级resume，重启是整任务重试。取消不能立即杀死其他进程的在途调用，但下一调用边界会检查，旧claim也无法完成任务。

## 时限与调用保护

默认图内15秒、整个handler 20秒、CLI租约45秒。要求graph <= handler-4，lease > handler+10。原始快照和最终短事务受handler约束；SQLite线程在协程取消后仍可能运行至5秒连接等待上限，asyncio.run关闭线程池及最终提交还可能增加有界耗时，不能把20秒描述成绝对进程墙钟上限。租约余量与最终fencing共同阻止过期覆盖，未新增续租机制。

新增graph_mode只接受httpx.MockTransport且重试为0，CLI --graph-mock不读取真实endpoint或密钥，与--model-summary互斥。默认Worker和旧摘要模式不变。未来若开放真实多轮调查，必须先接累计费用预算，不能直接移除Mock限制。

## 实际演示和测试

demo/found.json、demo/no-data.json保存独立模拟事件的实际入队任务、每次Mock请求、模型回调中读到的已落库进度，以及任务/事件API响应。两事件的中性UUID不同；Mock策略只读取当前可见输入和工具结果。

两者均3次Mock请求、2次只读查询、12条steps（10条Trace事件加执行头和进度快照）。Task执行succeeded，图needs_review，Incident仍open。found查依赖后查历史参考；no-data得到无依赖数据后查手册。Mock不提供usage，没有编造Token或真实费用指标。

初次新增19项定向测试通过；相关Worker/图/任务/推理回归83项通过；初次全量275项通过，保留在offline-tests.txt。随后补充不可缩短快照断言并定向复验，见append-only-recheck.txt；再增加“工具执行中取消后不再调用模型”测试，最终新增20项、全量276项通过，输出见offline-tests-final.txt。

测试实际验证：运行中API查询进度；模型handler内独立SQLite写入证明无长写锁；异常保存且不自动重试；取消后不执行工具；旧租约不能覆盖新attempt；快照幂等与不可改写；写入回滚；图总时限；配置和租约约束；坏真实环境下CLI仍离线；实际子进程进入Mock等待后被终止，租约到期后旧快照interrupted、新attempt重新运行。进程测试证明整任务重试，不证明图断点续跑。

复跑：

```powershell
.\.venv\Scripts\python.exe -B -m app.investigation.worker_demo --output reports/a7-worker-investigation/demo-next
.\.venv\Scripts\python.exe -B -m pytest -q -p no:cacheprovider
# 只对明确选择的演示数据库消费任务：
.\.venv\Scripts\python.exe -B -m app.worker --database <演示数据库路径> --once --graph-mock
```

演示只使用自动清理的临时SQLite和进程内ASGI API。输出目录存在即拒绝覆盖。历史完整性见historical-integrity.json。

## 升级、恢复和验收边界

没有DDL或迁移，复用原tasks/task_steps表；旧数据继续由现有初始化逻辑读取。代码可回退096fa4b/015快照，先停止Worker并保留历史报告、预算账本和数据库。未完成任务按原租约/最大attempt规则重新领取；旧attempt快照留在steps，不直接作为图恢复输入。

本步没有结构化诊断报告/引用语义总闸门集成、人工审批接口、通知或修复动作。真实模型效果、诊断准确率与Token成本仍未测量。代码在独立功能分支等待验收，main保持上一验收点。
