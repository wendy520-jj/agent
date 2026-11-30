# A8 小步一：本地通知记录（2026-11-30）

本步完成“报告草稿生成→本地通知记录→独立复核”的记录闭环，不发送邮件、Webhook、Slack或其他真实消息，不调用模型API。没有新增依赖或改动既有实验评分。新增DDL只在测试和演示临时库执行，用户运行数据库未升级。

## 职责与调用链

```mermaid
flowchart LR
    G[Mock LangGraph只读调查] --> D[结构化报告草稿]
    D --> P[事务外构造最小通知payload]
    P --> F[TaskService.finish校验租约与attempt]
    F --> TX[同事务更新Task和steps并插入通知]
    TX --> A[GET任务通知记录]
    TX --> R[后续独立复核另存记录]
```

- `app/notifications.py::draft_notification`：纯函数，生成前核对task/attempt、完成状态、事件、证据目录、严格报告schema及生产者完整性检查。不会重新实现语义评分。没有结构化报告的旧Worker模式返回None。
- `record_notification`：内部事务助手，使用稳定UUID及UNIQUE(task_id,attempt,kind)去重；相同内容幂等返回已有ID，不同内容冲突拒绝。它不是模型工具或公开写入API，调用者须持有完成任务的同一事务。
- `app/tasks/service.py::TaskService.finish`：通知payload在写事务外准备，校验当前status/attempt/token/租约/事件归属后，同一个事务内更新Task、steps并插入通知。错误、过期或取消的claim不创建通知。没有另建Worker或异步消息队列。
- `NotificationService.list`与`app/main.py`：只读GET `/api/v1/tasks/{task_id}/notifications?limit=50`，limit范围1—100；无任务404，POST405。返回最近记录以及是否匹配当前任务快照。
- `app/investigation/review_demo.py`：在实际临时Worker执行结束、复核前读取通知，复核后再次通过API读取，证明通知是生成时快照，后续复核不覆盖它。
- `app/notification_demo.py`：单独离线演示入口，输出原Mock请求、报告、通知及受控复核记录。所有复核判定是测试夹具，不是独立真人评分。
- `tests/test_notifications.py`：事务、并发、幂等、失败、权限边界、schema升级与恢复测试。

## 通知内容及状态语义

通知只包含task_id、incident_id、attempt、service、固定主题、模型草稿summary、结果哈希和报告绑定哈希。summary被明确标为model_draft_untrusted_text，仅作为数据，不作为命令、HTML或评分依据。没有完整prompt、原始模型回复、工具正文、故障标签或API凭据。

channel固定local_record，status固定recorded，表示数据库已记账；没有pending/sent/delivered等暗示真实投递的状态。主题为“调查报告草稿已生成（待复核）”，review_status始终needs_review、approval_granted始终false，不继承模型或handler声称的通过/审批标记。

通知不能用来判断当前复核是否通过。当前复核请查GET任务reviews；通知记录始终保留当时快照。matches_current_task只核对任务status、attempt和完整result规范JSON哈希，不代表诊断或引文语义正确。原始Task.result不增加通知字段，不覆盖历史checks，事件保持open。

## notification_records表

| 字段/约束 | 用途 |
| --- | --- |
| id TEXT PK | task/attempt/kind生成的稳定UUID，非鉴权凭据 |
| task_id TEXT FK、incident_id TEXT FK | 关联任务和事件；完成任务时还核对二者关系 |
| attempt INTEGER CHECK >=1 | 按执行尝试区分记录 |
| kind / channel / status | CHECK分别限定diagnosis_draft、local_record、recorded |
| created_at TEXT | 与任务完成同一服务端UTC ISO8601时间 |
| payload_sha256、payload_json | 规范JSON内容哈希和最小快照 |
| UNIQUE(task_id,attempt,kind) | 防止并发或重放创建重复记录 |
| no_update / no_delete触发器 | 普通业务连接不可覆盖旧通知，不保证抵御数据库管理员 |

旧任务不自动补记。升级后没有通知不代表从前投递失败；只有新代码成功完成带结构化报告的任务才写记录。独立复核记录不是通知的外键依赖，任务完成通知先于复核存在。

## 原子性与失败边界

通知插入失败时，整个finish事务回滚：Task仍保持原running/租约、result与steps不变，不能宣称任务已完成。临时库测试移除故障后用相同claim重新finish，仅产生一条记录。迟到旧claim或重复finish返回false，不重复记录。

本步没有增加自动finalize重试。若CLI Worker遇到终态存储异常，异常按现有路径向上暴露，任务等待原租约规则处理；保存过的调查partial仍在。租约到期后的整任务重试可能重新运行Mock调查，仍受max_attempts约束，不是图节点续跑。当前只有Mock模式，不能将其直接开放到付费模型并宣称重复调用成本已有全局保护。

同事务只保证本地数据库原子记账，不保证未来外部通知exactly-once；真实投递需要单独的投递状态和幂等方案，不在本步实现。也没有新增修复审批、通知收件人、值班日历或升级链。

## 升级、回退与恢复

部署前停止API/Worker等写入者，先通过SQLite backup API备份至一个新文件名，并验证可读。不要直接拷贝活跃数据库文件：

```python
import sqlite3
with sqlite3.connect('data/aiops.sqlite3') as source, sqlite3.connect('data/aiops.pre-notifications.sqlite3') as backup:
    source.backup(backup)
```

之后调用原initialize_database(Path('明确的数据库路径'))，它在原BEGIN IMMEDIATE事务中新增表、索引与触发器，不重写旧任务或复核数据。重复初始化安全；晚期迁移失败时新通知DDL也回滚，原库保留。本轮已用注入错误的临时库验证。

代码回退661e03e或018快照时，旧代码可忽略新增表，无需删表；停止Worker后切换并显式指向原库。若必须恢复升级前数据库，应先另行备份当前库及新增记录、确认丢失备份后数据，再停止所有连接，用SQLite backup API从备份恢复。Git不能恢复数据库。本轮在临时库验证备份/恢复，没有操作用户运行库。

## 演示、测试与学习点

```powershell
.\.venv\Scripts\python.exe -X utf8 -B -m app.notification_demo --output reports/a8-local-notifications/demo-next
.\.venv\Scripts\python.exe -B -m pytest -q -p no:cacheprovider
```

演示拒绝覆盖目录。`demo/notification-lifecycle.json`包含实际临时数据库与API输出：一条recorded通知、外部投递false、复核前后通知不变、原任务结果不变、事件open。虽然后续构造的复核夹具可以显示passed，通知仍needs_review，不能把夹具当真实诊断质量实验。

首轮关联测试1失败、94通过，原因是测试构造冲突payload时共享了预期结果的字典；数据库保留原值符合要求。测试已使用深复制，摘要记录在initial-test-note.json，完整原始终端输出在Codex工具记录中，没有伪造一份完整stdout。

学习时应能解释：为什么“记录成功”不等于“送达”；为什么通知与Task同事务；为什么先准备payload再持写锁；唯一约束与租约各防什么重复；为什么通知快照不随复核改判覆盖；为什么本地事务不能承诺外部exactly-once。当前仍是本机无认证原型API，不宣称企业消息系统。

本步在独立功能分支供验收，不合并main，不推进下一项审批/修复功能。

最终全量回归：372 passed in 35.88s，退出码0；新增26项，完整stdout/stderr见offline-tests.txt，外层命令耗时见offline-tests.json。
