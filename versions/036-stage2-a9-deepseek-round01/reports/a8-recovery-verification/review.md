# A8 恢复验证（基线a4333ab）

本步完成模拟效果后的持久化观测验证与事件关闭，止于A8，A9未开始。无真实模型调用、费用、依赖安装、真实基础设施操作或运行数据库升级。演示样本明确为人工构造的模拟监控数据，不声称模拟重启导致了真实服务恢复。

## 边界与检测规则

首次模拟效果创建时，在同一执行事务内保存metric_samples当前最大ID作为sample_id_watermark；后续审批单或执行收据复用效果，不重置时间或水位。恢复验证同时要求样本ID大于该水位、observed_at严格晚于首次effect.created_at，服务/指标与事件原检测分组一致。这样即使预先插入一条“未来时间”的健康数据，也不能在执行后被当新采集证据。

从detector_states读取原metric、rule_id和rule_json，重建DetectionRule，使用现有evaluate_sample，不另外写一套阈值逻辑。当前默认规则为error_rate严格小于0.03连续两次；0.03及中间区间会中断恢复计数。若原规则配置max_gap或不同连续次数，验证沿用该规则。初始验证状态异常且计数0，不继承修复前已有的恢复计数。

样本按UTC观测时间、ID排序，重复时间由原检测器忽略，不算第二个恢复点。会检查窗口中所有已知样本，不能用健康前缀忽略后续异常/中间值；未来观测阻止当前通过。每次从持久化样本重算，没有把调用次数当采样次数。当前最多读取同分组水位后500个样本，超过时window_limit_exceeded、零关闭/零记录，不跳采或截掉异常凑达标。

## 模块与事务

```mermaid
flowchart LR
    E[首次模拟效果 时间和采集水位] --> R[读取同服务原指标的持久化样本]
    R --> D[原evaluate_sample 从0累计恢复]
    D -->|未达标或重复旧样本| P[pending 不修改事件]
    D -->|完整有效新样本| I[IncidentService.resolve_verified_recovery]
    I --> C[关闭原事件并同步检测状态/证据]
    C --> L[写唯一恢复记录及样本ID依据]
```

读取、判定、关闭和记录在同一个BEGIN IMMEDIATE事务内，无模型/网络请求或事务内文件读取。关闭后恢复记录INSERT失败时，事件、检测状态和incident_evidence全部回滚；健康样本仍在，下次可重新验证，不消耗样本或重跑模拟效果。

- `app/simulation.py`：首次效果插入时捕获水位，不改变效果去重或模拟动作。
- `app/recovery.py::RecoveryService.verify`：严格筛选、重放原检测器、调用事件服务、幂等记录；提供本机CLI入口。
- `app/monitor/incidents.py::IncidentService.resolve_verified_recovery`：再次用原检测器复查完整证据序列，核对组/规则/事件生命周期及最新检测时间，然后关闭目标事件、同步detector_states和incident_evidence。不会回退更新检测时间，也不会关闭同fingerprint的新事件。
- `IncidentService.process_sample`自然恢复路径代码完全未改：与a4333ab的AST一致，证据在natural-recovery-compatibility.json；原事件/检测测试也回归通过。
- `app/persistence/database.py`：新水位列、recovery_records及不可改写触发器，沿用原事务初始化。
- `app/recovery_demo.py`与`tests/test_recovery.py`：实际本机CLI演示、独立样本证据和自然恢复兼容/并发/失败测试。

## 自然恢复与生命周期

没有模拟效果时，现有process_sample仍可按原规则自然关闭，不创建模拟恢复记录。自然恢复可以沿用其原计数；这不意味着效果后的独立验证达标。

例如修复前一次健康、修复后一次健康，自然路径仍可关闭，但独立验证只有一次新样本，必须pending且无恢复记录。再采集第二次新健康样本才可形成恢复验证证据；若事件已自然关闭，resolution_mode=already_resolved，不重写自然resolved_at或检测状态。若由验证器关闭，mode=closed_by_verifier。

若同fingerprint已经出现另一个活动事件，旧效果不能关闭新事件；若已有更晚检测，不能用旧证据倒退覆盖。完成后的同effect重复验证返回不可变历史记录，replayed=true、current_health_claimed=false，不再次关闭，也不宣称后来仍然健康。

原模拟效果result_json中的not_verified保留为执行当时快照，新recovery_records才是后续验证依据；原诊断/审批/Task结果和历史评分不修改。观测证实恢复并不证明模拟动作的因果有效性。

