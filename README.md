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

当前完成阶段1基础后端、阶段2 A2 纯函数检测器及 A3 事件持久化服务。A3 通过 Python 服务入口处理采样，尚未接入 HTTP 检测接口或 Worker。

| 文件 | 用途 |
| --- | --- |
| `app/main.py` | FastAPI 工厂、启动时初始化数据库，以及健康检查、生成模拟指标、查询指标三个接口。 |
| `app/core/config.py` | 项目路径、数据目录和默认 SQLite 路径。 |
| `app/monitor/simulator.py` | `MetricSample` 数据结构和五类模拟指标，支持三个故障场景。 |
| `app/monitor/detector.py` | 检测规则、状态、结果和 `evaluate_sample()`；连续两次异常或恢复才转换状态，忽略重复或旧时间戳。 |
| `app/monitor/incidents.py` | `IncidentService.process_sample()` 在一个事务中保存检测进度、创建/更新/恢复事件；`list_incidents()` 查询事件和最近证据。 |
| `app/persistence/database.py` | SQLite 连接、事务和增量建表脚本，已有事件、检测状态、最近证据及预留任务表。 |
| `app/**/__init__.py` | Python 包标识及简短模块说明。 |
| `tests/test_stage1.py` | 三项阶段1 API、参数校验和临时 SQLite 持久化测试。 |
| `tests/test_detector.py` | 26 项参数化检测用例，覆盖阈值、连续计数、恢复、分组、重复、乱序和固定种子回放。 |
| `tests/test_incidents.py` | 事件生命周期、回放去重、跨实例恢复、并发、数据库约束、旧库升级和故障回滚测试。 |
| `pyproject.toml` | 项目元数据、Python 版本、运行/测试依赖、pytest 和打包配置。 |
| `.gitignore` | 排除虚拟环境、缓存、环境变量文件和运行数据库。 |
| `README.md` | 项目状态、启动命令、接口和文件说明。 |

## 版本目录约定

项目根目录保存当前开发代码。每次完成一个可验收迭代，新增一个 `versions/序号-阶段任务/` 目录，保留当时的源码、测试、README、`pyproject.toml` 和 `.gitignore`。

- 首份快照为 `versions/001-stage2-a2/`，对应阶段1加 A2 检测器的当前状态。
- A3 快照为 `versions/002-stage2-a3/`，包含事件持久化和新增数据库测试。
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
