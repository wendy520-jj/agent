# A8 审批知识库发布版本修复（基线903a99b）

本轮止于审批校验，不接执行器。仅使用临时SQLite和离线测试，无模型API调用、依赖安装或运行数据库升级；原始实验请求/响应/评分/费用账本不覆盖。

## 缺陷与修复

旧版只保存语料哈希，且当前文件哈希在事务外检查：校验后发生发布可在检查与INSERT之间穿过；A→B→A又会恢复原哈希，使旧单重新显示有效。

现在SQLite新增knowledge_releases追加账本，version为INTEGER PRIMARY KEY AUTOINCREMENT。每次显式发布，包括同内容重发或回滚到A，都插入新行，不按哈希去重。当前发布取最高已提交version；事务回滚的尝试不是已发布版本。正文快照、语料哈希、发布者标签及UTC时间一并保存，UPDATE/DELETE被触发器拒绝。

repair_requests新增可空knowledge_version外键。新单必须绑定已发布版本，版本号进入request_sha256和上下文哈希。校验从SQLite捕获发布版本后才验证报告；新提单及批准写入前在BEGIN IMMEDIATE内再次核对。批准使用与发布相同数据库的写锁，版本检查与repair_decisions INSERT之间不能提交另一笔发布。

旧单不回填：knowledge_version=NULL始终不能新增approve；查询为stale且knowledge_version_valid=false。旧approve决定保留，只作为历史记录。同幂等ID重放仍返回原收据，不产生新决定或重新授权，当前有效性须查列表。

## 修改文件与调用顺序

- `app/persistence/database.py`：新增发布账本/不可改写触发器，增量添加旧repair_requests版本列。沿用单事务初始化，不重写旧行。
- `app/rag/publications.py`：publish_knowledge、current_publication及本机发布CLI。快照解析和哈希验证在写锁外，入账使用BEGIN IMMEDIATE；发布者标签依然只受本机OS权限保护。
- `app/approvals.py`：将当前发布加入snapshot；提单绑定版本；approve在同一写事务内显式复查当前版本及哈希，随后INSERT决定；查询检查版本，A回滚也不复活旧单。
- `app/approval_demo.py`：临时演示先显式发布，再提单，适配新规则；没有自动给实际数据库发布。
- `tests/test_approvals.py`：保留原28项，新增7个回归实例，涵盖两项指定回归、已批准旧单保留、提单竞态、并发发布、旧表升级和失败回滚。

## 两项指定回归的证据

1. `test_knowledge_publication_after_validation_before_insert_rejects_approval`：_context完成校验后，用独立连接提交新B版本，再让原批准继续。精确断言在事务内版本复查处抛ApprovalConflict，并查询repair_decisions数量为0，新发布已提交。
2. `test_publication_a_b_a_keeps_old_request_stale_and_new_request_approvable`：分别测试旧单待批与旧单已批准。显式发布A、B、A，断言版本严格增大且首尾内容哈希相同，旧单stale，新单绑定最后版本并可批准，旧决定原样保留。B是临时构造的有效RunbookRetriever快照，不修改项目手册文件。

所有判定是受控夹具，不是真人审批或模型效果实验。未执行任何模拟修复。

## 发布与复跑

先停止审批写入、备份并升级数据库，再显式发布当前已验证手册。首次未发布时审批提单/批准拒绝，不在读请求、启动或校验过程中隐式发布。

```powershell
.\.venv\Scripts\python.exe -X utf8 -B -m app.rag.publications --database <已升级演示库路径> --operator <本机发布者标签>
.\.venv\Scripts\python.exe -B -m pytest -q -p no:cacheprovider tests/test_approvals.py
.\.venv\Scripts\python.exe -B -m pytest -q -p no:cacheprovider
```

每次发布命令均生成新版本，命令重跑不是幂等操作。发布的含义是“该快照成为审批所依据的最新发布”，不是把SQL版本号当作文件mtime或内容哈希。当前RAG仍读取本地文件；提单/批准要求文件哈希与已发布快照一致。编辑文件不等于发布，所有正式发布/回滚都必须走发布入口，不声称可检测未登记的文件编辑历史。

## 升级与失败恢复

部署前停止API/Worker/发布与审批进程，用SQLite backup API备份原数据库到新文件并确认可读取，再执行原initialize_database(Path('明确路径'))。升级创建knowledge_releases并为旧单ADD COLUMN knowledge_version，默认NULL，不猜测或补造历史发布。重复初始化安全，任何后续DDL失败整事务回滚；回归真实验证新表和新列同时消失，旧记录保持。

```python
import sqlite3
with sqlite3.connect('data/aiops.sqlite3') as source, sqlite3.connect('data/aiops.pre-release-fence.sqlite3') as backup:
    source.backup(backup)
```

失败时保持审批停写，保留故障库及错误，修复后重试初始化。不应将回退903a99b并继续批准作为安全恢复，它会恢复漏洞。若必须恢复升级前备份，先保留当前发布账本和审计数据并关闭所有连接，再用backup API恢复；随后仍须部署修复版、升级，旧未绑定单保持失效。对任意旧备份恢复不承诺跨恢复的版本单调性；已有发布历史时不得重置账本/序列后直接开放审批，需先恢复完整发布历史并确保新版本高于故障前最高已发布版本。Git不能恢复或撤销数据库。

同数据库中所有正常发布由SQLite写事务序列化，单调性针对此数据库的已提交发布历史；OS管理员篡改数据库或任意恢复旧快照不在这条保证内。无自动数据库恢复或执行动作。

专项真实输出见targeted-tests.txt（35项通过），全量输出见offline-tests.txt；外层命令记录分别保存在对应JSON。本轮完整版本快照021，保留020和全部历史记录。