## 数据表与接口

recovery_records：id PK；effect_id UNIQUE FK；incident_id UNIQUE FK；service/metric/rule_id/rule_json；effect_created_at；sample_id_watermark；last_observed_at；verified_at（服务端UTC）；verified_by；resolution_mode；evidence_json。证据保存实际sample_id、服务、指标、值与UTC时间；主键/唯一约束加写事务使并发或重复验证只产生一条记录。普通UPDATE/DELETE禁止。

```powershell
.\.venv\Scripts\python.exe -X utf8 -B -m app.recovery --database <已升级演示库> verify --effect-id <首次模拟效果UUID> --operator <本机标签>
.\.venv\Scripts\python.exe -X utf8 -B -m app.recovery_demo --output reports/a8-recovery-verification/demo-next
.\.venv\Scripts\python.exe -B -m pytest -q -p no:cacheprovider tests/test_recovery.py tests/test_simulation.py tests/test_incidents.py tests/test_detector.py
.\.venv\Scripts\python.exe -B -m pytest -q -p no:cacheprovider
```

没有后台定时采样器，需先通过实际采样请求写入监控数据；verify不生成健康样本，也不因为模型回答或效果执行成功就通过。CLI退出码0仅表示检查完成，必须查看status=pending或verified。当前无新增HTTP写入接口/模型工具，不扩展通知渠道或部署。

## 真实测试与演示

首轮恢复专项20项通过，保留1条测试UUID变体构造的序列化警告，原输出在targeted-tests.txt；已改为实际UUID类型。最终恢复/模拟/事件/检测联合95项通过，全量476项通过，退出码均0，无警告；真实输出在targeted-tests-final.txt和offline-tests.txt。

新增24个回归实例：旧/相等时间、提前插入的未来样本、重复样本/重复调用、原阈值严格边界、连续次数不足或被中断、错误服务/指标、后续异常使前缀无效、未来观测、有效关闭及精确证据、并发唯一、记录失败回滚、自然恢复无效果、旧恢复计数不带入、自然先关闭的后验验证、更新检测防回退、新事件防串用、首次效果而非后续收据、旧表升级/晚期失败回滚、不可改写及CLI重放。

最终实际CLI材料见demo-final/recovery-lifecycle.json。状态依次pending/pending/pending/verified/verified，记录始终1条，证明样本ID明确排除旧样本与重复行，终态resolved。调查原快照保留为incident_status_before_recovery=open，最终incident_status=resolved；首版demo根字段仍是调查阶段快照，保留不覆盖，正确终态以最终目录明确字段为准。模型/复核/审批均是受控夹具，监控值明确为合成值，不是假装真实测量或真人授权。

## 升级、失败恢复与限制

运行库本轮未升级。部署前停止API/Worker/执行/采样/验证进程，用SQLite backup API备份到新文件并确认可读，再运行原initialize_database(Path('明确路径'))。新增recovery_records以及效果表可空水位列，不回填历史证据或关闭旧事件；重复初始化安全。晚期DDL失败时新表和新列一起回滚，原效果行字节字段保持。

```python
import sqlite3
with sqlite3.connect('data/aiops.sqlite3') as source, sqlite3.connect('data/aiops.pre-recovery.sqlite3') as backup:
    source.backup(backup)
```

旧效果缺少采集水位，不能推断哪些样本是在执行后采集，升级后仍NULL，verify返回unverifiable_legacy_effect。不能删效果重跑、补造样本或猜水位来通过；若有真实旧数据需要另行审计补救，本轮不擅自实施。

事务写入失败时保留库和错误，事件/状态/证据与恢复记录一起回滚，修复后可重试。代码回退a4333ab时停用验证入口，保留新表、证据及发布/撤销/效果账本；旧process_sample可读取已正常resolved的检测状态。若必须恢复备份，先保留当前完整数据库和新增审计，关闭全部连接后使用backup API恢复，不能靠Git回退数据。恢复旧备份可能丢失效果/撤销/发布/关闭记录，因此重新开放执行或授权前必须恢复并核实完整审计，不自动恢复运行库。

本步快照025，旧版本及所有历史报告保留。止于A8恢复验证，A9部署、真实模型与性能实验均未开始。

最终真实结果：联合专项95 passed in 21.13s，全量476 passed in 72.64s，退出码均0，无警告。最终CLI演示退出码0，恢复记录1条，初始open/终态resolved明确分开。
