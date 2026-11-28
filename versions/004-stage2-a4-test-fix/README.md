# AI SRE Agent

A local, simulated enterprise operations agent prototype. It does not connect to or modify real infrastructure.

## Stage 1: run locally

```powershell
cd aiops-agent
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
python -m uvicorn app.main:app --reload
```

Open `http://127.0.0.1:8000/docs` for the API explorer.

Stage 1 exposes:

- `GET /health` — checks application access to SQLite.
- `GET /api/v1/metrics/simulated?service=orders` — generates and persists normal synthetic metrics.
- `GET /api/v1/metrics/simulated?service=orders&scenario_id=orders_error_rate` — simulate order errors.
- `GET /api/v1/metrics/simulated?service=orders&scenario_id=database_connections` — simulate high DB connections.
- `GET /api/v1/metrics/simulated?service=orders&scenario_id=downstream_timeout` — simulate a downstream timeout.
- `GET /api/v1/metrics?service=orders&limit=50` — reads recent persisted samples.

The `scenario_id` query only controls synthetic input data. It does not create an incident or run detection; those belong to a later stage.

The SQLite database is created at `data/aiops.sqlite3`. Metrics are synthetic; no host metrics are collected.

## Verify

```powershell
python -m pytest -q
```

Later stages will add incident detection, Agent investigation, retrieval, approvals, and recovery verification.

## 当前进度与文件说明

当前完成阶段1基础后端、阶段2 A2 检测器、A3 事件持久化及 A4 任务服务与单机 Worker。支持手动触发检测、查询事件、任务排队、步骤记录、有限重试、租约过期回收及取消。Worker 首个步骤收集只读证据，LangGraph 调查将在后续阶段接入。

| 文件 | 用途 |
| --- | --- |
| `app/main.py` | FastAPI 工厂、启动时初始化数据库，以及健康检查、生成模拟指标、查询指标三个接口。 |
| `app/core/config.py` | 项目路径、数据目录和默认 SQLite 路径。 |
| `app/monitor/simulator.py` | `MetricSample` 数据结构和五类模拟指标，支持三个故障场景。 |
| `app/monitor/detector.py` | 检测规则、状态、结果和 `evaluate_sample()`；连续两次异常或恢复才转换状态，忽略重复或旧时间戳。 |
| `app/monitor/incidents.py` | `IncidentService.process_sample()` 在一个事务中保存检测进度、创建/更新/恢复事件；`list_incidents()` 查询事件和最近证据。 |
| `app/tasks/service.py` | 任务入队、原子领取、租约、结果提交、取消和步骤查询。 |
| `app/worker.py` | 独立单机 Worker 入口，收集只读证据并推进任务状态。 |
| `app/persistence/database.py` | SQLite 连接、事务和增量建表脚本，已有事件、检测状态、最近证据及预留任务表。 |
| `app/**/__init__.py` | Python 包标识及简短模块说明。 |
| `tests/test_stage1.py` | 三项阶段1 API、参数校验和临时 SQLite 持久化测试。 |
| `tests/test_detector.py` | 26 项参数化检测用例，覆盖阈值、连续计数、恢复、分组、重复、乱序和固定种子回放。 |
| `tests/test_incidents.py` | 事件生命周期、回放去重、跨实例恢复、并发、数据库约束、旧库升级和故障回滚测试。 |
| `tests/test_tasks.py` | 任务/事件事务、任务去重、Worker、竞争领取、重试上限、取消、子进程中断恢复、API 和旧任务表升级。 |
| `pyproject.toml` | 项目元数据、Python 版本、运行/测试依赖、pytest 和打包配置。 |
| `.gitignore` | 排除虚拟环境、缓存、环境变量文件和运行数据库。 |
| `README.md` | 项目状态、启动命令、接口和文件说明。 |

## 版本目录约定

项目根目录保存当前开发代码。每次完成一个可验收迭代，新增一个 `versions/序号-阶段任务/` 目录，保留当时的源码、测试、README、`pyproject.toml` 和 `.gitignore`。

