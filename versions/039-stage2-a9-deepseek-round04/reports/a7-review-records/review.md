# A7 本机诊断复核记录（2026-11-30）

本步将上一轮ReportReview纯函数接入本机操作员CLI和SQLite追加记录。模型不能提交复核，没有新增写入复核的HTTP接口或工具；只新增GET任务复核历史。全部模型为HTTP Mock，示范中的复核判定也明确标记为受控夹具，未开展独立人工诊断评分。无真实模型调用、额外费用或依赖安装。

## 本步流程

```mermaid
flowchart LR
    D[已完成的报告草稿] --> P[本机CLI prepare导出待填表]
    P --> H[操作员逐项填写判定与理由]
    H --> V[核对身份标签 attempt 报告与证据绑定]
    V --> R[重新计算完整性与评分]
    R --> C[短事务复查任务未改变]
    C --> S[追加diagnosis_reviews记录]
    S --> A[GET任务复核历史]
```

prepare不默认填true，而是supported=null、rationale为空，直接提交将被严格schema拒绝。提交同时检查摘要、每条结论和每次引文的复核覆盖；数字、出处正确仍不能替代语义判断。身份标签必须匹配CLI显式指定的reviewer；这不是身份认证，本机OS账户和数据库文件权限是当前信任边界。任何可修改程序或数据库的同机用户仍可伪造数据，不宣称生产级审计防篡改。

## 修改模块及数据契约

- `app/investigation/reviews.py`：ReviewSubmission、ReviewService.prepare/submit/list及CLI。review_id作为幂等键；expected_attempt拒绝旧任务尝试；ReportReview绑定完整草稿与证据目录。提交前重新根据graph_state构建目录，验证任务/事件归属、原文、当前捕获的手册快照，不相信保存的checks通过标记。
- `app/persistence/database.py`：增加diagnosis_reviews表、任务索引和禁止UPDATE/DELETE的触发器，复用现有显式事务初始化机制。
- `app/main.py`：仅增加GET `/api/v1/tasks/{task_id}/reviews`；无任务404，POST为405。原GET任务结果不改变。
- `app/investigation/review_demo.py`：临时SQLite、真实Worker和进程内任务API演示，模型及复核结果均是夹具。
- `tests/test_review_records.py`：提交、竞态、幂等、历史保存、只读API、CLI、升级及恢复测试。
- README和本目录：调用说明、真实测试输出与审查材料；018完整快照保留旧版本。

### diagnosis_reviews表

| 字段 | 用途 |
| --- | --- |
| id TEXT PK | 客户端生成UUID，同一ID同一提交重试返回同一收据；不同内容冲突 |
| task_id TEXT FK | 绑定tasks，不能插入不存在任务的孤立记录 |
| attempt INTEGER CHECK >=1 | 绑定具体执行尝试 |
| report_binding_sha256 | 报告与证据目录的评分绑定哈希 |
| task_result_sha256 | 完整任务结果的规范JSON哈希，用于提交竞态与当前性检查 |
| submission_sha256 | task_id、操作员及提交内容的规范JSON哈希，防止复用幂等键改判 |
| reviewer TEXT | 本机操作员提供的标签，不等于已认证身份 |
| created_at TEXT | 服务端UTC ISO8601提交时间 |
| review_json TEXT | 原始逐项判定及理由的结构化保存 |
| assessment_json TEXT | 服务端重新计算的分层检查结果 |

新增判定不覆盖tasks.result_json，不改Task状态，不关闭Incident，不改变approval_granted=false。纠正复核必须生成新review_id追加；最新匹配当前任务快照的记录用于当前复核视图，旧记录始终可查。SQL按插入顺序取最新，不依赖UUID排序或墙钟严格递增。

### 提交与历史的语义

同一幂等ID的重放返回已保存收据，不重新评分，即使后来任务或手册改变；不能把这次重放称为新复核。新ID提交必须重新核对当前任务及当前手册；版本变化时拒绝，不能强行替换引文。历史GET的scope为saved_report_and_evidence_snapshot，只表示当时保存的报告/证据，不承诺引用适用于后来修改的知识库。matches_current_task只核对任务状态、attempt、完整result哈希；不是当前手册兼容性指标。

## 使用顺序（未来对演示数据库操作）

先停止数据库写入并备份、升级，之后操作已完成报告的任务。本轮未升级或修改用户运行数据库。

