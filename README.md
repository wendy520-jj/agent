# AI SRE Agent

面向模拟订单服务的故障调查与审批原型。系统把**查到了什么、模型推断了什么、谁批准了动作**分别记录。模型提出候选，审批和模拟执行由本机独立入口控制。所有业务数据均为模拟数据。

[第 124 版工程验收与本机负载实测](versions/124-a12-acceptance/REPORT.md) · [逐例核算及受控恢复验收入口](acceptance_demo.py)

## 三分钟看项目

在仓库根目录使用 Python 3.11+。已有虚拟环境可直接运行最后一行。演示需要仓库中的手册、评测归档和版本核验脚本。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -c requirements-dev.lock -e ".[dev]"
.\.venv\Scripts\python.exe -X utf8 -B -m interview_demo
```

演示使用临时 SQLite 和 HTTP Mock，无需密钥、GPU 或在线模型。第三步只读历史真实回答。

1. **调查**。模拟错误率连续超限后创建事件和任务。混合模式先查依赖与手册，再由脚本模拟模型选一次补查。通过 FastAPI 读取任务。预期 `succeeded / needs_review / approved=false`。
2. **审批与恢复**。另一个临时库使用受控复核和审批数据，运行真实本机模拟执行与恢复 CLI。两张收据只产生一次模拟效果。连续取得合格的新样本后，事件关闭。第一步草稿不会进入这一步。
3. **失败复盘**。核验六份历史任务，再展示 R2 的两段模型原文。规划承认缺少基线，报告却断言指标偏高。结构校验无法证明这句话成立。

[演示输出](versions/123-interview/demo.txt) · [面试讲解、代码索引与局限](docs/interview.md) · [评测逐项复核](versions/122-a11-hybrid-pair/REVIEW.md)

## 系统架构与信任边界

```mermaid
flowchart TD
    API[FastAPI 与手动模拟采样] --> D[连续阈值检测与事件去重]
    D --> T[SQLite 任务与单机 Worker]
    T --> G[LangGraph 调查]
    G --> I[Inference Manager]
    I --> P[Mock 或独立评测的模型接口]
    G --> R[只读工具与参数校验]
    R --> M[指标与依赖观测]
    R --> K[运维手册检索]
    R --> G
    G --> C[程序证据目录与 Trace]
    C --> H[交接摘要和待审草稿]
    H --> V[任务详情 API]
    subgraph A8[独立的审批与模拟恢复演示]
        A[受控复核与审批记录] --> X[本机 CLI 事务复查与模拟执行]
        X --> Y[效果后新样本验证]
        Y --> Z[关闭事件并保留证据]
    end
```

## 三种策略在同一对模拟案例上的表现

| 策略 | 依赖状态实际覆盖 | 模型调用 | 输入 / 输出 Token | 估算费用（元） |
|---|---:|---:|---:|---:|
| 动态 | 0/2 | 9 | 20051 / 3932 | 0.071558 |
| 固定 | 2/2 | 2 | 5980 / 1606 | 0.024808 |
| 混合 | 2/2 | 4 | 10083 / 2044 | 0.036518 |

每行合计两次任务，来自第 120、122 版的历史 DeepSeek 调用。费用按归档时峰值未命中估算。固定与混合的依赖查询由程序发起。混合组两次模型都直接结束，未使用可选补查。这组数据没有证明混合优于固定，也不支持总体诊断成功率。更早的 [24 项配对评测](versions/118-a11-paired-results/REVIEW.md) 保留了未成稿任务。

**使用范围**：单机研究与求职演示。无常驻采集、真实基础设施变更或生产值班保障。以下按开发阶段保留历史说明，各阶段命令与统计对应当时版本。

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

当前完成阶段1基础后端，以及阶段2 A2 检测器、A3 事件持久化、A4 单机 Worker、A5 工具与 Inference Manager、A6 本地运维手册检索与来源校验。A7 已将中性输入和LangGraph接入单机Worker的独立Mock模式，支持进度/Trace持久化、任务API查询与整任务重试；可选生成绑定当前证据的结构化报告草稿并分别检查事实、出处与语义复核。尚未开放真实多轮模型调查；此前v3.1真实单例仍未通过。默认 Worker 保持只读证据收集，可显式选择固定工具后摘要或图Mock模式。

| 文件 | 用途 |
| --- | --- |
| `app/main.py` | FastAPI 工厂、启动时初始化数据库，以及健康检查、生成模拟指标、查询指标三个接口。 |
| `app/core/config.py` | 项目路径、数据目录和默认 SQLite 路径。 |
| `app/monitor/simulator.py` | `MetricSample` 数据结构和五类模拟指标，支持三个故障场景。 |
| `app/monitor/detector.py` | 检测规则、状态、结果和 `evaluate_sample()`；连续两次异常或恢复才转换状态，忽略重复或旧时间戳。 |
| `app/monitor/incidents.py` | `IncidentService.process_sample()` 在一个事务中保存检测进度、创建/更新/恢复事件；`list_incidents()` 查询事件和最近证据。 |
| `app/tasks/service.py` | 任务入队、原子领取、租约、结果提交、取消和步骤查询。 |
| `app/worker.py` | 独立单机 Worker 入口，收集只读证据并推进任务状态。 |
| `app/tools/registry.py` | 工具白名单、参数与输出校验、service 权限范围、超时、统一结果和调用日志。 |
| `app/tools/investigation.py` | 指标时间窗查询和真实手册检索工具，支持显式注入检索实现。 |
| `app/rag/retrieval.py` | 中文双字分词、段落加载、BM25 排序、service 过滤、来源定位与引用校验。 |
| `app/rag/runbooks/*.md` | 两份自编模拟业务手册，包含7个稳定编号的排查段落。 |
| `app/rag/evaluate.py`、`evaluation_cases.json` | 固定12条人工标注查询和可复跑的检索评估入口。 |
| `reports/a6-retrieval.json`、`.md` | 实际逐查询检索结果、得分、指标分母和语料/用例哈希。 |
| `app/inference/manager.py` | 模型配置、单 Provider、调用总预算、并发限制、有限重试、输出检查、Token/延迟/成本记录。 |
| `app/inference/deepseek_validation.py` | 本轮 DeepSeek 四次请求验证入口，记录人民币预算预留、用量、费用估算和失败停止状态。 |
| `app/api/infrastructure.py` | 工具执行和模型摘要 API，使用服务端创建的工具权限上下文。 |
| `app/persistence/database.py` | SQLite 连接、事务和增量建表脚本，已有事件、检测状态、最近证据及预留任务表。 |
| `app/**/__init__.py` | Python 包标识及简短模块说明。 |
| `tests/test_stage1.py` | 三项阶段1 API、参数校验和临时 SQLite 持久化测试。 |
| `tests/test_detector.py` | 26 项参数化检测用例，覆盖阈值、连续计数、恢复、分组、重复、乱序和固定种子回放。 |
| `tests/test_incidents.py` | 事件生命周期、回放去重、跨实例恢复、并发、数据库约束、旧库升级和故障回滚测试。 |
| `tests/test_tasks.py` | 任务/事件事务、任务去重、Worker、竞争领取、重试上限、取消、子进程中断恢复、API 和旧任务表升级。 |
| `tests/test_tools.py`、`tests/test_inference.py` | 工具权限/错误分类、模型接口 HTTP Mock、并发/超时/取消、Token/费用和 Worker 租约回归测试。 |
| `tests/test_retrieval.py` | 分词、BM25手算、service过滤、来源行号、引用错误、语料版本和API/Worker集成测试。 |
| `pyproject.toml` | 项目元数据、Python 版本、运行/测试依赖、pytest 和打包配置。 |
| `.gitignore` | 排除虚拟环境、缓存、环境变量文件和运行数据库。 |
| `README.md` | 项目状态、启动命令、接口和文件说明。 |

## 版本目录约定

项目根目录保存当前开发代码。每次完成一个可验收迭代，新增一个 `versions/序号-阶段任务/` 目录，保留当时的源码、测试、README、`pyproject.toml` 和 `.gitignore`。

- 首份快照为 `versions/001-stage2-a2/`，对应阶段1加 A2 检测器的当前状态。
- A3 快照为 `versions/002-stage2-a3/`，包含事件持久化和新增数据库测试。
- A4 快照为 `versions/003-stage2-a4/`，包含任务服务、独立 Worker、检测 API 和任务查询 API。
- A4 测试补强快照为 `versions/004-stage2-a4-test-fix/`，补充执行成功与结果断言。
- A5 快照为 `versions/005-stage2-a5/`，包含工具框架、模型调用管理及限时摘要模式。
- A6 快照为 `versions/006-stage2-a6/`，包含手册、检索器、引用校验及实际评估报告。
- A6 输出校验补强快照为 `versions/007-stage2-a6-output-validation/`，在工具返回前验证来源与语料快照一致。
- A7 验证准备快照为 `versions/008-stage2-a7-smoke-prep/`，仅包含真实调用前的 smoke 工具与准备报告，真实验证尚待服务资源。
- A7 真实验证快照为 `versions/009-stage2-a7-deepseek-validation/`，保存兼容参数、预算脚本、四次真实响应及人工审查结果。
- A7 下游单次修订快照为 `versions/010-stage2-a7-downstream-v2/`，保存分维度评分、一次重跑及严格输出失败，原历史不覆盖。
- A7 离线契约快照为 `versions/011-stage2-a7-offline-contract/`，新增数字/单位契约与逐结论引文审查，不调用真实模型。
- A7 证据职责修订快照为 `versions/012-stage2-a7-evidence-scoring/`，区分观测事实与手册方法，补充 v3 来源检查并删除手册中的模拟中心值。
- A7 v3.1 单次真实验证快照为 `versions/013-stage2-a7-v3-real-validation/`，保存长度/预算预检、4096输出限额、一次响应原文与分层复核。
- A7 去答案泄漏快照为 `versions/014-stage2-a7-neutral-input/`，包含中性初始告警、后续依赖/历史查询与有数据/无数据离线样例，不调用模型。
- A7 最小动态图快照为 `versions/015-stage2-a7-minimal-langgraph/`，包含LangGraph只读循环、受控Mock决策、预算/权限/时间边界、18项新增测试及依赖清单，不接Worker或真实模型。
- A7 Worker接图快照为 `versions/016-stage2-a7-worker-investigation/`，包含Mock调查任务、租约保护的进度/Trace保存、API查询及进程中断重试，没有真实模型或节点级resume。
- A7 诊断草稿快照为 `versions/017-stage2-a7-diagnosis-draft/`，包含可选Mock报告阶段、当前证据目录、逐结论引用与独立复核门禁，不包含审批或修复。
- A7 复核记录快照为 `versions/018-stage2-a7-review-records/`，包含本机复核CLI、SQLite追加记录、幂等/竞态保护及只读查询API，复核不构成修复审批。
- A8 本地通知快照为 `versions/019-stage2-a8-local-notifications/`，包含任务完成同事务的通知记账、去重和只读通知查询，没有外部投递或修复审批。
- A8 模拟修复审批快照为 `versions/020-stage2-a8-repair-approvals/`，包含具体动作提案、独立批准/拒绝、15分钟时效、上下文绑定和只读查询；不含执行器。
- A8 发布版本校验修复快照为 `versions/021-stage2-a8-knowledge-release-fence/`，用SQLite递增发布版本防止批准竞态及A→B→A复活，旧单不补绑。
- A8 发布校验重放快照为 `versions/022-stage2-a8-knowledge-release-replay/`，以实际临时Worker演示发布竞态拒批及回滚后新旧单差异，不接执行器。
- A8 审批撤销快照为 `versions/023-stage2-a8-approval-revocation/`，追加不可改写撤销记录，保留原批准，旧单不可恢复，仍无执行器。
- A8 最小模拟执行快照为 `versions/024-stage2-a8-simulation-executor/`，本机CLI同事务复查授权、按事件/动作去重效果，事件保持open，不含恢复验证。
- A8 恢复验证快照为 `versions/025-stage2-a8-recovery-verification/`，只用首次效果后新采样复用原检测器验证，原子关闭/记录证据，保留自然恢复，未进入A9。
- A8 恢复证据冲突补强快照为 `versions/026-stage2-a8-recovery-conflicts/`，同UTC时间不同数值中断验证计数，避免挑选健康重复值误关事件，仍不启动A9。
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

A5 接入模型调用前必须验收调用时限与租约的关系：无续租时，领取后等待并发名额、所有调用超时、有限重试、退避以及提交结果的总预算应小于租约，并预留余量。超过此预算的流程应实现受领取令牌保护的续租，并明确续租失败后停止调度和丢弃迟到结果。A5 采用总超时策略，具体预算和限制见下文；当前没有续租。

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

## A5 工具和统一模型调用

### 工具执行

`ToolRegistry.execute(name, parameters, context)` 的上下文由调用方后端按事件 service 创建，包含允许的工具名。模型参数不能增加权限。两个工具均只读：

| 工具 | 参数 | 返回 |
| --- | --- | --- |
| `query_metrics` | service、metric、带时区的 start/end、limit（1～500） | 时间窗内采样，包含可追踪的数据库 ID，排除 scenario_id。 |
| `search_runbooks` | service、query、top_k（1～5） | 默认检索本地运维手册，返回带来源的段落；无匹配返回 empty，仍支持显式注入检索函数。 |

工具参数禁止额外字段和反转时间窗。查询使用参数化 SQL、`query_only` 连接设置，时间边界转 UTC；当前指标采集使用 UTC ISO 字符串。旧库若混用其他时间格式，需先规范化再依赖 SQL 字符串时间比较。

统一结果包含 request_id、tool、status（success/empty/error）、items、error_code、latency_ms。错误区分未知工具、权限不足、service 越界、无效参数、异常工具输出、超时和执行失败；不直接返回底层异常文本。默认每工具最多等待2秒，无自动重试。取消协程不保证终止已在后台线程运行的 SQLite 只读查询，故只读工具不可执行修复。

API `POST /api/v1/services/{service}/tools/{name}` 接收 `{"parameters": {...}}`，响应中的错误码映射到404、403、422、504或502。路径中的 service 是本地单用户演示的权限范围；当前没有登录鉴权或租户隔离。A7 调用工具时应由任务绑定的事件决定 service。

### Inference Manager

`InferenceManager.generate(prompt, max_tokens, output_model, task_id)` 只通过一个 `CompatibleProvider` 适配 chat-completions HTTP 服务。请求总超时覆盖并发排队、所有尝试和退避。配置在启动时读取，Provider 本身不重试，避免重试次数相乘。

默认单次尝试4秒、最多重试1次、退避0.2秒、总超时12秒、单进程单 Manager 并发1。只重试网络/连接超时及429、500、502、503、504；401、异常响应、空文本、截断和输出 schema 错误直接失败。取消和超时均释放并发名额。API 与 Worker 是不同进程，限制不是跨进程全局限流。

每次请求生成 `llm_call` JSON 日志，记录 request_id、可选 task_id、模型、状态、尝试次数、排队及总耗时、已知 Token 数和估算成本。`tool_call` 日志记录工具、状态、耗时和错误码。日志不记录 prompt、生成文本、API key 或响应错误正文。Worker 成功的摘要结果及调用记录会写入任务结果；失败调用记录目前保留在标准日志，持久化完整 Trace 后续实现。

Token 以 Provider 返回的 usage 为准，缺失时记 null，不用字符数伪造。价格默认未知；只有 usage 完整且输入/输出单价均配置时，按每百万 Token 美元价估算成本。重试可能已产生费用但拿不到 usage，标记 usage_complete=false、保留已知 Token，整次请求成本为 null。价格是运行配置，必须在真实服务启用前核实币种和当时价格。0美元单价也必须明确配置，不能据默认值推断本地成本。

### 配置与入口

默认地址为 `http://127.0.0.1:8080/v1/chat/completions`，默认模型名 `local-model`。启动不会自动调用、安装或下载模型。A5 的模型测试通过进程内 HTTP Mock 运行；A7 开始先做最小真实模型验证，A9 再完成本机部署和性能实验。