- 首份快照为 `versions/001-stage2-a2/`，对应阶段1加 A2 检测器的当前状态。
- A3 快照为 `versions/002-stage2-a3/`，包含事件持久化和新增数据库测试。
- A4 快照为 `versions/003-stage2-a4/`，包含任务服务、独立 Worker、检测 API 和任务查询 API。
- A4 测试补强快照为 `versions/004-stage2-a4-test-fix/`，补充执行成功与结果断言。
- 后续迭代新增目录，历史快照保持不变，并通过 Git commit 记录。
- 快照不包含 `.git`、虚拟环境、缓存、数据库、密钥或其他快照目录。
- 可在任一快照目录中独立安装依赖、运行 API 和测试，命令同上；安装时会重新解析依赖，当前尚无精确依赖锁文件。

A2 验证结果为 29 项测试通过。2026-11-28 的 A3 全量回归为 44 项通过，另有一条现有 Starlette/httpx 弃用警告。

## A3 事件服务与状态语义

先调用 `initialize_database(path)`，再用 `IncidentService(path).process_sample(sample)` 逐条处理同组按时间递增的 `MetricSample`。采集数据与检测是两个步骤，本服务不会向 `metric_samples` 再插入一份指标，也不会自动轮询已有数据。

- 指纹为 JSON 编码的 `[service, metric, rule_id]` 的 SHA-256；模拟场景标签不进入检测或证据。
- `detector_states` 保存每组的连续计数、最后处理时间、候选故障起点和规则配置。进程重启后从数据库恢复。
- 同时间戳或旧采样被忽略，即使值不同也不重算；晚到数据需要上游排序或另行离线回放。
- `BEGIN IMMEDIATE` 在读取状态前领取 SQLite 写锁；状态、事件和证据同事务提交。锁等待超时会返回 SQLite 错误，调用方可重试相同采样。
- 部分唯一索引约束同一指纹最多一个 `resolved_at IS NULL` 的活动事件。持续越线更新事件，恢复后保留历史，再次异常创建新 ID。
- `first_seen_at` 是连续异常的首个观测时间，`detected_at` 是确认异常时间，`last_seen_at` 是最近一次越过异常线的时间。`created_at` 是实际入库时间，回放时可能与观测时间相距较远。
- `occurrence_count` 是本次故障内已接受的越线采样数，创建时包含确认所需的前置点。正常、中间区间和重复点不增加该数。
- `incident_evidence` 保存最近观测的数值、阈值和判定原因，并非完整 Trace。当前严重级别固定为 `warning`。修改同一规则的参数时必须使用新的 `rule_id`，避免混用已有连续计数。
- 最大采样间隔仅在规则配置 `max_gap` 时启用；绝对数据新鲜度和时钟校验由后续调用层负责。当前资源维度只有 service，尚无 host 标识。

## 数据库升级与失败恢复

A3 是增量升级，保留原有 `metric_samples`、`incidents` 和 `tasks`，新增两个表和一个活动事件唯一索引。初始化包在同一事务中，支持重复运行，尚无通用迁移框架。

升级已有数据库前停止应用及其他写入进程，并使用 SQLite backup API 备份。以下示例应在项目根目录运行，每次使用新的备份文件名，确认备份成功后再启动新版应用。

```powershell
.\.venv\Scripts\python.exe -c "import sqlite3; src=sqlite3.connect('file:data/aiops.sqlite3?mode=ro', uri=True); dst=sqlite3.connect('data/aiops.pre-a3.sqlite3'); src.backup(dst); dst.close(); src.close()"
```

应用启动会执行增量初始化，也可以手动执行：

```powershell
.\.venv\Scripts\python.exe -c "from app.persistence.database import initialize_database; initialize_database()"
```

如果旧库已有同指纹的重复活动事件，升级失败并回滚，旧记录不删除。先检查冲突，不自动合并或清库：

