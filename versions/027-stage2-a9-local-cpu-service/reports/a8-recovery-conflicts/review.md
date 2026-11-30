# A8 验收补强：同时间戳的矛盾恢复证据

基线567c578，工作区干净后在独立功能分支修复。本轮仍止于A8，A9未启动；无模型API调用、费用、依赖安装或运行数据库操作，无新DDL。

## 实际复现的问题

原检测器按观测时间忽略重复样本。独立恢复验证复用这个逻辑时，如果先插入健康值0.01@T1，再插入异常值0.18@T1，第二个值会被当重复忽略；再有0.02@T2，就可能错误写入恢复记录。中间值0.04也可出现类似问题；两个不同时区表示同一UTC时间时同样存在。

先增加反例、对未修改的恢复代码运行，真实结果为5 failed、25 deselected，原始输出完整保存在before-fix-tests.txt/.json。失败直接显示预期pending、实际verified，不修改阈值或测试来通过。

## 修正的契约

- 恢复窗口仍是同服务/原指标、首次效果时间和采集水位之后，原阈值/连续次数/max_gap不变。
- 先按规范UTC时间聚合实际数值。如果同一时间有不同数值，该时间点不可作为可信恢复点；清空连续恢复计数和样本依据，不从中挑选健康值，也不制造替代测量值。
- 冲突不是永久封锁。之后有足够的、新的连续一致观测时仍可恢复；最终记录只引用冲突之后的有效样本。
- 相同时间、相同数值的普通重复仍只算一次，继续由原evaluate_sample处理。
- 回复的conflicts列出原时间、样本ID和值，ignored.conflicting_timestamp_rows记录冲突行数；不隐藏被排除证据。
- 自然恢复process_sample和原检测器完全未改。自然路径仍可沿原重复策略关闭，而独立的效果后验证若发现矛盾则不给恢复记录；不会为了统一分数改写自然resolved_at。

这是独立验证的数据质量检查，不是模型根因判断或新检测阈值。非有限/负数仍拒绝，不设置数值容差来掩盖冲突；即使数值都较低，不同值也按严格冲突处理，后续重新采集可形成新证据。

## 修改模块

- `app/recovery.py`：在原窗口筛选后建立UTC时间分组；冲突时间中断证据连续性，pending/verified回复均保留冲突详情。原关闭事务、唯一恢复记录、采集边界和自然服务逻辑未放宽。
- `app/recovery_demo.py`：只增加--conflicting-duplicate离线夹具，默认演示流程不变；不是业务CLI的绕过参数。
- `tests/test_recovery.py`：健康先/异常先、中间值冲突、UTC等价时区、冲突后重新积累、同值重复兼容、自然恢复保留和实际CLI演示。
- README、本报告目录及026快照：完整复现和审查材料。

## 可复跑的实际CLI演示

```powershell
.\.venv\Scripts\python.exe -X utf8 -B -m app.recovery_demo --conflicting-duplicate --output reports/a8-recovery-conflicts/demo-next
.\.venv\Scripts\python.exe -B -m pytest -q -p no:cacheprovider tests/test_recovery.py tests/test_simulation.py tests/test_incidents.py tests/test_detector.py
.\.venv\Scripts\python.exe -B -m pytest -q -p no:cacheprovider
```

演示使用临时SQLite、实际Worker和真实本机CLI子进程，所有模型/审批及监控值均明确为受控合成夹具。顺序为：旧样本pending；一次健康pending；同时间异常冲突pending且计数归零；一次新健康pending；第二次新健康verified；重放verified。恢复记录1条，最终resolved，但不宣称真实服务或修复因果成功。

demo/recovery-lifecycle.json包含实际命令输出、冲突样本ID和值、最终两条清洁样本依据及调查/最终状态。输出目录存在即拒绝覆盖。before-fix-tests保留旧代码的失败证据；历史A7/A8报告、原始请求/回答和评分不重新计算或覆盖。

## 数据与恢复边界

本轮无数据库结构变更，不需迁移。原关闭/检测状态/恢复记录仍是同一SQLite写事务，已有唯一约束不变。修复前已写入的恢复记录不会自动删除、重评或重开事件；同effect的重放依旧是历史结果，current_health_claimed=false。若实际旧库曾出现这种矛盾，需单独审计，不能把历史重放当作已按新规则复核。

代码回退567c578会恢复该误判，故不建议退回旧校验继续新验证；故障时停用恢复验证、保留样本及审计，修正后再运行。没有自动数据库恢复、删除样本或改写历史的操作。

本轮只做A8收尾检查，A9部署/性能/真实模型验证继续暂缓。

最终真实结果：联合专项104 passed in 28.88s，全量485 passed in 76.44s，退出码均0、无警告；新增9项。CLI演示退出码0。
