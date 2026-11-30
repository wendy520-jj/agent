# A8 下一小步：撤销已批准的模拟修复授权

基线bb4c579。本步只补审批撤销记录及有效性查询，执行器继续暂缓。所有模型、复核和批准/撤销演示都是明确标明的受控夹具，不是真人授权或模型效果实验；没有真实模型API调用、修复执行、依赖安装或运行库升级。

## 行为与边界

```mermaid
stateDiagram-v2
    pending --> approved: 独立批准
    pending --> rejected: 独立拒绝
    approved --> revoked: 追加绑定精确批准的撤销记录
    approved --> expired: 超过有效期
    approved --> stale: 上下文或发布版本变化
    expired --> revoked: 仍可记录主动撤销
    stale --> revoked: 仍可记录主动撤销
```

撤销不改原批准决定、提案、诊断评分、Task.result或通知快照。revoked为不可恢复的终态视图，优先于expired/stale；知识库A→B→A、原批准收据重放、旧请求重放都不会恢复它。重新授权必须新request_id、新决定，并重新经过当前版本/上下文检查。

撤销不是撤回待批请求，也不是修复补偿；pending/rejected无可撤回的批准，拒绝撤销。尚无执行器，因此没有承诺撤销已经开始或完成的操作。未来执行消费必须在同事务中重查撤销与发布状态，不能直接消费历史approve收据。

## 模块与接口

- `app/approvals.py::RepairRevocation`：revocation_id、request_id、approval_decision_id均为UUID；request_sha256绑定精确提案；reason要求非空；拒绝额外字段。
- `ApprovalService.revoke`：可信本机operator标签，BEGIN IMMEDIATE内查重、核对真实approve决定及其请求关系/请求哈希，然后追加记录。不访问知识库文件、不校验旧审批是否尚新鲜，不调用模型或外部工具，因为撤销只减少授权。
- 同revocation_id、同内容、同操作员重试返回同收据；换内容/身份标签冲突。另一ID重复撤销同请求也冲突；request_id与approval_decision_id均唯一，防并发重复。
- `ApprovalService.decide/list`：原批准同ID重放仍是不可变历史收据，当前状态以list为准；新决定不能恢复已撤销请求。GET任务repair-requests新增revocation_record，effective_status可为revoked，execution_available仍false。
- 知识库文件不可读/解析失败时，查询仍返回撤销历史，knowledge_files_available=false，未撤销的原批准不能显示为有效approved；不回显解析错误正文。实际撤销不依赖文件读取。
- `app/persistence/database.py`：新增repair_revocations表与禁止UPDATE/DELETE的触发器，沿用单事务初始化。
- `app/revocation_demo.py`：真实临时Worker/SQLite/进程内API演示，原批准保留→撤销→另提新单独立批准；模拟执行次数0。

没有新增HTTP写入接口或模型工具。现有GET `/api/v1/tasks/{task_id}/repair-requests`只读，POST405；工具revoke_repair未知并拒绝。身份仍是本机OS账户及文件权限，operator只是可审计标签，不是认证凭据，不宣称企业RBAC或多级审批。

## 新表

repair_revocations字段：id TEXT PK，request_id TEXT UNIQUE FK，approval_decision_id TEXT UNIQUE FK，request_sha256，revoked_by，reason，created_at（服务端UTC），submission_sha256。精确请求与批准关系由服务层在同一事务内检查；不直接信任客户端声称的批准状态。普通业务连接不能更新/删除记录，这不抵御数据库管理员或可修改代码的本机用户。

## 使用与复跑

撤销JSON必须列出具体的批准决定ID及精确请求哈希，不能仅用task_id撤销不明动作。先独立查看审批单和原决定，再由可信本机操作员提交：

```powershell
.\.venv\Scripts\python.exe -X utf8 -B -m app.approvals --database <已升级演示库> revoke --file <撤销JSON路径> --operator <本机标签>
.\.venv\Scripts\python.exe -X utf8 -B -m app.approvals --database <已升级演示库> list --task-id <任务UUID>
.\.venv\Scripts\python.exe -X utf8 -B -m app.revocation_demo --output reports/a8-approval-revocation/demo-next
.\.venv\Scripts\python.exe -B -m pytest -q -p no:cacheprovider tests/test_approvals.py
.\.venv\Scripts\python.exe -B -m pytest -q -p no:cacheprovider
```

CLI延续16KiB限制，不初始化或迁移数据库。演示拒绝覆盖输出目录，临时库自动清理。demo/revocation-lifecycle.json保留原请求/报告、受控复核、批准/撤销原始输入与收据、撤销前后视图，以及新请求独立批准记录。原任务不变、事件open；最终旧单revoked、新单approved，两者execution_available=false。

## 升级、失败恢复与安全回退

部署前停止API/Worker/审批写入进程，用SQLite backup API备份到新文件并验证可读，再执行原initialize_database(Path('明确路径'))。新增表/触发器不重写旧审批、决定或发布版本，不补造历史撤销。重复初始化安全；晚期DDL失败整事务回滚，专项测试证明新表不存在且原批准行完全不变。撤销INSERT失败同样回滚，无假成功或半条记录，原批准维持原状态，操作者须核实后重试。

```python
import sqlite3
with sqlite3.connect('data/aiops.sqlite3') as source, sqlite3.connect('data/aiops.pre-revocation.sqlite3') as backup:
    source.backup(backup)
```

不能回退bb4c579并继续依赖旧授权查询，因为旧版不识别撤销，可能把原approve当作有效。失败恢复时保持审批/执行停用，保留故障库、完整发布账本及撤销审计，修复后重新初始化。确需恢复备份时先另行保存当前数据库，关闭所有连接，使用backup API恢复；恢复旧备份可能丢失撤销并复活旧授权，必须先恢复完整撤销/发布历史并复核，再开放授权功能。Git不恢复数据库，禁止靠删表或旧备份直接解除撤销。本轮未对用户运行库执行这些操作。

## 测试与学习点

首轮专项49项通过，有1条由测试将UUID字段直接替换为字符串引起的序列化警告，保存在targeted-tests.txt。测试改为通过实际schema构造变体后重新专项验证，首轮输出不覆盖。最终专项及全量结果见targeted-tests-final和offline-tests文件；无模型效果结论。

新增覆盖：撤销及原批准保留、重复/冲突/并发撤销、待批/拒绝不能撤销、跨请求批准ID和哈希拒绝、过期/失配/坏知识库仍可撤销、A→B→A不恢复、撤销写入失败回滚、CLI与工具权限边界、重复升级和DDL失败回滚、实际Worker演示。

应能解释：为什么原批准不可改而撤销另存；为什么不能通过重放旧收据恢复授权；为什么收回授权不依赖旧知识库；撤销记录与当前有效状态有什么区别；为什么撤销不等于终止已经执行的动作；为什么未来消费检查必须与撤销共用事务边界。

本步完整快照023，保留所有旧版本和报告，功能分支供验收，不合并main，不推进执行器。

最终真实结果：专项50 passed in 15.05s，全量422 passed in 50.82s，退出码均0、无警告，新增14项。演示退出码0。