```sql
SELECT fingerprint, COUNT(*) FROM incidents
WHERE resolved_at IS NULL GROUP BY fingerprint HAVING COUNT(*) > 1;
```

失败时保留原库和错误记录，使用 A2 快照启动旧版。升级成功但需回退时，停止所有数据库访问进程，先备份当前库，再通过 SQLite backup API 将升级前备份恢复到运行库，最后从 `versions/001-stage2-a2/` 启动应用并指向恢复的数据库。恢复会撤销备份之后的数据库变更，应确认后执行。快照默认数据目录位于快照内部，切换代码时必须显式指定需要使用的数据库路径。

确认需要撤销升级后变更后，在项目根目录恢复并用 A2 代码启动原数据库：

```powershell
.\.venv\Scripts\python.exe -c "import sqlite3; src=sqlite3.connect('file:data/aiops.pre-a3.sqlite3?mode=ro', uri=True); dst=sqlite3.connect('data/aiops.sqlite3'); src.backup(dst); dst.close(); src.close()"
.\.venv\Scripts\python.exe -c "import sys; from pathlib import Path; import uvicorn; db=Path('data/aiops.sqlite3').resolve(); sys.path.insert(0, str(Path('versions/001-stage2-a2').resolve())); from app.main import create_app; uvicorn.run(create_app(db), host='127.0.0.1', port=8000)"
```

旧库如果存在手工创建但没有对应 `detector_states` 的活动事件，A3 服务会报告状态不一致并回滚。需先检查其来源并制定修复方案；原阶段1未实现事件写入，正常阶段1数据库不应有此类记录。

## A4 任务接口和运行

| 方法 | 接口 | 行为 |
| --- | --- | --- |
| POST | `/api/v1/detections/run?service=orders&limit=100` | 读取最近最多500条错误率样本，按时间正序处理，返回事件和任务 ID。 |
| GET | `/api/v1/incidents?service=orders` | 查询事件和最近证据。 |
| POST | `/api/v1/incidents/{incident_id}/tasks` | 幂等取得/创建调查任务，返回202；不存在的事件返回404。 |
| GET | `/api/v1/tasks/{task_id}` | 查询任务状态、尝试次数、步骤、错误码和结果；不公开领取令牌。 |
| POST | `/api/v1/tasks/{task_id}/cancel` | 取消排队或运行任务；已完成的任务返回409；重复取消保持取消状态。 |

`POST /detections/run` 的每条采样各自提交事务，请求中断后重放可继续。初版只处理错误率规则，最近窗口大小由调用方指定；超过500条的积压需要另行分批回放，本接口不会自动补齐全部历史。采样没有定时任务，仍需实际多次请求生成。

新事件与首个调查任务同事务创建。`tasks.incident_id` 唯一，一个事件对应一个初始调查任务，重复请求返回同一任务 ID，包括失败或取消后的请求。当前没有重新调查接口，故障恢复后再次发生会产生新事件及新任务。A3 已存在的事件可显式调用任务接口入队。

状态变化为 `queued -> running -> succeeded`；可重试失败回到 `queued`，等待2秒后再领取；最多3次尝试，耗尽后 `failed`。参数或未知执行错误直接失败。每次领取生成 `collect_evidence` 步骤记录，失败、成功或中断均保留。查询时结果和步骤在同一读事务读取。

Worker 独立运行，API 不会偷偷启动线程或执行调查：

```powershell
.\.venv\Scripts\python.exe -m app.worker
# 最多领取并执行一个就绪任务
.\.venv\Scripts\python.exe -m app.worker --once
# 指定另一份数据库
.\.venv\Scripts\python.exe -m app.worker --database data/demo-a4.sqlite3 --once
```

