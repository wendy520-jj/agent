# A8 小步二：模拟修复审批单（2026-11-30）

本步实现本机操作员提出具体模拟动作、单独批准/拒绝和查询记录，不执行模拟修复，更不执行真实基础设施操作。没有模型API调用、消息投递或依赖安装。演示和测试全部使用临时SQLite，复核与审批判定都是明确标注的受控夹具，不是真人授权或模型效果数据。

## 流程与职责

```mermaid
flowchart LR
    D[诊断报告] --> R[最新独立复核通过]
    R --> P[CLI提出具体模拟动作与参数]
    P --> S[保存不可变审批单及15分钟有效期]
    S --> H[本机操作员独立approve或reject]
    H --> C[复核报告 事件状态 有效期及事务内竞态]
    C --> A[保存不可变决定]
    A --> V[只读查询当前有效状态]
    V --> X[执行入口尚未实现]
```

- `app/approvals.py::RepairProposal/ServiceTarget`：严格额外字段拒绝。只接受simulate_restart_service、同事件service、期望attempt和最新review_id。无shell、主机、任意工具名、真实重启或模型自批字段。
- `ApprovalService.propose`：重新调用已实现的ReportReview校验，要求最新复核确实通过当前证据/手册检查、任务仍成功且事件仍活动。事务外准备，事务内再次比较上下文才插入。
- `RepairDecision/ApprovalService.decide`：决定绑定request_id和完整request_sha256；approve再次校验上下文和到期时间，reject可以拒绝过期单但不能开启执行。每张单只有一条终态决定，不能approve/reject反复改判。
- `ApprovalService.list`：结合当前数据库状态、知识库快照和服务端时间派生pending/approved/rejected/expired/stale。原决定为approve不等于当前仍有效；execution_available始终false。
- `app/persistence/database.py`：repair_requests、repair_decisions、外键/唯一约束与不可更新删除触发器，沿用原增量初始化事务。
- `app/main.py`：仅增加GET `/api/v1/tasks/{task_id}/repair-requests`；POST405，无任务404。写入只在可信本机CLI，不注册给模型工具。
- `app/approval_demo.py`、review_demo可选本机演示回调：复用实际临时Worker，生成待批、受控批准、受控拒绝与推进测试时钟后的过期视图；不修改旧报告。

## 绑定什么，为什么绑定

request_id与decision_id分别是提交幂等键。同ID同内容与同操作员重试返回原收据，不刷新有效期、不重新授权；同ID换内容、目标、任务或身份标签拒绝。另有request_sha256绑定动作、参数、请求理由、操作员、上下文和有效期，批准时必须提交查看到的精确哈希。

上下文包含任务状态/attempt/完整result、最新复核行、事件行、当前incident_evidence和同fingerprint的detector_states；知识库另存corpus_sha256。新复核即使再次通过，也会使旧审批单失效，避免把另一份判定沿用为授权。正常恢复进度改变或事件resolved同样使旧单stale，不只检查报告中的旧指标。

这里绑定的是数据库当前已处理的事件/检测状态，不是实时基础设施。未送入检测的新增原始指标不在该上下文内，也没有对报告年龄另设健康保证；未来执行前仍必须获取新观测并重新检查。15分钟是本机演示策略，使用服务端UTC时间，不使用客户端传入的时间，恰好到期即失效。没有后台定时器改表，状态在查询/批准时派生。

独立复核通过只说明报告与证据一致，不证明重启就是正确修复。动作与理由由本机操作员明确提交，本步不会由模型自动从候选根因推导执行。报告、复核、通知、审批四类记录分开，不修改原Task.result、旧评分或Incident状态。

## 数据表

| 表 | 必要字段/约束 |
| --- | --- |
| repair_requests | id PK；task_id/incident_id/review_id外键；attempt>=1；action仅simulate_restart_service；parameters_json；requested_by/reason；created_at/expires_at；context_sha256/corpus_sha256/request_sha256/submission_sha256 |
| repair_decisions | id PK；request_id UNIQUE外键；decision仅approve/reject；decided_by/reason；created_at/submission_sha256 |

两表均禁止普通UPDATE/DELETE，修订计划需要新request_id；这不抵御数据库管理员或可改代码的本机用户。身份标签并非认证凭据，当前信任边界是OS账户及数据库文件权限，允许个人演示时同一操作员提单和审批，没有多级审批或企业RBAC。

