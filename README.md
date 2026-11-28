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

当前完成阶段1基础后端，以及阶段2 A2 的独立纯函数检测器。检测器尚未接入 HTTP 接口或事件持久化。

| 文件 | 用途 |
| --- | --- |
| `app/main.py` | FastAPI 工厂、启动时初始化数据库，以及健康检查、生成模拟指标、查询指标三个接口。 |
| `app/core/config.py` | 项目路径、数据目录和默认 SQLite 路径。 |
| `app/monitor/simulator.py` | `MetricSample` 数据结构和五类模拟指标，支持三个故障场景。 |
| `app/monitor/detector.py` | 检测规则、状态、结果和 `evaluate_sample()`；连续两次异常或恢复才转换状态，忽略重复或旧时间戳。 |
| `app/persistence/database.py` | SQLite 连接、事务和建表脚本。`incidents`、`tasks` 只有预留表结构，业务逻辑尚待实现。 |
| `app/**/__init__.py` | Python 包标识及简短模块说明。 |
| `tests/test_stage1.py` | 三项阶段1 API、参数校验和临时 SQLite 持久化测试。 |
| `tests/test_detector.py` | 26 项参数化检测用例，覆盖阈值、连续计数、恢复、分组、重复、乱序和固定种子回放。 |
| `pyproject.toml` | 项目元数据、Python 版本、运行/测试依赖、pytest 和打包配置。 |
| `.gitignore` | 排除虚拟环境、缓存、环境变量文件和运行数据库。 |
| `README.md` | 项目状态、启动命令、接口和文件说明。 |

## 版本目录约定

项目根目录保存当前开发代码。每次完成一个可验收迭代，新增一个 `versions/序号-阶段任务/` 目录，保留当时的源码、测试、README、`pyproject.toml` 和 `.gitignore`。

- 首份快照为 `versions/001-stage2-a2/`，对应阶段1加 A2 检测器的当前状态。
- 后续迭代新增目录，历史快照保持不变，并通过 Git commit 记录。
- 快照不包含 `.git`、虚拟环境、缓存、数据库、密钥或其他快照目录。
- 可在任一快照目录中独立安装依赖、运行 API 和测试，命令同上；安装时会重新解析依赖，当前尚无精确依赖锁文件。

2026-11-27 的 A2 验证结果为 29 项测试通过，另有一条现有 Starlette/httpx 弃用警告。