支持环境变量 `AIOPS_LLM_ENDPOINT`、`MODEL`、`API_KEY`、`ATTEMPT_TIMEOUT`、`TOTAL_TIMEOUT`、`RETRIES`、`CONCURRENCY`、`BACKOFF`、`INPUT_USD_PER_MILLION`、`OUTPUT_USD_PER_MILLION`，每个变量都必须带 `AIOPS_LLM_` 前缀。使用当前进程环境，不自动读取 .env。密钥单独存储，URL 禁止嵌入凭据或 query 参数。不跟随重定向，不自动使用系统代理。

`POST /api/v1/inference/summary` 接收 prompt 和可选 max_tokens（1～1024），要求模型返回 `observations` 和 `missing_evidence` 两个字符串列表，可选 `citations` 列表含 source_id/quote。成功返回内容、校验后的 JSON 和调用记录；失败返回脱敏错误码和 request_id。该接口也会访问配置的服务，启动真实/收费服务前需确认配置和预算。该通用接口只做 schema 校验；与实际检索结果关联的引用校验在 Worker 流程中执行。

当模型服务已由用户准备好时，可显式运行摘要模式：

```powershell
.\.venv\Scripts\python.exe -m app.worker --model-summary --once
```

摘要模式通过相同工具接口获取证据，再调用统一模型管理器，保存 `kind=model_evidence_summary`。它按固定步骤汇总观测和缺失证据，尚未动态选择工具；A7 会替换为 LangGraph 调查。A6 已接入真实本地手册，生成的引用会校验实际检索结果与原文。

### 超时和租约验收

摘要模式默认租约45秒、handler 总预算20秒，内部模型总预算12秒，另为两个工具各预留2秒。构造时要求模型预算不超过 handler 预算减4秒，租约必须严格大于 handler 预算加10秒。10秒余量用于线程中的 SQLite 读操作返回及结果入库。普通只读 Worker 保持30秒租约。

外层异步超时限制整个摘要流程。SQLite 线程被取消后仍可能等待操作返回，操作系统调度也可能造成额外延迟；最后提交仍需通过租约和令牌检查，迟到结果会被拒绝。模型错误不再触发 Worker 额外自动重试，防止两层重试放大调用量；进程中断后的租约回收仍可能重新执行模型请求，因此重跑可能增加真实调用费用。

测试覆盖并发排队、退避、单次和总调用超时、handler 超时、取消释放名额、正常任务提交及过期结果拒绝。将来加入多步调查时，必须重新核算整段预算；若无法在预算内完成，应先实现续租并验证续租失败的行为。

A5 没有数据库 schema 变更；回退代码可以使用 `versions/004-stage2-a4-test-fix/`。已有数据库备份和恢复说明仍适用。httpx 已在开发环境中安装，本次仅将其声明移到运行依赖，没有安装或升级依赖。

2026-11-28 A5 全量测试结果：100项通过，1条现有 Starlette/httpx 弃用警告。模型 Token 数和费用计算用测试夹具验证，不能作为真实模型的性能或业务效果数据。

## A6 本地手册检索与引用

知识库由两份自编、明确标注为模拟业务的 Markdown 手册组成，内容覆盖数据库连接压力、疑似下游超时、证据不足及审批/恢复边界。每个 `##` 标题含稳定编号，例如 `## checks 数据库连接池的检查顺序`，切分后得到 `orders-database#checks`。文件名和编号构成来源 ID，新增段落不会改变其他段落 ID；重命名属于来源变更。

段落记录 service、revision、标题、正文、相对来源文件、起止行号及正文 SHA-256。完整语料还计算一个 corpus_sha256，随检索和 Worker 结果保存。修改正文需同步增加 revision 并重跑评估。API 的默认检索器在应用启动时加载，修改手册后需重启加载；Worker 每次摘要读取一份当前语料快照。缺少目录或格式错误会明确失败，空目录则检索为空。

### 分词与 BM25

先 NFKC 规范化并转小写，中文连续文本切成相邻双字，如“数据库”产生“数据”“据库”；单个汉字独立出现时保留单字。英文、数字和下划线组成完整词，如 `db_connections`。标点切开连续文本，不下载词典或模型。这个方法便于复现，但缺少词义和同义词能力，不能理解所有中文改写。

