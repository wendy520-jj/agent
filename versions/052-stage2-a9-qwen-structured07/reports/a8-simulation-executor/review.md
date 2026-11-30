# A8 最小模拟执行器（基线d38562e）

本步仅实现本机CLI的SQLite模拟执行。不会重启进程、主机、容器或真实服务，不发网络请求、不调用模型、不生成恢复指标。事件保持open，恢复验证明确留到下一步。演示的诊断复核与审批仍是受控夹具，不是真人授权或模型质量实验。

## 什么是本步的“效果”

simulated_repair_effects中的一行是模拟状态本身：指定事件/动作的simulated_restart_generation=1，external_restart_performed=false，recovery_status=not_verified。没有把日志“成功”当真实服务重启，也没有伪造错误率恢复。唯一约束是(incident_id, action)，不含审批单ID、执行ID或参数哈希，不能靠换一张审批单绕过。

simulation_executions单独记录每次成功授权的执行ID、批准ID、操作者、时间、效果ID及effect_created。后者表示“这条执行收据最初是否创建效果”，不是重试这一次又创建了效果。同一execution_id同内容/操作者重试复用原收据；新的执行ID或审批单可留下新收据，但只关联同一份效果。

## 调用与事务边界

```mermaid
flowchart TD
    CLI[本机CLI与严格JSON Schema] --> FILE[事务外只读手册预检 仅可否决]
    FILE --> TX[BEGIN IMMEDIATE]
    TX --> A[核对精确请求及approve决定]
    A --> R[核对未撤销]
    R --> K[核对当前SQLite发布版本及哈希]
    K --> C[核对任务 attempt 最新复核 事件与检测上下文]
    C --> V[用同事务读取的已发布快照校验事实与复核]
    V --> T[服务端UTC检查到期]
    T --> D[校验执行ID幂等键]
    D --> E[按事件和动作查重或插入模拟效果]
    E --> RECEIPT[插入执行收据]
    RECEIPT --> COMMIT[同事务提交]
```

事务内所有授权读取、效果查重、效果写入和收据写入复用同一SQLite连接，无模型/网络/文件读取，无嵌套数据库连接。发布、撤销及其他正常写入者共用同一数据库写锁：先提交的撤销/发布/上下文变化会被执行检查看到；执行先提交时，后续撤销不撤回已发生的模拟效果。短事务的线性化边界是本地数据库，不宣称外部系统exactly-once。

为与现有审批视图一致，事务外只读检查当前手册是否可解析并捕获文件语料哈希，损坏或未发布变动均拒绝。这只是保守否决条件，不在外面授予执行许可；真正的发布版本/哈希及全部数据库授权均在写事务内复查。实际证据校验从knowledge_releases.chunks_json读取不可变已发布快照，不依赖文件二次读取。所有正式发布/回滚必须走递增SQLite发布入口。

## 模块与接口

- `app/simulation.py::SimulationCommand`：execution_id、request_id、approval_decision_id与精确request_sha256；UUID和哈希格式校验，拒绝额外action/shell/host/参数覆盖。动作和service只从已批准请求读取，并再次严格校验。
- `SimulationExecutor.execute`：在同一BEGIN IMMEDIATE内核对实际approve、未撤销、未到期、已绑定且仍为最新的发布版本、任务成功/attempt、事件open、最新复核/证据/检测上下文一致；重新校验已发布快照哈希和逐条事实/引用/复核结果。
- 幂等命中也不能跳过授权。执行后若原单被撤销、过期或失效，重复命令被拒绝，旧效果/收据仍保存；无效的另一张单也不能利用已有效果获得成功返回。
- `app/persistence/database.py`：增加两张表及外键、事件/动作唯一约束、禁止UPDATE/DELETE触发器；不重写旧表或审批数据。
- `app/approvals.py`：只读视图保留execution_available=false并明确execution_availability_scope=http_endpoint，表示无HTTP执行路由，不是CLI授权结论。CLI必须自行事务内复查，不能依据这个视图放行。
- `app/simulation_demo.py`：真实临时Worker与实际CLI子进程的闭环，保存每次命令输入、stdout、stderr和退出码。
- `tests/test_simulation.py`：独立临时库夹具，仅将保存的Mock报告作为受控测试数据，测试本步授权/事务与去重，不把它当真实诊断结果。

只允许simulate_restart_service，service必须与事件一致；没有注册模型修复工具、HTTP执行接口、自动Worker修复或真实系统适配器。身份延续本机OS账户和数据库文件权限，operator只是审计标签，没有新增企业认证系统。

## 数据表

| 表 | 字段和约束 |
| --- | --- |
| simulated_repair_effects | id PK；incident_id FK；action CHECK仅simulate_restart_service；service；first_request_id/first_approval_id FK；knowledge_version FK；context_sha256；created_at；result_json；UNIQUE(incident_id,action) |
| simulation_executions | id PK即execution_id；request_id/approval_decision_id/effect_id外键；effect_created CHECK 0/1；executed_by；created_at；submission_sha256 |