每次领取在短写事务中完成；执行步骤期间释放写锁。租约默认30秒，进程退出后，新 Worker 等待租约过期再回收。提交检查状态、尝试次数、领取令牌和租约，旧 Worker 的迟到结果被拒绝。取消会使领取令牌失效，无法强制终止已经运行的 Python 函数。当前步骤只读，可安全重跑；租约不能保证外部副作用只发生一次。后续工具阶段需要独立幂等保护，接入长耗时调用时也需要补充超时/续租设计。

A5 接入模型调用前必须验收调用时限与租约的关系：无续租时，领取后等待并发名额、所有调用超时、有限重试、退避以及提交结果的总预算应小于租约，并预留余量。超过此预算的流程应实现受领取令牌保护的续租，并明确续租失败后停止调度和丢弃迟到结果。测试需覆盖正常调用不误过期、调用超时、重试耗尽、续租失败（若采用）及旧令牌拒绝。当前 A4 尚未实现续租或模型调用超时。

默认任务保存 `kind=evidence_snapshot` 结果，包含实际事件与最近检测证据。它尚不作根因诊断。读取到已恢复事件时，快照中会保留其最新状态。

### 独立演示

首次使用一份尚不存在的演示库，在项目根目录的第一个终端启动：

```powershell
.\.venv\Scripts\python.exe -c "from pathlib import Path; import uvicorn; from app.main import create_app; uvicorn.run(create_app(Path('data/demo-a4.sqlite3')), host='127.0.0.1', port=8000)"
```

第二个终端生成两次故障采样、检测并领取任务：

```powershell
1..2 | ForEach-Object { Invoke-RestMethod 'http://127.0.0.1:8000/api/v1/metrics/simulated?scenario_id=orders_error_rate' }
$detection = Invoke-RestMethod -Method Post 'http://127.0.0.1:8000/api/v1/detections/run'
$taskId = ($detection.items | Where-Object task_id | Select-Object -Last 1).task_id
Invoke-RestMethod "http://127.0.0.1:8000/api/v1/tasks/$taskId"
.\.venv\Scripts\python.exe -m app.worker --database data/demo-a4.sqlite3 --once
Invoke-RestMethod "http://127.0.0.1:8000/api/v1/tasks/$taskId"
```

预期任务从 `queued` 变成 `succeeded`，一次步骤为 `collect_evidence`。真实错误和失败记录应保留，不能将未运行的演示步骤描述成已验证的生产运行。

## A4 数据库升级和回退

升级前停止 API、Worker 和其他写库进程，沿用上面的 SQLite backup API，改用新备份名 `data/aiops.pre-a4.sqlite3`。初始化在一个事务内创建 `task_steps`、任务事件唯一索引，并检查 `PRAGMA table_info(tasks)`，仅补齐缺失列 `available_at`、`lease_token`、`lease_expires_at`、`max_attempts`。可重复运行，历史事件、指标、任务结果和尝试次数保留。默认最大尝试次数为3。

旧 `pending` 任务转为 `queued`；没有完整租约的旧 `running` 任务也转为 `queued`，错误码标记为 `legacy_unleased_task`。已有有效租约保持原样。若旧库同一事件存在多条任务，唯一索引创建失败、升级回滚，不自动删记录。升级前可检查：

```sql
SELECT incident_id, COUNT(*) FROM tasks GROUP BY incident_id HAVING COUNT(*) > 1;
```

升级失败时保留数据库及错误，重新使用 A3 代码。需要撤销已成功升级后的数据变更时，停止所有写入，先备份当前库，再用上面的恢复命令将源改为 `data/aiops.pre-a4.sqlite3`，以 `versions/002-stage2-a3/` 代码启动并明确指定恢复的数据库路径。恢复会丢失备份后的更改，应确认后操作。Git 回退只能恢复代码，数据库必须独立备份和恢复。

2026-11-28 A4 全量回归：64项通过，1条现有测试依赖弃用警告。包含正常执行、有限重试、领取竞争、过期令牌拒绝、单独子进程领取后退出再恢复、命令行执行以及 API 闭环测试。