本步未实现撤销接口、执行消费、动作幂等锁或恢复验证。两个不同审批单可能针对同一模拟动作，不能声称它们已经保证副作用只执行一次；执行器接入前必须定义消费/去重及撤销规则，并在执行时重查有效性。当前没有执行入口，所以approved记录不会触发任何动作。

## 本机使用方法

先备份并升级演示数据库，准备提案JSON（格式必须符合RepairProposal）。task_id/review_id/request_id为UUID，expected_attempt为JSON整数；parameters只有service；reason填写人工操作依据。不要把报告整体或模型回答直接作为提案。

```powershell
.\.venv\Scripts\python.exe -X utf8 -B -m app.approvals --database <已升级演示库路径> propose --file <提案JSON路径> --operator <本机操作员标签>
.\.venv\Scripts\python.exe -X utf8 -B -m app.approvals --database <已升级演示库路径> list --task-id <任务UUID>
# 独立查看具体动作/参数/理由/有效期后，另建RepairDecision JSON
# decision_id、request_id、request_sha256、decision和reason；decision为approve或reject
.\.venv\Scripts\python.exe -X utf8 -B -m app.approvals --database <已升级演示库路径> decide --file <决定JSON路径> --operator <本机操作员标签>
```

CLI限制提交文件16KiB，要求数据库已存在，不自动迁移。错误只输出概括原因，不回显文件正文/数据库异常。propose与decide返回的是不可变收据；是否仍有效请另查list，不能拿旧收据绕过到期或上下文校验。API仍是127.0.0.1本机无认证原型，不对外暴露为企业授权服务。

## 升级、失败恢复与代码回退

本轮只在临时库执行新DDL，未升级用户运行库。部署新代码前停止API/Worker写入，用SQLite backup API备份到新文件，并验证可读取：

```python
import sqlite3
with sqlite3.connect('data/aiops.sqlite3') as source, sqlite3.connect('data/aiops.pre-approvals.sqlite3') as backup:
    source.backup(backup)
```

之后执行原initialize_database(Path('明确路径'))，同一BEGIN IMMEDIATE事务新增两表、索引与触发器，不重写旧任务、复核和通知，不补造历史审批。重复初始化安全；测试注入晚期DDL失败，新表整体回滚、旧数据保持。

代码回退f62d001/019快照可忽略新表，停止Worker后切换并明确数据库路径，不需要删表降级。确需还原升级前数据库时，先备份当前库和新增记录、确认会丢失备份后数据、关闭所有连接，再使用SQLite backup API从备份恢复；不能靠Git或直接复制活跃数据库回退。本轮在临时库验证完整备份/恢复流程。

提案/决定插入失败不会留下半条记录；审批失败保持pending。数据库检查期间不调用模型或外部工具，事务内只有读一致性检查与插入。并发同ID只留一条；同单并发批准/拒绝只有一个终态，另一个冲突，不吞掉异常后假装成功。

## 演示、评估边界与学习检查

```powershell
.\.venv\Scripts\python.exe -X utf8 -B -m app.approval_demo --output reports/a8-repair-approvals/demo-next
.\.venv\Scripts\python.exe -B -m pytest -q -p no:cacheprovider
```

输出目录存在即拒绝覆盖。demo/approval-lifecycle.json保存实际Mock请求、原始报告、受控复核、提案和决定输入/收据、只读API及未来测试时钟视图。两张单分别approved/rejected，推进16分钟后为expired/rejected；repair_executions=0，真实模型调用0，事件open，原任务不变。该数据证明状态机与持久化行为，不证明模型诊断正确或有人批准真实操作。

学习时需能解释：诊断复核与修复授权为什么分离；为何批准要绑定精确动作与参数；为什么最新复核更新后旧单失效；为何既检查外层状态又在事务内重查；重复收据为何不代表授权续期；approved记录为何不能直接用作执行许可；本机身份标签、哈希与真正认证的区别。

本步在功能分支供验收，不合并main；没有自动进入执行器或恢复验证开发。

最终真实测试输出：offline-tests.txt，400 passed in 41.35s，退出码0，新增28项。外层命令墙钟见offline-tests.json。首轮25项定向测试通过，详见Codex工具记录。