BM25 在先过滤 service 后的候选段落中计算，标题和正文一起索引。参数 k1=1.2、b=0.75，IDF 使用 `log(1+(N-df+0.5)/(df+0.5))`，采用常见的词频饱和与长度归一化公式。参数与 IDF 参考 [Apache Lucene 官方 BM25 文档](https://lucene.apache.org/core/9_9_1/core/org/apache/lucene/search/similarities/BM25Similarity.html)，实现为项目内的小型 Python 版本，没有复制 Lucene 源码或引入搜索服务。

查询词去重，返回正分段落的 Top-K，分数相同按 source_id 排序。得分表示相关性排序，不能解读为根因概率或可信度。整个语料只有7段，当前实现直接扫描即可；更大规模再评估索引方案。

### 引用与来源定位

`search_runbooks` 返回正文和来源元数据。可用 `GET /api/v1/services/orders/runbooks/orders-database%23checks` 定位对应段落；URL 中 `#` 必须编码成 `%23`。源文件路径相对于 `app/rag/`，可按 start_line/end_line 核对原文。服务不匹配或未知来源返回404。

模型摘要可以返回 `citations: [{"source_id": "...", "quote": "原文片段"}]`。Worker 校验引用来源属于当前 service、实际出现在本次检索结果中、正文哈希和修订版本一致，且引文是原段落的精确子串。检查失败时任务记录 `invalid_citation`，不保存为成功摘要。

这些检查验证引用出处，不判断段落是否在语义上支持某条根因结论。正确引文也可能被用于错误结论，该问题留给 A7 结果检查及 A11 诊断评估。空 citations 列表保持兼容，不能将它计算成“引用正确率100%”；真实模型引用正确率目前待验证。

### 复跑评估

```powershell
.\.venv\Scripts\python.exe -B -m app.rag.evaluate --output reports/a6-retrieval.json
.\.venv\Scripts\python.exe -B -m pytest -q -p no:cacheprovider
```

评估入口不调用模型、不读写数据库。固定12条人工标注查询，其中10条有相关段落，2条预期为空。JSON 保存用例和语料哈希、预期来源、实际 Top-3、分数和失败原因；Markdown 给出逐查询表。正例 Top-3 命中率、平均 Recall@3 和负例空结果正确数分别统计。

实际结果为 Top-3 命中10/10，平均 Recall@3=1.0000，Top-1命中9/10，空结果正确2/2。q01 的预期段落排第二，报告保留实际顺序。当前每条正例只标了一个目标段落，因此此用例集上的命中率与平均 Recall@3 数值相同。该小样本由同一项目作者编写和标注，未证明通用检索效果，也未测量真实模型生成质量。

自动化测试另含一个故意无关键词重合的漏召回用例，以及伪造引用、引用未检索段落、跨service、正文/版本变更等反例。Worker 集成测试使用真实检索结果和受控模型 Mock，分别验证有效引文成功、伪造引文失败。

2026-11-28 A6 全量回归：114项通过，1条现有测试依赖弃用警告。本轮没有数据库结构变更、依赖安装、模型下载或真实模型调用。回退代码可使用 A5 提交或 `versions/005-stage2-a5/`；既有数据库恢复方法仍适用。

### A6 工具输出的业务校验

`search_runbooks` 在返回给 API 或 Worker 前，先校验 `RunbookHit` 的必需字段、类型、非空正文、正有限得分及哈希格式，再与服务端加载的权威语料快照核对来源编号、service、修订号、标题、正文、来源文件、起止行号和正文哈希，并核对语料摘要。不仅检查“有来源编号”，还要求该编号确实存在且元数据与内容完全对应。未知/跨服务来源、正文替换、版本错配、重复段落和结果超出 top_k 均返回 `invalid_tool_output`，不向模型传递部分结果。

注入自定义检索后端同样经过该校验；使用另一份语料时，应显式传入对应 `RunbookRetriever` 快照。Worker 的检索输出校验与最终引用检查复用同一个快照。并发限制仍只作用于单个 Inference Manager 实例，API 与 Worker 各自管理请求。

2026-11-28 输出校验补强后的全量回归为132项通过，1条现有测试依赖警告。新增18项输出校验用例；数据库结构不变，可用 `versions/006-stage2-a6/` 回退本次代码修订。

### A7 开始时的最小真实模型验证

进入 LangGraph 实现前，先明确真实服务 endpoint、model、密钥来源、价格和小额调用预算。优先复用用户已经可用的本地或远程服务。若尚无可用服务，先说明缺少的资源，避免把 Mock 当作真实验证，也不自动下载模型或产生费用。

先使用一份固定事件和真实检索段落做一次受限调用，检查 HTTP 协议、模型名、输出 schema、引用出处、缺失证据表达、实际耗时和 Provider 可获得的 Token。必要时再用证据不足样例检查是否会把候选原因写成确定原因。保留原始输入输出与脱敏元数据，人工检查结论是否被指标和手册共同支持。正常响应本身不证明诊断正确；不符合时记录失败并优先修正适配或提示模板。根据实测调整调用时限及 Worker 租约预算后再扩大动态调查。本机自部署、负载与性能实验仍在 A9。

## A7 验证准备，等待真实服务

2026-11-28 检查时，当前进程没有 AIOPS_LLM 配置，项目无 .env，127.0.0.1 的8080、11434、1234端口未能建立连接。未据此推断其他端口或服务一定不可用。需提供服务 endpoint、model、密钥的本地配置方式、价格及本次试调用预算，才能继续真实验证。当前没有安装 LangGraph 或进入动态图实现。

`app/inference/smoke.py` 准备一个明确标为手工模拟数据的固定故障样例，并实际检索手册。它与后续真实模型调用分开，默认模式不会访问配置的推理服务：

```powershell
# 仅准备输入，不调用模型。已有输出文件会拒绝覆盖，请选择新的文件名。
.\.venv\Scripts\python.exe -B -m app.inference.smoke --output reports/a7-next-prepared.json
# 仅在服务、密钥、价格和本次费用预算确认后，显式执行一次真实调用。
.\.venv\Scripts\python.exe -B -m app.inference.smoke --execute --output reports/a7-real-smoke-001.json
```

真实模式复用 Inference Manager，强制关闭重试、输出上限256 Token，一次运行最多一个请求。请求超时仍可能在服务端产生费用，次数和输出上限不等于服务商账单硬限制。调用配置保留时排除 api_key，禁止把真实密钥提交到 Git 或对话。

报告保存固定输入、手册来源与哈希、原始输出、配置及 Provider 返回的模型标识（若提供）、Token、耗时和引用校验。即使输出不是合法 JSON，能拿到的原始文本也会保留。错误响应保留脱敏错误码和调用记录，不保存凭据或 Provider 错误正文。报告区分 `technical_checks_passed` 与始终待人工审查的 `diagnosis_quality`。至少一条实际检索来源的有效引文是 smoke 技术检查要求；正确 JSON 和有效出处仍不能证明诊断结论正确。

已保存 `reports/a7-smoke-prepared.json`，其状态为 prepared_only、executed=false，没有真实模型结果。新增6项测试全部使用 HTTP Mock 或不联网的准备命令。全量回归138项通过，保留1条现有依赖警告。A7 尚待真实调用和人工检查后继续 LangGraph。准备工具未改变数据库结构；可通过 `versions/007-stage2-a6-output-validation/` 回退本轮代码。

## A7 DeepSeek 真实验证结果（2026-11-29）

用户配置并授权使用 `https://api.deepseek.com/chat/completions`、`deepseek-flash`，本轮总预算20元人民币。已确认三个 AIOPS_LLM 用户级变量可读取，仅输出密钥是否存在。真实调用读取密钥但不将其写入报告、日志或源码。

核对了 [官方 Chat Completions 接口](https://api-docs.deepseek.com/zh-cn/api/create-chat-completion/)、[思考模式](https://api-docs.deepseek.com/zh-cn/guides/thinking_mode/)、[JSON模式](https://api-docs.deepseek.com/zh-cn/guides/json_mode/)和[价格页](https://api-docs.deepseek.com/zh-cn/quick_start/pricing/)。请求显式设置 `thinking.type=disabled`、`response_format.type=json_object`，关闭所有自动重试；首次输出上限256 Token，随后三例各512 Token。API返回的模型标识是deepseek-flash，不能据此独立确认精确权重版本。

ModelConfig 新增可选 thinking_mode 和 json_output，并支持环境变量 AIOPS_LLM_THINKING_MODE、AIOPS_LLM_JSON_OUTPUT；未显式配置时保留原来的兼容请求格式。usage 和 CallRecord 保留缓存命中/未命中的 Token。现有 estimated_cost_usd 仍保持美元语义，人民币估算单独保存在验证报告。

验证入口 `python -m app.inference.deepseek_validation --phase smoke` 只执行一次；人工检查首次结果后，`--phase cases --smoke-reviewed` 执行数据库压力、下游超时和证据不足三例。当前账本已记录四次请求，重复执行会被拒绝，不应删除账本绕过限制。真实请求发生在沙箱外，测试仍全部使用离线 Mock。

每次发请求前，按官方1M上下文向上取2^20 Token、全缓存未命中的高峰价格和对应输出上限作保守人民币预留。flash 当前高峰单价为输入缓存命中0.04、未命中2、输出8元/百万Token；周末价格减半。实际用量返回后按高峰估算更新预算账本，报告同时给出本次周末价估算。用量未知时保留全部预留并停止；预算不足、四次上限、同案例重跑和未知中断状态也会阻止新请求。预留基于查询当日官方价格与接口长度约束，并非服务商账单硬限额。

已完成4次真实生成请求、0次自动重试。输入3617 Token、输出323 Token，均取得完整usage。按本次周末价格估算共 ¥0.004909，高峰价格上界估算 ¥0.009818。账单实扣金额未查询，不将估算金额描述为精确扣费。报告目录为 `reports/a7-deepseek-20261129/`，其中 `ledger.json` 保存累计预算，四份案例JSON保存实际prompt、原始模型回答、脱敏配置、Token、延迟和引用出处，`manual-review.json`及`review.md`保存内容审查。

四例均通过响应结构与引用出处检查。smoke约707ms，数据库压力约1291ms，下游超时约842ms，证据不足约778ms。这四次短请求不能代替A9的性能与并发实验。业务观测均为手写模拟数据，下游案例额外的依赖耗时1420ms、超时12次也明确标为补充回放，不能描述成真实监控或MetricSimulator已经提供的能力。

人工审查认为三例在本次样例上符合预期。下游案例虽正确复述依赖耗时和超时次数，却仍说“无直接证据”，并引用“没有依赖明细时”的条件语句，显示对已有证据利用不足。该案例标为needs_improvement，不算诊断正确。后续图调查需区分已有观测与仍缺证据，并检查引用的条件是否适用。当前结果尚不证明动态Agent能力，也不构成正式诊断准确率。

最终全量回归144项通过，保留1条现有Starlette/httpx弃用警告。新增6项DeepSeek兼容性、缓存计数、人民币预算、四次上限、失败停止与人工检查门槛测试，全部Mock。本轮没有安装依赖、下载模型或修改数据库结构。代码回退可用008快照，已产生的真实请求记录与费用账本应保留，不能随代码回退丢弃。

## A7 下游超时单例 v2（2026-11-29）

基于只读审查新增 `app/inference/downstream_revision.py`，将“数值内容是否忠实”“覆盖了多少指标”“诊断表述是否与证据一致”“引用是否适用”分开。自动检查只验证结构化引用关系和数值，诊断文字与引用语义始终留待逐条审查，不能自动判绿。`tests/test_downstream_revision.py` 覆盖错误比例、虚构缺失证据、未知支持来源、重复事实和无依据确诊等反例。

先有10项离线测试通过，再按用户明确授权只重跑下游一例。输入证据与原案例完全一致，提示词要求 observed_facts、candidate_causes、missing_confirmation_evidence 分开，并禁止用模拟器一般能力说明否定本例补充观测。评分口径在调用前写入 `rubric-v2.json`。旧请求、原回答、旧评分和旧账本逐文件核对哈希，全部未变。

实际请求1次、重试0次，输入1097 Token、输出339 Token、耗时约1991ms。周末价估算本次 ¥0.002453，包含原四次的累计估算 ¥0.007362，高峰价格累计上界估算 ¥0.014724，仍在原20元预算内。新 `ledger-v2.json` 引用旧账本哈希和旧累计金额，不重置预算、不覆盖旧账本。新目录是单次授权记录，存在即拒绝再调用；未知失败保留全额预留，不自动重试。

原回答已复述的四个数值均正确，另一个指标未提及，分别记内容准确4/4、覆盖4/5；旧 metrics_faithful=false 保留原样，新复核说明它混合了诊断一致性问题。v2人工对照数值内容5/5正确且覆盖5/5，文字区分了已有观测与缺少完整因果链，但5个value均输出为字符串，其中包含“1500 ms”。严格JSON数值schema不接受它们，因此本次整体未通过，未强制转换后声称接口通过。v2提示词“保留原始单位”没有明确要求value为纯JSON number，确有表达歧义，本轮保留失败并停止，不追加请求。

v2仍引用“只有订单总延迟高”“没有依赖明细时”的条件句，未明确解释它在已有补充依赖观测下的适用性，引用语义继续判不足。来源与引文存在校验通过不改变这一判断。新旧人工复核、schema错误位置和费用均见 `reports/a7-downstream-revision-v2/comparison-v2.json` 与 `.md`，原始v2请求/回答单独保存。

后补3项离线断言固定拒绝字符串/布尔数值，最终全量回归157项通过，保留1条既有测试依赖警告。本轮数据库和运行依赖均未变。回退代码可用009快照；原账本和新增费用记录必须一起保留。该单例对比同时改变提示词与输出结构，不构成模型整体能力提升的证明。

## A7 v3 离线格式与引文审查

`app/inference/downstream_contract_v3.py`新增实际v3 schema与相匹配的提示词示例。value必须为JSON数字，unit独立且按字段校验：错误率ratio、耗时ms、连接数和次数count。例如`{"evidence_id":"metrics.latency_ms","value":1500,"unit":"ms"}`合法，`"value":"1500 ms"`被拒绝。生成提示词前使用DiagnosisV3验证格式示例，防止示例与schema脱节。旧v2契约和生成记录保留，当前v3提示仅离线准备，尚未接到真实调用入口。

`app/inference/downstream_offline_review.py`只读取保存的v2输出，不读取密钥、不联网、不改写历史。数值内容检查只辨认本例明确的数值表达，保留原值，绝不构建强制转换后的合格输出。结构仍使用原v2 schema判定；新v3兼容性另外报告，不用新增unit要求追溯改变旧评分。整体通过要求结构、数值内容、诊断文字和引用支持全部通过。

逐结论核对发现signals段落可以支持“订单错误率及总延迟升高时提出下游超时候选”的较窄子命题，但无法直接替代对补充依赖观测及确诊限制的论证。对“1420ms、12次进一步支持候选”和“缺完整链路限制确诊”的具体推论，现有手册没有足够明确的支撑，报告记为“缺少支持该结论的手册引用”。原回答中的limits引文没有替换，引用支持依然不通过。v3可用citation_gaps显式承认缺口，不能将承认缺口算作引用合格。

复核入口：

```powershell
.\.venv\Scripts\python.exe -B -m app.inference.downstream_offline_review --output reports/a7-downstream-offline-v3-next
```

输出目录已存在时拒绝覆盖。当前结果见`reports/a7-downstream-offline-v3/offline-review.json`和`.md`，新提示见`prepared-prompt-v3.json`。保存v2回答的内容检查为数值5/5正确，原结构5处类型错误，引用语义支持不足，整体不通过。

新增9项离线测试，全量回归166项通过，1条现有依赖警告。API调用0次、费用0元，累计账本未改变。本轮不修改数据库或运行依赖。代码回退可用010快照，全部历史请求、回答和评分仍保留。

## A7 v3.1 评分契约：观测与手册的职责

本节修正上一轮把“手册不含本次具体数值”当作支持不足的判定。旧 v2 请求、回答、评分、费用账本及旧 v3 离线报告不覆盖。新增报告位于 `reports/a7-v3-evidence-contract/`，并明确区分历史回答复核与尚未发生的 v3 真实调用。

`downstream_contract_v3.py` 的 `ConclusionV3` 按 observation、candidate、method、limitation 逐条记录结论，包含观测 ID、手册引用、缺失证据 ID 和 gaps。候选通过 candidate_index 对应候选列表。数值仍必须是 JSON number，单位独立；手册不需要提供本次回放的具体数值或阈值。

`downstream_scoring_v3.assess_v3()` 分层检查：

- 结构：使用实际 v3.1 schema，字符串数值、布尔数值、错误单位不接受，也不强制转换。
- 事实：期望数值来自当前输入，单位来自输入字段契约（ratio/ms/count）；核对 ID、数值、单位、重复与完整覆盖，不读取故障场景中心值作为答案。
- 引用关系：候选只能引用已报告且核对正确的事实；逐结论检查观测 ID、unavailable 缺失项、手册来源/service/修订号/正文/原文引文，以及事实、候选和缺失项的覆盖。
- 语义：有效来源不代表结论成立。人工逐条复核支持程度、条件适用性、因果关联缺口，并核对摘要是否遗漏或增加独立结论。人工结果绑定完整回答和输入的哈希；修改回答或证据后不能沿用旧判定。未完成复核时整体不能通过。

观测事实可以没有手册引用。排查方法须有适用手册支持；没有则记录方法依据缺口，不能仅靠承认缺口整体通过。缺少因果关联是可如实报告的诊断限制，不把任何 gaps 字段非空一律视为失败；最终仍须人工判断结论是否与证据强度一致。

两个现行手册均升级为 revision=2，删除正常/故障模拟中心值和未落实的初始观察线，保留真实检测规则对应的恢复阈值。手册描述方法，不泄露模拟场景的数值答案。历史复核通过 `frozen_retriever()` 使用保存请求中的 revision=1 正文，核对内嵌正文哈希；历史文件哈希和 Git 记录是另一层留存依据。现行语料与旧引用版本不一致仍应拒绝，不关闭版本检查。

离线复跑（必须使用新的输出目录）：

```powershell
.\.venv\Scripts\python.exe -B -m app.inference.downstream_scoring_v3 --output reports/a7-v3-evidence-contract-next
.\.venv\Scripts\python.exe -B -m app.rag.evaluate --output reports/a7-v3-evidence-contract-next/retrieval.json
.\.venv\Scripts\python.exe -B -m pytest -q -p no:cacheprovider
```

本轮固定12条检索用例的 Top-3 命中10/10、平均 Recall@3=1.0000、Top-1命中10/10、空结果正确2/2。与旧语料的 Top-1 9/10 分开保留，仅描述同一小型自编用例集，不推断通用能力提升。全量离线回归200项通过，保留1条既有依赖弃用警告。测试中的人工判定是受控夹具，不是模型实验结果；v3 尚无真实模型输出。

本轮API调用0次、费用0元，无依赖安装或数据库变更。新的 v3 提示保留原观测、只刷新检索语料；真实调用仍等待用户审查决定。将来如获准调用，必须继续累计原账本与 v2 追加账本的费用，不重置20元总预算。回退可用提交 `ebca049` 或011快照；费用记录与历史评分必须继续保留。

## A7 v3.1 单次真实验证与输出长度（2026-11-29）

用户本轮授权一次真实验证。`app/inference/downstream_validation_v3.py` 先用完整的五项事实、候选、分组结论及引文样例离线估算长度；样例只用于容量估算，不进入实际提示词，也不作为模型结果。按[官方字符估算法](https://api-docs.deepseek.com/zh-cn/quick_start/token_usage/)约627 Token，用保存的v2输出用量/字节比校准约565，取较大值乘2再加256为1510；本次设4096。没有安装或下载 tokenizer，估算不是精确计数，最终以usage为准。

Manager 新增 `max_output_tokens_limit`，默认仍为1024，显式可配置至8192；可用 `AIOPS_LLM_MAX_OUTPUT_TOKENS_LIMIT` 配置。本次验证器仅给自身4096、尝试超时60秒/总超时65秒，重试0、并发1、关闭思考并启用JSON。Worker 的默认配置和租约预算未调整。本次不是把所有请求放宽为4096，也没有进入LangGraph实现。

预检见 `reports/a7-v3-length-preflight.json`。读取原四次账本及v2追加账本并校验链条，原累计高峰上界¥0.014724；按2^20输入全部缓存未命中及4096输出预留¥2.12992，累计¥2.144644低于20元。发请求前以独占目录写入在途账本，未知用量保留全额预留。现有真实目录存在即拒绝重复执行，不得改名或删除目录绕过单次授权。

仅执行1次真实请求，finish_reason=stop；输入3090、输出1164 Token，耗时4613.21ms。实际输出超过旧1024限额，低于1510缓冲估算和4096请求限额，没有截断。`RecordingProvider` 在Manager判断截断前保留文本；若length，记录truncated_output而不当作普通schema错误，也不自动再试。response-raw.txt按模型文本UTF-8字节保存；请求JSON不含Authorization，配置不含密钥。

分层结果见 `reports/a7-v3-real-validation/`：结构通过；五项事实ID/数值/单位及覆盖通过；候选引用ID有效；四处引文的来源/原文/版本校验通过。Codex按人工评分口径逐结论复核9/10可接受，仍待用户独立审查：C2将连接数24与其他异常同时出现当作连接压力的正向依据，缺少基线/连接池证据；不能因未确诊就忽略这一推断缺口。问题不是手册没有24的阈值。引用语义3/4可接受，全局limits引文再次使用“没有依赖明细”前提，本例已有部分依赖观测，因此不适用。整体未通过，原文不修补、评分不放宽、不追加调用。

本次周末价估算¥0.007746，高峰上界估算¥0.015492；包含之前五次后，六次累计周末估算¥0.015108、高峰上界¥0.030216。价格核对日为2026-11-29，参照[官方价格页](https://api-docs.deepseek.com/zh-cn/quick_start/pricing/)；未查询实扣账单。预算没有重置。原v2请求/回答/评分和此前v3离线报告均保留。

真实调用前209项离线回归通过，新增保存响应的离线回归后210项通过，保留1条现有测试依赖弃用警告。未安装依赖、下载模型或修改数据库。回退代码可用 `9298b5c` 或012快照；已发生调用的原文及全部费用账本必须继续保留。

## A7 初始告警与调查证据隔离

`app/investigation/inputs.py`通过白名单构造InitialAlert，只包含中性事件UUID、服务、告警时间和当时可见的指标（含单位及采样时间）。不复制或改写场景标签、fixture_id、case_id、答案描述、诊断性reason，也不添加固定数值的诊断示例。历史验证构造器仅用于保留原实验/回放，新调查入口不复用它们。

`query_dependency_metrics`与`query_metric_baseline`是后续只读查询工具，继续经过原有参数、权限、时间窗和超时框架。依赖后端默认不存在即返回无数据；离线演示显式注入模拟记录。历史参考只从SQLite的告警前指定窗口计算，不按模拟场景选数；该窗口未经独立健康验证，不能直接当成正常基线。无数据为empty/no_data/items=[]，不补零或填模拟中心。

Worker保留服务端原始事件快照，但模型摘要改用InitialAlert投影和实际查询结果。初始指标限定为告警detected_at对应的记录，不倒灌事件更新后的指标或描述。Worker仍是固定工具后摘要，不是动态编排；新的initial_prompt本轮没有调用模型。

离线样例：`reports/a7-neutral-input/found.json`与`no-data.json`。两者初始输入完全相同；前者显式查询后得到依赖记录和历史统计，后者四次查询均无数据。详细泄漏位置、实现边界及复跑命令见该目录的review.md。输入不含标签不等于模型已学会诊断，也没有消除小模拟器数值模式与故障的固有相关性。

本轮新增28项离线测试，全量238项通过，保留1条现有依赖弃用警告。没有真实模型调用、依赖安装、数据库结构或运行数据库变更，累计费用账本未改变；历史真实调用结果不改判。回退可用727c70c或013快照，下一步仍等待用户验收。

## A7 最小 LangGraph 离线调查循环

本步安装并固定[LangGraph 1.2.24](https://pypi.org/project/langgraph/1.2.24/)，新增 `app/investigation/graph.py` 与 `graph_demo.py`。图包含prepare_model、plan、prepare_tool、execute_tool，通过条件边循环；统一复用Inference Manager和ToolRegistry，没有引入第二套模型客户端或工具执行器。模型决策字段经Pydantic校验，首次事件数据只有InitialAlert，查询后的证据才进入下一轮prompt。

默认5次逻辑模型尝试、4次工具执行、20秒总时限，另外限制递归和重复参数请求。prepare节点在await前记录started，保留中断时的计数；基线alert_at绑定可信事件状态，跨服务、非只读工具和篡改时间请求被拒绝。结束只记needs_review，不自动判诊断正确。LangSmith云Tracing关闭，Trace保留在本地状态中；没有checkpointer或进程恢复能力。

同一中性告警在实际LangGraph中，通过受控HTTP Mock得到两条路径：有依赖数据→查询历史参考；无依赖数据→查询手册。两者均3次Mock模型请求、2次工具查询后待人工检查，状态和所有Mock请求见 `reports/a7-minimal-langgraph/demo/`。Mock策略不是模型能力实验，响应不提供usage，不编造Token与成本数据。真实模型API调用0次，预算账本不变。

本次新增24个依赖包，未替换原有版本，pip check通过；安装预检/结果及完整测试记录在 `reports/a7-minimal-langgraph/`。`requirements-dev.lock`固定当前Windows/Python 3.13.4验证组合，复现安装可用 `python -m pip install -c requirements-dev.lock -e ".[dev]"`。全量256项通过（新增18项）；原测试依赖警告因新增httpx2后TestClient选择其兼容路径而未再出现。

离线运行：`python -B -m app.investigation.graph_demo --output reports/a7-minimal-langgraph/demo-next`；无真实执行开关，已存在目录拒绝覆盖。此015阶段尚未接Worker；没有数据库迁移。详细架构、限制、依赖回退与学习自查见该目录的review.md。代码可回退1f52733/014快照。

## A7 Worker接入调查图（Mock阶段）

新增 `Worker(graph_mode=True, model_transport=httpx.MockTransport(...))` 和 `--graph-mock`。该模式复用TaskService领取任务和Inference Manager执行真实LangGraph，先构造InitialAlert，再动态查询只读证据。默认图15秒、handler 20秒、CLI租约45秒，配置不兼容会在领取前拒绝。图模式只接受HTTP Mock，CLI不读取真实模型配置；旧默认Worker和--model-summary模式继续保留。

Graph Runtime context提供不进入prompt/JSON的进度回调和task_id。模型、工具调用前及结束时，TaskService.save_progress通过短事务校验任务状态、attempt、lease token和有效期，再保存tasks.result_json与task_steps。外部调用期间不持有写锁；运行中GET任务接口可看到partial快照，Trace前缀不能缩短或改写。新attempt清空当前result，旧attempt快照保存在steps。

任务执行succeeded只表示调查循环正常结束，结果仍needs_review、diagnosis_quality=not_evaluated、approval_granted=false，事件不关闭。错误/预算耗尽保存最终记录并failed，不自动再请求模型。取消或失去租约后不能开启下一外部调用，也不能用旧claim覆盖新状态；在途调用仍可能完成。进程中断后是租约驱动的整任务重试，未实现LangGraph checkpointer或节点级续跑。

离线演示：`python -B -m app.investigation.worker_demo --output reports/a7-worker-investigation/demo-next`，自动使用临时SQLite及进程内任务API；已有输出目录拒绝覆盖。两条演示均3次Mock请求、2次工具查询、12条steps，Task执行成功而Incident仍open。每次Mock请求可读到已落库进度，详见该目录demo与review.md。

新增20项Worker集成测试，最终全量276项通过；测试实际终止一个等待Mock的子进程，再验证快照保留和新attempt重试。没有新依赖、DDL迁移、运行数据库变更或真实模型调用，原报告和累计模型预算不变。代码可回退096fa4b/015快照，当前快照为 `versions/016-stage2-a7-worker-investigation/`；本步先供用户验收，下一步尚未开始。


## A7 结构化报告草稿与独立复核门禁（Mock阶段）

显式使用 `--graph-report-mock` 时，Worker先执行只读LangGraph调查，再通过同一Inference Manager调用一次报告生成。报告是Worker的独立阶段，Trace使用phase=diagnosis_report，没有伪装为新的LangGraph节点。旧的 `--graph-mock` 路径不增加这次调用。

`app/investigation/report.py`从本次InitialAlert和实际可用工具结果构造动态证据目录：alert:N表示初始指标，tool:N:M表示查询记录；手册保存实际返回的来源与版本。没有查询到的依赖记录不补零，历史统计保留reference标识，不作为健康证明。模型只能输出facts、逐条conclusions及summary；字符串数值、自评分或审批字段被拒绝。

评分按结构、事实数值/单位/ID、逐结论引用关系、出处及独立语义复核分开记录。语义判断不能通过字符串匹配可靠完成，必须由可信服务端提供ReportReview，绑定完整报告与证据哈希，并覆盖摘要、每条结论和每次引文。核心assess_report直接要求全部引文语义通过；零条引文不是100%正确，缺少方法依据时needs_evidence。当前只有复核数据契约与纯函数，没有用户认证、复核提交API或审批系统，模型不能给自己复核。

离线复跑使用新目录：

```powershell
.\.venv\Scripts\python.exe -B -m app.investigation.report_demo --output reports/a7-diagnosis-draft/demo-next
.\.venv\Scripts\python.exe -B -m pytest -q -p no:cacheprovider
# 仅消费指定演示数据库中的任务：
.\.venv\Scripts\python.exe -B -m app.worker --database <演示数据库路径> --once --graph-report-mock
```

实际演示有数据/无依赖数据分别5/4次HTTP Mock请求，任务均succeeded，但报告needs_review、overall_passed=false、approval_granted=false，事件保持open。Mock没有usage，Token和估算成本为null，不能计为零Token；真实API调用0次，本轮费用0元。受控3/4引文反例由核心评分函数判为整体不通过，完整支持夹具可以通过；这些人工输入是测试夹具，不是模型或独立人工的效果评分。

报告模式默认图12秒、模型总超时2秒、handler20秒、租约45秒，重试0；配置在领取任务前检查组合时限与2048输出上限。2048只是本步Mock配置，不保证未来真实回答足够，真实调用前仍须完整长度和累计预算预检。截断原文保留并标记truncated_output，不当作普通格式错误，不自动重试。HTTP错误正文和请求凭据不进入报告。

本轮新增38项测试，全量314项通过（28.69秒），真实输出与详细限制见 `reports/a7-diagnosis-draft/`。没有安装依赖、DDL迁移或运行数据库变更；原63份报告和预算账本字节不变。旧v3评分代码与历史结果仅保留用于复核，不用本轮新评分器覆盖旧分数。回退代码到1255a5a/016快照，停止Worker后保留数据库与全部历史记录；不需要数据库降级。节点级恢复、真实模型动态诊断、复核API、审批和修复仍未实现。


## A7 本机诊断复核持久化

`app/investigation/reviews.py`将ReportReview接入本机CLI。prepare导出supported=null的待填模板，操作员独立填写摘要、每条结论与每次引文的判定和理由；submit重新检查任务/事件、attempt、当前草稿与证据及手册，再在短事务中比较任务快照并追加diagnosis_reviews记录。同一review_id相同内容重试返回原收据，不同内容拒绝；更正需新ID追加，UPDATE/DELETE触发器保护普通业务写入。

新增只读 `GET /api/v1/tasks/{task_id}/reviews`，没有HTTP复核写入接口、模型工具或身份认证系统。本机OS账户及文件权限是信任边界，CLI reviewer只是匹配的身份标签。复核记录独立于原Task结果：Task.result中的原始needs_review与checks保持不变，新的复核视图单独查询，approval_granted始终false，Incident不关闭。历史判定scope只涵盖保存的报告和证据，不代表后来知识库仍适用。

```powershell
.\.venv\Scripts\python.exe -X utf8 -B -m app.investigation.reviews --database <已升级演示库路径> --task-id <任务UUID> prepare
# 将输出中的submission_template对象单独保存并独立填写，不直接提交整个prepare输出
.\.venv\Scripts\python.exe -X utf8 -B -m app.investigation.reviews --database <已升级演示库路径> --task-id <任务UUID> submit --file <已填写JSON路径> --reviewer <操作员标签>
.\.venv\Scripts\python.exe -X utf8 -B -m app.investigation.reviews --database <已升级演示库路径> --task-id <任务UUID> list
.\.venv\Scripts\python.exe -X utf8 -B -m app.investigation.review_demo --output reports/a7-review-records/demo-next
```

数据库有新增表、索引与触发器，使用原initialize_database的单事务增量建表；部署前停止写入并使用SQLite backup API备份。旧数据无需重写，重复初始化安全，失败全部回滚。代码回退63f5b81/017快照可忽略新表；需恢复旧库时先保留新数据备份、确认数据损失后再用backup API恢复，不能靠Git恢复数据库。详细升级/失败恢复办法及临时数据库验证见 `reports/a7-review-records/review.md`。本轮没有对用户运行库执行升级或恢复。

本轮新增32项离线测试，全量346项通过（32.68秒）；覆盖并发幂等、旧任务/报告拒收、事实再校验、提交竞态、追加历史、只读API、CLI、不持有长写锁、重复升级、DDL失败回滚及备份恢复。首轮345项和最终346项输出分开留存；演示prepare模板共享引用的问题已修复并新增回归，旧演示不覆盖。最终演示的两组复核是受控夹具，不是独立人工评估或真实诊断准确率结果。

没有新依赖或真实模型调用，本轮费用0元，原71份报告与费用账本保持字节不变。完整快照为018，当前仍是供审查的功能分支；未实现通知、修复审批与模拟修复，不合并main。


## A8 本地通知记录

`app/notifications.py`为新完成的结构化报告生成最小通知payload；`TaskService.finish`在同一SQLite事务内完成租约校验、任务/steps更新和通知插入。通知写入失败会回滚任务完成，重复/并发finish和过期claim不能重复记账。没有报告的原Worker模式及失败任务不生成该通知。

新增只读 `GET /api/v1/tasks/{task_id}/notifications?limit=50`，limit为1—100。通知channel=local_record、status=recorded，只表示本地记账，没有真实投递。固定标记needs_review与approval_granted=false；模型摘要是未信任文本，不执行为指令。通知只存任务关联、摘要、结果/证据绑定哈希，不能替代原报告或当前复核视图。后续复核不会覆盖生成时快照，Incident仍open。

```powershell
.\.venv\Scripts\python.exe -X utf8 -B -m app.notification_demo --output reports/a8-local-notifications/demo-next
.\.venv\Scripts\python.exe -B -m pytest -q -p no:cacheprovider
```

新增notification_records表、索引和不可更新/删除触发器，不回填旧任务通知。部署前停止写入并用SQLite backup API备份，再执行原initialize_database；重复初始化安全，迁移失败整事务回滚。旧代码661e03e/018快照可忽略新表；确需恢复旧库时，先备份当前新记录、确认数据损失，再以backup API恢复，Git不能回退数据库。本轮仅在临时库验证升级及恢复，没有升级用户运行库。详细步骤见 `reports/a8-local-notifications/review.md`。

新增26项离线测试，全量372项通过（35.88秒）；演示实际产生1条recorded通知、外部投递false、复核前后通知不变。首轮测试自身共享字典导致1失败/94通过的问题已修正，失败摘要保留。通知插入异常按既有终态存储失败路径暴露，任务完成事务回滚，没有新增自动finalize重试；租约到期后的整任务重试不是节点级恢复，也不代表未来付费模型的全局预算已解决。

没有新依赖、真实模型API调用或新费用，原82份报告及预算账本字节不变，019快照保留当前完整版本。未实现外部消息投递、审批或模拟修复，当前功能分支供用户审查，不合并main。


## A8 模拟修复审批单（不执行）

`app/approvals.py`提供本机RepairProposal/RepairDecision与ApprovalService。首版仅允许simulate_restart_service，参数只有同事件service；不接受真实重启、shell、主机或自批字段。提案要求最新匹配的诊断复核通过当前证据检查，但复核通过并不证明重启是正确动作；操作员必须独立填写具体动作理由。

审批单绑定任务/attempt、最新review、事件/证据/检测进度和知识库快照，默认有效15分钟。approve前事务外重新检查，再在短事务内校验未变化且未到期；reject可拒绝已过期单。相同幂等ID同内容重试返回原收据，不续期；不同内容冲突。每单只有一条终态决定，旧记录不可覆盖。新复核或事件状态变化使旧单stale，到期显示expired，不能只看原决定中的approve。

新增GET `/api/v1/tasks/{task_id}/repair-requests`，没有HTTP写入接口或模型工具。写入仅由可信本机CLI发起，身份标签不是认证。查询execution_available始终false；未实现执行消费、撤销、动作幂等锁或恢复验证，原Task.result、通知和Incident不修改。

```powershell
.\.venv\Scripts\python.exe -X utf8 -B -m app.approvals --database <已升级演示库> propose --file <提案JSON> --operator <本机标签>
.\.venv\Scripts\python.exe -X utf8 -B -m app.approvals --database <已升级演示库> decide --file <独立决定JSON> --operator <本机标签>
.\.venv\Scripts\python.exe -X utf8 -B -m app.approvals --database <已升级演示库> list --task-id <任务UUID>
.\.venv\Scripts\python.exe -X utf8 -B -m app.approval_demo --output reports/a8-repair-approvals/demo-next
```

新增repair_requests/repair_decisions两表及外键、索引和不可改写触发器。部署前停止写入，用SQLite backup API备份，再执行原initialize_database；旧记录不重写，重复升级安全，失败整事务回滚。代码可回退f62d001/019并保留新表；若恢复升级前库，先备份新增数据、确认数据损失，再以backup API恢复。具体步骤在 `reports/a8-repair-approvals/review.md`。本轮只在临时数据库验证，未升级运行库。

新增28项离线测试，全量400项通过（41.35秒）。实际临时Worker演示生成两张单，受控批准/拒绝后为approved/rejected，推进16分钟为expired/rejected；原任务不变、事件open、修复执行0次。所有演示复核/审批都是标明的测试夹具，不是真人授权或模型效果数据。没有真实模型调用、新费用或依赖安装，原90份报告与预算账本字节不变。020快照保留当前完整版本，功能分支等待验收，不合并main。


## A8 审批知识库发布版本修复

基于903a99b修复仅比较文件内容哈希的缺陷。SQLite的knowledge_releases使用AUTOINCREMENT追加已提交发布，包含不可改写的正文快照、哈希、发布者与UTC时间；同内容重发和回滚都生成新版本。提单保存knowledge_version，纳入请求/上下文哈希；批准在BEGIN IMMEDIATE内显式重查当前发布版本/哈希后才INSERT，发布者使用同一数据库写锁，阻断校验与落库间的发布竞态。

旧审批新增版本列为NULL，不回填不改旧决定，待批/曾批准旧单均stale；原收据仅供历史，不重新授权。首次审批前必须显式发布当前已验证手册：

```powershell
.\.venv\Scripts\python.exe -X utf8 -B -m app.rag.publications --database <已升级演示库> --operator <本机发布者>
.\.venv\Scripts\python.exe -B -m pytest -q -p no:cacheprovider tests/test_approvals.py
```

发布命令每次递增，不在校验或读请求中隐式发布。提单/批准还要求本地手册哈希匹配最新发布；全部正式发布（包括回滚）须走发布入口。RAG读取本地文件的机制未改，不把未登记的文件编辑称作发布。

新增7个回归实例，专项35项通过，全量407项通过（41.09秒）：校验后、写入前提交新版本，批准记录0条；A→B→A时哈希恢复而版本递增，旧单stale、新单可批准，已批准旧决定保留；另测提单竞态、并发发布、旧表升级与DDL失败回滚。真实输出及升级/失败恢复说明见reports/a8-knowledge-release-fence/review.md。

部署前停止审批写入并用SQLite backup API备份，再执行原initialize_database；新表和旧表新列同事务创建，失败全部回滚。旧单保持NULL失效。回退903a99b继续批准会恢复漏洞，不是安全恢复方案；任意旧备份恢复后不可重置发布账本直接开放审批。详细恢复边界见审查报告。本轮未升级运行库，无依赖安装、真实模型调用、修复执行或新费用，原97份报告/预算账本不变。完整快照021。


## A8 下一步：发布版本与批准竞态离线重放

在修复提交9bb9a43上继续增加app/knowledge_release_demo.py，不改审批生产逻辑，不接执行器。实际临时Worker生成报告和受控复核后，发布A1，提出旧单；校验后独立连接发布B2，批准在事务内被拒，立即查询决定数量0；再发布同内容A3，旧单仍stale，新单绑定3可批准。完整日志保存发布快照、哈希、原始决定输入、拒绝原因和数据库记录，可从保存的chunks独立复核语料哈希。

```powershell
.\.venv\Scripts\python.exe -X utf8 -B -m app.knowledge_release_demo --output reports/a8-knowledge-release-replay/demo-next
```

专项36项通过（9.20秒）、全量408项通过（45.11秒），真实输出见reports/a8-knowledge-release-replay/，不覆盖修复版35项/407项结果。演示全部是标明的Mock/复核/审批夹具，无真人授权、模型质量结论或修复执行；原任务不变，事件open。本步无新DDL，升级/失败恢复沿用修复报告；可回退9bb9a43保留安全修复，不回退发布账本。完整快照022，原104份报告及费用账本字节不变，无新依赖、真实模型调用或费用。


## A8 已批准模拟动作的撤销

新增RepairRevocation与ApprovalService.revoke，绑定精确request_id、原approve决定ID和请求哈希；在同一BEGIN IMMEDIATE内检查并追加repair_revocations记录。原批准、报告、通知和Task.result均不覆盖。相同撤销ID同内容/同操作员重放幂等，换内容或另一个ID重复撤销冲突；普通UPDATE/DELETE禁止。

GET任务repair-requests返回revocation_record，撤销后的effective_status固定revoked，优先于过期/失配；重放原approve收据或知识库A→B→A不会恢复它。重新授权必须另提新单，重新通过当前发布版本/上下文校验，不能恢复旧单。撤销不依赖旧知识库是否可读或审批是否过期；查询遇到知识库错误仍显示撤销历史，knowledge_files_available=false，未撤销的原批准不能显示为有效approved。

```powershell
.\.venv\Scripts\python.exe -X utf8 -B -m app.approvals --database <已升级演示库> revoke --file <含精确批准ID及请求哈希的撤销JSON> --operator <本机标签>
.\.venv\Scripts\python.exe -X utf8 -B -m app.revocation_demo --output reports/a8-approval-revocation/demo-next
.\.venv\Scripts\python.exe -B -m pytest -q -p no:cacheprovider tests/test_approvals.py
```

没有新增HTTP写入接口或模型工具，身份仍由本机OS账户与文件权限约束，不是企业认证。撤销不是取消待批单或补偿已执行操作，执行器/动作消费仍暂缓。实际临时Worker演示中旧单revoked、新单经独立批准为approved，事件open、原任务不变、执行数0；所有批准/撤销为标明的受控夹具，不是真人授权。

新增14项离线用例，最终专项50项通过（15.05秒）、全量422项通过（50.82秒），无警告。首轮49项通过附1条测试UUID变体构造的序列化警告，原输出保留；改为实际schema校验后重新专项及全量验证。记录见reports/a8-approval-revocation/。

新增表/触发器采用既有单事务初始化，旧记录不重写，重复升级与晚期失败回滚已在临时库验证；部署前停止写入并用SQLite backup API备份。旧版bb4c579不识别撤销，不能退回旧版继续授权；恢复旧备份可能丢失撤销，必须先恢复完整撤销/发布审计并复核再开放。详细失败恢复办法见该目录review.md。本轮未升级运行库，无新依赖、模型调用、费用或执行器，原114份报告与预算账本保持字节不变。完整快照023，功能分支供验收。


## A8 最小模拟执行器（CLI限定）

基于d38562e新增app/simulation.py。SimulationCommand只提供execution_id、request_id、精确批准ID与请求哈希；动作/参数从批准单读取并再次校验，仅允许同服务simulate_restart_service。事务外手册只读预检只能否决；BEGIN IMMEDIATE内依次复查approve、撤销、到期、SQLite发布版本、任务/attempt/事件/最新复核/检测上下文及已发布快照中的事实和语义复核，然后同事务写模拟效果及执行收据，无模型/网络/事务内文件读取。

simulated_repair_effects以UNIQUE(incident_id,action)防止跨审批单重复效果，simulated_restart_generation=1是本步SQLite模拟状态，不是真重启。simulation_executions分开保存执行收据。同ID重试复用收据，但仍重新验证当前授权；撤销/过期/失效后不能凭旧收据或已有结果绕过。多张有效单可留下多条收据，但同事件同动作永远只关联一份效果。效果或收据写入失败整事务回滚。

```powershell
.\.venv\Scripts\python.exe -X utf8 -B -m app.simulation --database <已升级演示库> execute --file <SimulationCommand JSON路径> --operator <本机标签>
.\.venv\Scripts\python.exe -X utf8 -B -m app.simulation_demo --output reports/a8-simulation-executor/demo-next
.\.venv\Scripts\python.exe -B -m pytest -q -p no:cacheprovider tests/test_simulation.py tests/test_approvals.py
```

执行器只由本机CLI调用，不注册Agent工具或HTTP执行接口。只读审批API原execution_available=false明确限定为http_endpoint范围，不是CLI授权结论。身份仍由本机OS与数据库权限约束，没有扩展企业认证或真实运维适配器。

新增30项执行器离线用例，最终审批/执行专项80项通过（21.72秒）、全量452项通过（60.09秒）。真实CLI演示退出码0/0/0/2：首次执行、同ID重试、另一有效单去重执行、原单撤销后拒绝重试；效果1份、收据2条，事件open、原任务/指标未变，恢复未验证。原25项、78项/450项和最终80项/452项输出分开保留。所有复核/审批为受控夹具，不是真人授权或模型效果实验。

本步新增两表/不可改写触发器，旧数据不回填；部署前停止写入并用SQLite backup API备份，原initialize_database可重复升级，DDL失败整事务回滚。回退d38562e时停用执行CLI并保留效果/收据、发布/撤销完整账本。旧备份丢失效果可能导致再次模拟，不能直接恢复旧库就开放执行；详细升级和失败恢复说明见reports/a8-simulation-executor/review.md。本轮只操作临时库，未升级运行库；原126份报告/预算账本字节不变，无新依赖、真实模型调用或费用。024快照保留当前版本，止于模拟执行，恢复验证尚未开始。


## A8 效果后的恢复验证

基于a4333ab新增RecoveryService与本机CLI。首次效果在原执行事务内保存metric_samples最大ID水位；只读取ID更大、观测时间严格晚于首次效果、同服务/原指标的持久化样本。新执行收据不刷新水位或时间。恢复计数从0开始，按UTC时间/ID排序，重复时间由原evaluate_sample忽略；每次从真实DB记录重算，不把verify调用次数算采样次数。

原规则从detector_states重建，默认错误率严格小于0.03连续两次，中间值/异常/配置的长间隔会中断。检查全部已知窗口，健康前缀后的异常不能被忽略；未来观测阻止通过，超过500个同分组水位后样本则保守返回window_limit_exceeded，不跳采。验证不生成健康样本，当前仍需实际采样请求。

达标后由IncidentService.resolve_verified_recovery再次核对证据并关闭原事件、同步检测状态和incident_evidence，与唯一recovery_records在同一写事务提交。记录绑定effect_id、服务/指标/规则、水位及实际样本ID/值/UTC时间。记录写入失败会回滚关闭和状态更新；重复/并发只写一条记录。保留原Task/审批/效果执行快照，不把观测恢复当动作因果证明。

```powershell
.\.venv\Scripts\python.exe -X utf8 -B -m app.recovery --database <已升级演示库> verify --effect-id <首次效果UUID> --operator <本机标签>
.\.venv\Scripts\python.exe -X utf8 -B -m app.recovery_demo --output reports/a8-recovery-verification/demo-next
.\.venv\Scripts\python.exe -B -m pytest -q -p no:cacheprovider tests/test_recovery.py tests/test_simulation.py tests/test_incidents.py tests/test_detector.py
```

自然process_sample恢复路径未改（与a4333ab的AST相同且原测试通过）。自然路径先关闭但仅有一次效果后采样时，独立验证仍pending；再获得足够新样本可记录already_resolved而不覆盖自然resolved_at。旧效果不能关闭新事件或倒退更晚检测。完成后重放是历史记录，current_health_claimed=false，不宣称后来仍健康。

新增24个恢复回归实例，恢复/模拟/事件/检测专项95项通过（21.13秒），全量476项通过（72.64秒）。最终实际CLI演示pending/pending/pending/verified/verified，恢复记录1条，终态resolved；旧/重复样本不在最终证据内。最终样例明确区分incident_status_before_recovery=open与incident_status=resolved，旧演示保留。样本、模型、复核、审批均明确标为合成/受控夹具，不是真实服务恢复实验。

新增recovery_records与可空效果水位列，旧数据不猜测回填：缺水位旧效果返回unverifiable_legacy_effect，不能删效果重跑来通过。部署前停止写入并以SQLite backup API备份，原initialize_database重复升级安全，晚期DDL失败新表/新列一起回滚。关闭和记录写失败一起回滚，可修复后重试。代码回退a4333ab需停用验证并保留新表/证据，数据库恢复须保留完整发布/撤销/效果/恢复审计；详细步骤在reports/a8-recovery-verification/review.md。

本轮仅操作临时库，运行库未升级，无新依赖、模型调用或费用，原145份报告及预算账本字节不变，完整快照025。A8本步结束，A9部署/性能/真实模型实验暂缓。


## A8 验收补强：同时间戳的矛盾恢复证据

基于567c578实际复现：健康值先入库、同时间异常/中间值后入库，再有一次健康值，旧恢复验证可能按普通重复忽略异常而误写verified。修复前5个反例均失败，完整输出保留在reports/a8-recovery-conflicts/before-fix-tests.txt。

独立恢复验证现在按UTC时间预分组；同一时间不同数值不选健康值、不造替代测量，而是中断连续性、清空待验证证据。后续足够的新清洁采样仍可恢复；相同数值普通重复仍只计一次。pending/verified回复带conflicts及冲突行计数，可审查被排除的真实样本ID和值。阈值、次数、max_gap、采集水位和关闭事务不放宽，原process_sample及evaluate_sample未改。

```powershell
.\.venv\Scripts\python.exe -X utf8 -B -m app.recovery_demo --conflicting-duplicate --output reports/a8-recovery-conflicts/demo-next
.\.venv\Scripts\python.exe -B -m pytest -q -p no:cacheprovider tests/test_recovery.py tests/test_simulation.py tests/test_incidents.py tests/test_detector.py
```

新增9项回归实例，联合专项104项通过（28.88秒），全量485项通过（76.44秒）。实际CLI演示pending四次后verified，再重放verified；恢复记录1条，最终证据只含冲突后的两条新清洁样本。模型/审批/监控均为明确受控合成夹具，不是真实服务或因果效果实验。

本轮无DDL或迁移，不重评/删除修复前已写的恢复记录，不重开自然关闭事件；历史重放依旧current_health_claimed=false，不能当作按新规则重验。若旧实际数据存在矛盾需另行审计。详情和复现材料见reports/a8-recovery-conflicts/review.md。完整快照026，原161份报告与预算账本字节不变；无依赖安装、模型调用、费用或运行库操作，A9继续暂缓。

## A9 第一步：本机 CPU 模型服务验证

用户已解除 A9 暂缓。本步只验证服务加载、现有 InferenceManager 的普通请求及独立 SSE 能力探针，尚未开放真实 LangGraph Worker 或完成业务诊断验收；A10 压测和 A11 对比评估尚未开始。历史 A7/A8 报告和评分保持原样。

实测物理内存 15.31 GiB、启动检查时可用 2.31 GiB，因此先用官方 Qwen2.5-0.5B-Instruct-GGUF / Q4_K_M（491,400,032 字节），而非直接加载更大模型。服务采用便携 llama.cpp b12774 Windows x64 CPU 包，绑定 127.0.0.1:18080，GPU layers=0、threads=6、context=2048、parallel=1、batch/ubatch=128。权重和运行时仅放在 Git 忽略的 .runtime，不进入提交、版本快照或审查 ZIP；固定版本、官方地址、SHA256 和许可证见 reports/a9-local-cpu-service/environment-and-artifacts.json。

先从该清单的官方地址获取 ZIP 和 GGUF，核对 SHA256 后，将 ZIP 解压到 .runtime/llama-b12774。无需安装 Python 模型库、修改 PATH、配置远程 API 或启动应用数据库。服务在独立终端启动，Ctrl+C 停止：

```powershell
.\.runtime\llama-b12774\llama-server.exe --model .runtime\qwen2.5-0.5b-instruct-q4_k_m.gguf --alias aiops-local-qwen05 --host 127.0.0.1 --port 18080 --n-gpu-layers 0 --threads 6 --threads-batch 6 --ctx-size 2048 --parallel 1 --batch-size 128 --ubatch-size 128
.\.venv\Scripts\python.exe -X utf8 -B -m app.inference.local_probe --output reports/a9-local-cpu-service/run-next
.\.venv\Scripts\python.exe -B -m pytest -q -p no:cacheprovider tests/test_local_probe.py tests/test_inference.py
```

探针必须在另一个终端运行，输出目录必须不存在，拒绝覆盖旧运行。固定本机地址、不读 AIOPS_LLM 环境变量、不带 Key、不跟随重定向、不重试。依次发送两次最大输出96 Token的请求：普通请求走 CompatibleProvider → InferenceManager，流式请求由同模块的有限 SSE 探针检查。保存实际请求正文、原始普通响应、流式原始行、finish_reason、真实 usage（缺失则 null）和时间。首次文本延迟按第一个非空 content 到达记录，不用 role 或空事件冒充。截断、超时、缺少 DONE/stop、空响应和异常协议均不能通过。普通调用 attempt/total timeout=90/95秒，流式总时限95秒；流式探针不是生产级 Manager 流式接口。

本步无数据库变更，无远程 API 调用；本地 API 费用为0，不包含电费。小模型能返回文本不代表能稳定生成工具参数或正确诊断。本机模型接入 Agent 前，仍需在下一小步协调图的总时限、Worker handler 与租约，并独立验证结构、事实和引用；当前 Worker 的 Mock 限制未改。最终真实运行和测试结果见 reports/a9-local-cpu-service/review.md。

本步实际两次本地请求成功：普通56/11 Token、491.66ms；流式56/10 Token、206.46ms，首段文本23.00ms（相同提示复用缓存，不能当冷启动基准）。服务观测峰值工作集515.91MiB，验证后已停止。最终专项45项、全量504项通过；原174份报告不变。本步只是服务能力通过，尚未评估真实Agent诊断。完整快照027，详细原文和边界见上述审查报告。

## A9 探针修正：响应别名与截断判定

基于e5dc031，本机普通请求使用LocalProbeProvider（继承CompatibleProvider）校验响应model必须严格等于请求别名；空值或不匹配返回model_alias_mismatch，Manager记录失败，原始响应仍保存。通用Provider和DeepSeek配置未改。流式每个JSON数据事件（包括最后的usage事件）都检查别名；不靠只检查第一个分块来放行整个流。

流式新增finish_reasons保存所有终止原因，首个非stop原因保持失败状态。length之后即使继续收到stop、usage及[DONE]，仍返回truncated_output，保留partial文本、Token和原始行，整体passed=false。别名校验只是核对服务自报字段，不是模型权重身份的密码学证明。

本轮仅使用HTTP Mock和临时库运行回归，没有启动本地模型或调用远程API，不重写此前真实运行和评分。完整快照028；修复前反例、测试输出及配置保留检查见reports/a9-probe-response-integrity/review.md。停在探针验收点，尚未接入真实Agent。

## A9 结束校验与一次真实本机调查

本机普通响应只有stop可成功；length继续由InferenceManager按截断拒绝并记录usage，其余结束原因由LocalProbeProvider拒绝。流式stop所在事件的正文可以接收，但后续事件再出现非空正文（包括空格）即失败；尾部usage及[DONE]仍接受，旧截断和别名检查保持生效。

Worker新增显式local_graph模式，必须使用独立的固定回环地址/模型别名、空Key、concurrency=1、retries=0。默认图仍只允许Mock，不读取或改写DeepSeek环境。实际调用经LocalProbeProvider→InferenceManager→LangGraph，使用原只读工具与持久化/租约栅栏，不开放执行器。

一次真实调查命令（先在另一个终端按下列配置启动独立服务；输出目录不能存在）：

```powershell
.\.runtime\llama-b12774\llama-server.exe --model .runtime\qwen2.5-0.5b-instruct-q4_k_m.gguf --alias aiops-local-qwen05 --host 127.0.0.1 --port 18080 --n-gpu-layers 0 --threads 6 --threads-batch 6 --ctx-size 8192 --parallel 1 --batch-size 128 --ubatch-size 128
.\.venv\Scripts\python.exe -X utf8 -B -m app.inference.local_investigation --output reports/a9-local-graph-validation/run-next
.\.venv\Scripts\python.exe -B -m pytest -q -p no:cacheprovider tests/test_local_probe.py tests/test_local_investigation.py tests/test_worker_investigation.py tests/test_investigation_graph.py tests/test_diagnosis_report.py tests/test_inference.py
```

单调用attempt/total=40/45秒，图60秒，报告最多45秒，handler110秒，lease135秒；预留5秒外围预算与25秒租约余量，无续租。图内最多3次规划、2次工具，另最多1次报告；60秒图总时限包含模型、工具和进度保存，不保证所有上限次数都执行。规划输出512 Token、报告2048，context8192。使用临时SQLite，退出后导出Trace和任务结果，再清理临时库。

本轮只跑一次真实模型调查：3次本地生成、2次工具尝试，均因历史窗口end等于alert_at被拒绝，第三次请求触及工具预算；任务failed，未进入报告阶段，没有可声称的成功诊断。模型把初始告警值称为基线及“已查询到”缺乏支持。输入/输出共4151/438 Token，API费用0，模型服务已停止；未调用远程API、未修改DeepSeek配置。最终专项151项、全量534项通过。完整证据和逐项复核见reports/a9-local-graph-validation/review.md，快照029；A9真实诊断验收仍未通过，暂缓A10。

## A9 本机历史查询：模型选范围，服务端算时间

基于68d4d0d，本机图给query_metric_baseline展示的参数仅为metric与lookback_minutes（严格整数5/10/30）。BaselineLookbackQuery拒绝时间、service、limit等额外字段；baseline_from_lookback从受信告警时间T生成[T-N分钟,T-1微秒]，固定当前服务及limit100，再通过原BaselineQuery和原SQL工具执行。通用Registry/API和非本机图仍使用原契约。Trace保留模型原始选择及实际执行窗口，重复查询检查在窗口展开后进行。

预算仍为3次规划、2次工具、最多另1次报告，attempt/total40/45秒、graph60秒、handler110秒、lease135秒。没有提高额度、续租、增加模型或更改评分。按上一节相同命令启动8192上下文本机服务后，用新的输出目录复跑：

```powershell
.\.venv\Scripts\python.exe -X utf8 -B -m app.inference.local_investigation --output reports/a9-bounded-history/run-next
.\.venv\Scripts\python.exe -B -m pytest -q -p no:cacheprovider tests/test_history_lookback.py tests/test_local_probe.py tests/test_local_investigation.py tests/test_worker_investigation.py tests/test_investigation_graph.py tests/test_diagnosis_report.py tests/test_inference.py tests/test_tools.py
```

本轮同一组中性告警观测仅真实重跑一次；新建事件/任务UUID，旧记录不覆盖。两次基线查询从原0/2成功变为本例2/2成功，分别回看10/30分钟，实际均值0.009999999999999998（约0.01）。但模型仍将查询结果表述为0.18并声称未发现数据，第三次请求触及原工具额度，任务failed，未生成诊断报告。新旧Trace、原文、原评分和独立复核在reports/a9-bounded-history/comparison及comparison.json中可逐项对照。

本次3次本地生成共输入4410、输出214 Token，API费用0；没有远程模型调用、DeepSeek配置变化或数据库结构变化。新增21项回归，专项182项、全量555项通过。快照030及详细审查报告reports/a9-bounded-history/review.md保留本轮交付；本例证明参数构造修复，不证明诊断成功或一般性能提升，A10继续暂缓。

## A9 本机规划输入：区分告警、调查证据与剩余额度

基于67e69e8，仅改变本机图的规划提示。Planning input把alert_observations和tool_evidence分开：告警事实使用alert:N，查询结果使用result:N状态编号，数值事实使用tool:N:M，手册继续使用source_id。每个结果附实际query_parameters、可获得的原始requested_parameters、状态/可用性、结果产生后的剩余额度；顶层remaining_tool_calls表示当前额度。缺少查询元数据明确标缺口，不编造。

当前额度为0时提示模型用finish在notes总结已有证据及缺口，但不自动代它finish。提示投影不改原state、工具证据、报告目录、动作Schema或执行拦截。非本机图继续使用原提示；模型、预算、Worker、Provider、历史校验及评分文件均未改变。复跑命令沿用上一节，仅将输出目录换为reports/a9-planning-evidence/run-next。

一次真实同观测重跑仍失败：第一基线查询成功，第二次模型请求加入禁止的service/tool字段，被原校验拒绝（invalid_history_parameters）。模型虽复述0.18及历史0.009999999999999998，仍混淆查询归属、把时间戳当观测值并称历史参考是健康证明。未出现finish，未达到零额度，也未生成诊断报告；不能声称本机模型或真实零额度路径通过。完整请求、规划原文、Trace、旧评分与独立复核见reports/a9-planning-evidence/review.md。

本轮新增8项回归，专项190项、全量563项通过。仅2次真实本地生成，输入3279、输出239 Token，远程调用0、API费用0，服务已停止。offline-zero-quota.json只离线渲染旧Trace，明确不证明真实模型会finish。快照031保留当前版本，原267份报告与DeepSeek配置不变，A10继续暂缓。

## A9 第二轮规划定位：冻结状态的单变量对照

本轮不改任何业务提示、工具、Worker或评分。新增独立诊断CLI app.inference.second_plan_ab，从e9c731a保存的首次基线查询成功后冻结状态，直接复用当时第二轮原始请求作对照。实验提示仅删除query_parameters内模型不可填写的service/start/end/limit/alert_at；已查动作、原始metric/lookback选择、证据服务和时态、ID、数值、状态及剩余1次额度不变。

```powershell
# 先按既有命令独立启动同一8192上下文本机模型；下面命令会各生成一次，不执行工具。
.\.venv\Scripts\python.exe -X utf8 -B -m app.inference.second_plan_ab --output reports/a9-second-plan-ab/run-next
.\.venv\Scripts\python.exe -B -m pytest -q -p no:cacheprovider tests/test_second_plan_ab.py tests/test_inference.py tests/test_history_lookback.py tests/test_planning_input.py tests/test_local_investigation.py
```

本次对照组仍生成非法service/tool参数，将历史查询结果写为0.18并编造100%；实验组参数合法，查询值正确复述为0.009999999999999998，但仍精确重复已查的10分钟查询。两组本次均未称历史参考为健康证明；实验组未明确同时比较告警值与均值，不能据此声称全面区分能力通过。只观察到参数合法性和本次查询归属改善，未证明稳定或唯一因果，重复查询未解决。

各一次、合计2次本地生成，共输入3536、输出186 Token，远程调用0、API费用0；工具执行和图续跑均0，服务已停止。专项最终68项、全量571项通过。输入差异、冻结状态、两组原始请求响应及分项复核见reports/a9-second-plan-ab/review.md。快照032保留完整版本；实验提示没有采用进主业务，A10继续暂缓。

## A9 已完成查询与仍可选动作视图

基于9ab7e6b，仅在本机规划输入增加completed_queries及available_actions。已执行查询标明原选择、结果ID、真实状态和不可重复；有限的历史查询候选在状态副本上调用现有纯_prepare_tool检查，排除原签名规则判定为重复的选择，不执行工具或应用候选返回状态。其他工具保留Schema引用和排除已查参数的约束；finish始终可选，零工具额度时只展示finish。原去重、预算、报告及评分均未改变，不自动改写模型动作。

冻结状态回归证明已查error_rate/10分钟从候选中排除，其他查询与finish可选；模型若仍重复，原规则继续返回repeated_tool_request。空/失败结果不改成成功。首次最小状态预检发现缺trace渲染问题（0次生成），补兼容及回归后进行唯一一次完整实测，首轮预检记录保留。

实测未通过：第一条原始回答意图search_runbooks，但复制了动作视图中的parameters_schema_ref/constraint，并把notes写成字符串，被原Decision结构校验拒绝；工具执行0，没有第二步，没有诊断报告。不能把冻结Mock的成功路径当作真实模型已解决重复问题。该动作呈现版本尚未通过A9真实验收。

最后专项161项、全量579项通过；仅1次真实本地生成，输入1933、输出82 Token，远程调用0、API费用0，服务已停止。原模型、配置和DeepSeek变量保持不变。快照033及完整证据见reports/a9-completed-query-planning/review.md；同案例复跑仍使用既有local_investigation CLI并选择新输出目录，A10继续暂缓。


## A9 本机规划：动作说明与回答格式分离

针对上一轮首条回答复制 parameters_schema_ref/constraint 且将 notes 写成字符串的问题，只调整本机规划输入：可选工具名称、未完成历史参数与回答格式分区，提供中性 notes 列表示例。Decision、参数校验、去重、模型和预算保持不变，原非法回答在首轮与冻结第二轮回放仍被拒绝。

本轮同案例仅运行一次：首轮结构与历史参数合法，实际查询 error_rate/5min，得到历史均值约0.01；第二轮再次选择相同查询并填入服务端字段service，被原参数校验以invalid_history_parameters拦截，未到去重判断。任务failed、事件open、无诊断；finish、诊断事实和引用均未验证，不能声称完整调查成功。

专项101项、全量583项通过。2次本机生成，输入4371/输出85 Token，远程调用0、API费用0，服务已停止；DeepSeek配置及371份旧报告保持不变。详见reports/a9-planning-response-format/review.md，完整快照034。A10继续暂缓。


## A9 DeepSeek CPU：五轮实测未通过

保留原Qwen默认，仅以独立deepseek profile运行已校验的DeepSeek-R1-Distill-Qwen-1.5B Q4_K_M。五轮均失败：前两轮首请求超时，后三轮提前finish、没有工具调用，诊断原文被原Schema拒绝；第五轮仍复制非法事实字段且将18%错误率称为low。不能声称解决动态调查或重复查询。最终专项82项、全量586项通过；这属于工程回归通过，模型验收未通过。

共8次本机请求，6次完整响应已知输入9275/输出1252 Token；另外2次超时统计未知。远程模型调用0、API费用0；模型进程峰值约1.89GiB，全部自有服务停止。原配置和410份旧报告保留，快照035～040逐轮可回溯。第5轮测试命令文件名错误及随后补跑也如实保留。详见reports/a9-deepseek-cpu/review.md；达到5轮上限停止，A10暂缓。


## A9 Qwen 0.5B 五轮迭代

本轮固定Qwen0.5B、原预算与评分，五轮均未通过完整调查验收。前四轮第二步非法或重复，第五轮第二步已选依赖查询并查到1420ms和12次超时，但第三步额度0仍请求工具，被原预算拦截，没有诊断。仅规划输入呈现改变，不自动纠正非法或重复请求。每轮专项49项、最终全量586项通过；11次本机生成，输入25557/输出535 Token，远程调用0。快照041～045保留，详情见reports/a9-qwen-five-rounds/review.md。五轮后停止，A10暂缓。


## A9 Qwen结构化生成：13轮审查

追加10轮后再按授权追加3轮（11～13），完整诊断仍未通过。生成约束与客户端复核改善了参数、预算结束、格式、结论ID及来源配对；第9轮仅谨慎转人工报告按原合同通过绑定复核，不代表定位根因。第13轮仍有重复事实、候选缺测量支持及无具体原因等失败，原评分未放宽。

最终专项75项、全量594项通过且无警告；原Windows解码警告日志也保留。13轮50次本机生成，输入133273/输出7736 Token，远程调用0、API费用0。快照046～058逐轮可回溯，详见reports/a9-qwen-structured-rounds/review.md。数值与引用字符串一致性由系统生成约束保障，不能当作模型独立推理提升；20～30案例和完整故障定位未验收，A10继续暂缓。