```powershell
# prepare不写数据库；JSON包含原文/证据和submission_template
.\.venv\Scripts\python.exe -X utf8 -B -m app.investigation.reviews --database <演示库路径> --task-id <任务UUID> prepare
# 仅将submission_template对象保存到本机UTF-8 JSON，独立填写每项判定与理由
# reviewer须与JSON中的review.reviewer完全一致，记录ID更改意味着新记录
.\.venv\Scripts\python.exe -X utf8 -B -m app.investigation.reviews --database <演示库路径> --task-id <任务UUID> submit --file <填好的JSON路径> --reviewer <本机操作员标签>
.\.venv\Scripts\python.exe -X utf8 -B -m app.investigation.reviews --database <演示库路径> --task-id <任务UUID> list
```

CLI要求数据库已存在，不主动初始化或迁移，不加载Provider、密钥或调用模型，提交文件限制64KiB。错误只给概括原因，不回显输入或数据库异常正文。API延续本机原型的无认证边界，使用127.0.0.1，不将此接口描述为多租户权限系统。

## 事务、升级与失败恢复

1. **先备份**：停止API/Worker等写入者，使用SQLite backup API复制数据库至新备份文件，确认备份可读取。示例（替换路径，目标使用新文件名）：

   ```python
   import sqlite3
   with sqlite3.connect('data/aiops.sqlite3') as source, sqlite3.connect('data/aiops.pre-reviews.sqlite3') as backup:
       source.backup(backup)
   ```

2. **升级**：使用原有initialize_database(Path('明确的数据库路径'))。仅增加表/索引/触发器，不复制、重写或删除旧业务记录；旧任务没有复核记录是正常状态。重复初始化安全。正常API启动仍会运行既有初始化流程，因此部署新代码前先完成备份。
3. **初始化失败**：同一BEGIN IMMEDIATE事务回滚新DDL及后续ALTER操作，保留旧数据；不要手工删除旧表。测试注入晚期DDL错误，证明新增表和前面的ALTER一起回滚。
4. **代码回退**：停止写入后恢复63f5b81或017快照。旧代码忽略新增表，不需要删表或降级数据；保留已写复核记录。
5. **确需恢复升级前数据库**：先另行备份当前数据库及新增复核记录，确认会丢失备份后数据，再停止所有连接，以SQLite backup API将升级前备份恢复到运行库。不要直接拷贝活跃SQLite文件；此操作仅在用户确认后进行。本轮仅在临时库测试该恢复过程，没有对用户数据库执行恢复。

复核的完整性与语义检查在写事务外完成；提交时BEGIN IMMEDIATE重新比较任务status、attempt和result哈希，再插入一条记录。并发同ID只写一条，冲突内容拒绝，失败回滚；评估期间独立连接可写入，证明没有跨检查过程占用SQLite写锁。长时人工阅读也不持有事务。

## 演示及证据

`demo-final/review-lifecycle.json`是最终演示：真实临时Worker生成Mock报告，构造一次“不支持”复核、同ID重复提交和一条新ID“支持”复核，API返回两条记录。任务原文和原checks不变，Incident仍open，repair approval仍false。受控支持判定不是独立人工认可，不计入诊断准确率。

首轮演示`demo/review-lifecycle.json`保留不覆盖：其prepare对象曾与填写中的模板共享引用，保存时已经被填入判定，因此不能作为“初次prepare原始空表”的证据。本轮修复为深复制，增加回归断言，最终目录保留未填写模板与后续独立收据。首轮和最终测试输出分别保存，不删除不利记录。

复跑必须选择新目录：

```powershell
.\.venv\Scripts\python.exe -X utf8 -B -m app.investigation.review_demo --output reports/a7-review-records/demo-next
.\.venv\Scripts\python.exe -B -m pytest -q -p no:cacheprovider
```

## 学习检查与验收边界

- 幂等键为什么不能只用task_id？同一ID换内容时为何必须拒绝？
- 为什么检查先放事务外，而提交还要重新比较完整任务快照？
- 复核更正为什么追加记录，而不是覆盖？task成功、诊断复核通过和修复审批有何区别？
- 哈希绑定为什么不能替代身份认证？SQLite触发器为什么不能抵御数据库管理员篡改？
- 旧知识库版本变化时，如何区分保存的历史判定与新提交资格？

本步没有审批、通知、修复工具、真实模型诊断实验或新的AI平台组件。下一步仍需用户验收后再推进，当前功能分支不擅自合并main。

最终回归输出：offline-tests-final.txt，346 passed in 32.68s，退出码0；新增32项。首轮345项输出在offline-tests.txt，保留不覆盖。