两表均不可普通更新/删除。效果是跨审批单去重的规范状态，收据是操作审计；不能用收据数量统计模拟重启次数。去重范围是同一事件生命周期、同一动作；同一事件重新审批不会重置。新事件UUID是另一生命周期。当前唯一动作没有可变执行参数，不能绕过审批注入新目标。

## 运行命令

先升级明确选择的演示库，并确认存在完整、当前有效的审批。命令JSON不包含客户端时间或自报approved字段：

```powershell
.\.venv\Scripts\python.exe -X utf8 -B -m app.simulation --database <已升级演示库> execute --file <SimulationCommand JSON路径> --operator <本机标签>
.\.venv\Scripts\python.exe -X utf8 -B -m app.simulation_demo --output reports/a8-simulation-executor/demo-next
.\.venv\Scripts\python.exe -B -m pytest -q -p no:cacheprovider tests/test_simulation.py tests/test_approvals.py
.\.venv\Scripts\python.exe -B -m pytest -q -p no:cacheprovider
```

CLI只操作已存在的数据库，提交文件16KiB上限，不自动迁移。返回simulation_only=true、recovery_verified=false和持久化后的效果/收据；只有事务提交成功才返回成功。输入或存储失败返回退出码2，不回显敏感正文；存储错误后应核实持久化收据再重试，不把通信/存储异常泛化为绝对未执行。

## 真实验证与审查材料

专项覆盖：有效审批、撤销、精确到期、任务/检测/事件/最新复核失配、发布A→B→A、未绑定旧单、未发布/不可读手册、待批/拒绝/错误哈希/错用其他批准、同执行ID幂等、跨审批并发唯一效果、已有效果不能绕过无效新单、同一执行ID不同内容/操作者冲突、效果或收据写入失败原子回滚、升级失败回滚、不可改写和CLI/API/工具边界。

测试在收据INSERT触发器内先断言效果已插入，再故意失败，最后从独立连接验证两表均0行；撤掉故障后同一命令可成功。事务边界测试记录SQL顺序和连接数量，确认一次BEGIN IMMEDIATE/COMMIT，授权查询早于INSERT；预检时另一连接可获写锁，事务内校验时另一写入被锁住。

最终演示见demo-final/simulation-lifecycle.json：两张有效单、第一次执行、同ID重试、另一单执行、撤销第一单后重试；实际CLI退出码依次0/0/0/2，最终效果1份、收据2条、事件open、原Task不变、恢复未验证。初版demo保留不覆盖。

首轮执行器25项通过，随后审批/执行联合78项与全量450项通过，原输出保留。复查后增加手册预检与两个否决回归，最终输出在targeted-tests-recheck和offline-tests-recheck，未覆盖前一轮。所有模型、复核和审批都是标明的受控夹具；没有模型效果提升结论或新API费用。

## 数据库升级、失败恢复与限制

本轮只在临时库执行新DDL，未升级用户运行库。部署前停止API/Worker/审批/发布/执行进程，用SQLite backup API备份到新文件并确认可读，然后执行原initialize_database(Path('明确路径'))。仅增加两表/触发器，不回填旧效果，不消耗旧审批；重复初始化安全。晚期DDL失败整事务回滚，新表消失、旧业务记录保持。

```python
import sqlite3
with sqlite3.connect('data/aiops.sqlite3') as source, sqlite3.connect('data/aiops.pre-simulation.sqlite3') as backup:
    source.backup(backup)
```

执行事务内的效果或收据写入失败时两者一起回滚，原任务和审批不变；故障修复后，在审批仍有效时可使用同执行ID重试。不能靠删除效果/收据重试，那会破坏跨审批去重。

代码回退d38562e时应停用执行CLI，保留新增表及发布/撤销/效果/收据完整审计；旧代码本身无此执行入口，但不要用旧视图启动另一个不识别效果的执行器。若恢复数据库备份，必须先另存当前库、关闭所有连接，并保留完整发布、撤销与效果账本；恢复早于执行的旧备份可能丢失效果、允许再次模拟，不承诺跨任意旧备份恢复的exactly-once。授权重新开放前须恢复审计并人工核实，不能用Git恢复数据库或直接复制活跃SQLite文件。

本步只保证同一SQLite数据库、正常业务入口下的模拟效果至多一次，不承诺管理员改库/丢弃账本后的保证，也不把这个短事务方案推广到真实远程重启。没有外部副作用、恢复采样或关闭事件；恢复验证是下一步，尚未开始。

最终真实结果：审批/执行联合80 passed in 21.72s，全量452 passed in 60.09s，退出码均0；执行器新增30项，历史审批50项仍通过。最终CLI演示退出码0。
