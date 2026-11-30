# 下一步：发布版本校验的端到端离线重放

本步基于修复提交9bb9a43继续可复跑演示，不修改审批生产逻辑，不接执行器。完整版本快照022与修复快照021分开，修复版所有报告保留原字节。无模型API调用、真实授权、模拟修复、运行数据库升级或新增费用。

## 运行方法

```powershell
.\.venv\Scripts\python.exe -X utf8 -B -m app.knowledge_release_demo --output reports/a8-knowledge-release-replay/demo-next
.\.venv\Scripts\python.exe -B -m pytest -q -p no:cacheprovider tests/test_approvals.py
.\.venv\Scripts\python.exe -B -m pytest -q -p no:cacheprovider
```

入口拒绝覆盖已有输出目录。全部数据库自动创建在临时目录并清理，项目运维手册不改动。run_demo使用真实SQLite、单机Worker、LangGraph和工具执行框架，模型响应及后续复核/审批判定都是明确标注的受控夹具，不构成模型诊断准确率或真人审批证据。

## 实际重放步骤

1. Worker生成并保存结构化Mock报告，保留完整原请求/响应及原检查结果。
2. 构造完整的受控复核输入，记录入库；这只是满足流程前置条件的测试夹具。
3. 显式发布A，SQLite版本1。提出旧单，绑定version=1。
4. 在真实_context校验完成后、原批准事务开始前，通过独立连接发布有效B快照，版本2。此故障注入仅存在于演示子类ControlledPublicationRace，不添加生产后门或模型工具。
5. 原批准进入BEGIN IMMEDIATE，版本复查拒绝；立即查询repair_decisions，真实数量0。
6. 发布相同A快照，版本3。A首尾哈希相同，版本仍严格增加；旧单继续stale。
7. 新建单绑定版本3，提交受控批准，状态approved；唯一一条决定关联新单，不关联被拒绝的旧单。
8. 比较原任务结果不变，事件仍open，execution_available=false，repair_executions=0。

## 审查文件

`demo/publication-approval-replay.json`保存原Mock请求/报告、复核输入，以及extension中的：

- original_request/rejected_decision_input：旧单和遭拒绝的精确批准输入。
- rejection/decision_count_after_race：事务内拒绝原因和竞态发生后真实数据库计数。
- after_b/after_aba：B发布后、A回滚后的查询视图，不将旧单改判为有效。
- publication_history：版本1/2/3的完整不可变快照、哈希、发布者与时间；可从chunks重建RunbookRetriever复核语料哈希。
- new_request/new_decision_input/new_decision_receipt/decisions/final：新单、决定原文及最终数据库记录。

新增端到端回归`test_full_publication_replay_with_actual_mock_worker_and_saved_ledger`独立断言：版本序列1/2/3、首尾哈希一致、中间哈希不同、每个保存快照的哈希可重建、拒批后决定数0、最终旧stale/新approved、唯一决定只指向新单、原任务未改且执行数0。

demo.txt/demo.json、targeted-tests.txt/.json、offline-tests.txt/.json分别保存实际运行输出、退出码和墙钟时间，不覆盖第一轮35项/407项结果。

## 边界与恢复

本步只有离线演示及测试，没有新DDL，升级/失败恢复沿用修复报告`reports/a8-knowledge-release-fence/review.md`。不能回退903a99b继续批准。演示代码可回退9bb9a43，保留发布版本校验修复与全部审计记录；不回退数据库发布账本，不删旧审批。

最终审批写入仍只接受可信本机CLI，读API保持既有边界；执行器、撤销、动作消费幂等及恢复验证继续暂缓。

真实结果：演示退出码0，专项36 passed in 9.20s，全量408 passed in 45.11s，均退出码0。
