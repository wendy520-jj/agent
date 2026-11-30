# A7 最小 LangGraph 调查循环（2026-11-30）

本步使用真实安装的LangGraph 1.2.24、HTTP Mock决策与现有只读工具。真实模型API调用0次、费用0元；没有接入Worker/API、没有修复动作、没有checkpoint或断点续跑，也没有将历史失败改判为诊断成功。

## 结构与学习重点

依据[官方Graph API文档](https://docs.langchain.com/oss/python/langgraph/graph-api)和[PyPI版本页](https://pypi.org/project/langgraph/1.2.24/)，使用StateGraph、START/END和条件边实现循环。核心代码在app/investigation/graph.py。

```mermaid
flowchart LR
    S([START]) --> M[prepare_model：计数和预算]
    M -->|可继续| P[plan：统一Manager调用与schema验证]
    M -->|预算用尽| E([END])
    P -->|call_tool| T[prepare_tool：权限、可信参数、重复检查]
    P -->|finish或失败| E
    T -->|允许执行| X[execute_tool：原ToolRegistry]
    T -->|拒绝或达到上限| E
    X --> M
```

两类prepare节点在await之前分别提交“已开始”的计数，避免总超时发生在模型或工具运行中时，最后稳定状态仍错误显示0次尝试。模型调用计数是图的逻辑尝试预算；例如prompt过长在Manager本地校验失败时，逻辑尝试会计数，但没有新增HTTP请求。实际Provider尝试另看trace中的CallRecord.attempts与演示model_requests。

TypedDict描述共享状态。节点返回新增列表（旧列表+新记录），采用默认覆盖语义，没有同时配置累加Reducer，避免重复累积；图串行执行节点，每次run使用独立状态。模型不能回写initial_alert，只能返回call_tool或finish决策；finish标为needs_review，不是诊断成功。

第一次prompt的事件数据仍只有中性InitialAlert；工具schema是可用能力说明，不是额外观测。之后只把已执行工具返回的结果加入evidence，无数据保持no_data。没有导入旧fixture_id、答案标签或v3固定五项事实示例。

## 实际演示

输入来自既有中性观测夹具。Mock策略只读取当前prompt和可见工具结果，不能读取found/no-data分支标识或私有答案。两个分支仅在后台观测是否可查询方面不同。

| 分支 | 工具执行顺序 | 逻辑模型调用 / 工具调用 | 结束 |
| --- | --- | --- | --- |
| found | query_dependency_metrics → query_metric_baseline | 3 / 2 | needs_review / model_finished |
| no-data | query_dependency_metrics → search_runbooks | 3 / 2 | needs_review / model_finished |

两份首次HTTP请求一致；第一次不含1420或预取手册，第二次才可能看到查到的依赖观测。no-data分支因查询无数据而改查手册，不补默认耗时或基线。实际状态、每次Mock请求和Trace见demo/found.json、demo/no-data.json；框架生成的图见demo/graph.mmd。

这证明编排能依据不同工具返回走不同路径，但Mock策略是受控代码，不证明真实模型会选择正确工具或诊断正确。Mock响应不提供usage，本报告没有虚构Token或费用测量。

## 可靠性与边界

- 默认最多5次逻辑模型尝试、4次工具执行、总时限20秒；额外配置图递归上限。要求Manager的retries=0，避免本步请求次数被内部重试隐式放大。
- 重复的规范JSON工具请求在第二次执行前停止；这只是相同参数检测，不声称能识别所有语义相同的查询。即使改变参数，也受调用次数与时限约束。
- 工具只能来自既有READ_TOOLS。未知工具或重启动作失败退出；跨服务参数被拒绝。
- 基线工具的alert_at从图中可信InitialAlert注入；模型提供不同时间则拒绝，不能伪造更晚告警时间以把故障后数据混入历史参考。该保护在新图内实施，不据此声称低层通用工具API已有事件级授权。
- 工具错误作为unavailable交给下一次规划，可改查其他工具；模型schema错误、长度截断和Provider失败明确停止，不把错误算作成功。
- 累积工具结果造成prompt超过现有16000字符上限时停止，不静默截断证据或发出超长请求。本步未实现证据压缩。
- 总时限中断时保留最后已提交状态与started计数，并标注用量可能不完整；外部取消不被吞掉。只读SQLite线程仍可能在协程取消后运行至返回，不包含写入或修复动作。
- 显式禁用LangSmith云Tracing；只保存本地状态Trace。安装了checkpoint相关传递依赖不代表启用了持久化，本图没有checkpointer，进程中断不能恢复本图状态。

## 测试和依赖

定向18项通过，全量256项通过，完整输出在offline-tests.txt。覆盖两条实际图路径、初始不泄漏、状态累积、请求计数、重复/预算停止、只读权限、服务和告警时间篡改、模型错误、工具失败后换路、总时限、prompt增长和关闭云Tracing。

LangGraph直接依赖固定为1.2.24。安装前dry-run显示新增24个包；实际新增24个，原有包版本未替换。dependency-plan.json、dependency-installed.json和dependency-install.txt分别记录预检、前后清单和安装输出；pip check通过。requirements-dev.lock记录本次Windows/Python 3.13.4的验证版本组合，不声称已跨平台验证。

原Starlette/httpx弃用警告本次未出现：LangGraph传递依赖新增httpx2，而现有Starlette TestClient优先导入httpx2；没有升级Starlette或删除警告设置来制造通过。

复现：

```powershell
# 新环境需要安装；已有本次环境不必重复安装。
.\.venv\Scripts\python.exe -m pip install -c requirements-dev.lock -e ".[dev]"
.\.venv\Scripts\python.exe -B -m app.investigation.graph_demo --output reports/a7-minimal-langgraph/demo-next
.\.venv\Scripts\python.exe -B -m pytest -q -p no:cacheprovider
```

演示CLI始终使用Mock，不读取真实endpoint或密钥，没有--execute选项；输出目录存在即拒绝覆盖。没有数据库schema、运行数据库或模型预算账本变更；旧报告完整性见historical-integrity.json。

## 回退与验收停点

代码可回退到1f52733或014快照，保留全部已有真实请求及费用记录。若需恢复安装前的虚拟环境，先切换旧代码，再按dependency-installed.json/new_packages精确卸载本轮新增的24个包，并执行pip check和旧版测试；不要移除安装前清单中的包。现有版本均未升级，无需数据库迁移。

当前尚未接TaskService、Worker租约、SQLite图状态保存、人工审批或真实模型决策。下一小步应在用户验收后明确选择；不能把本轮称为完整Agent交付。

学习自查：为什么compile不等于执行？为什么prepare节点要在await前写状态？为什么needs_review不等于诊断成功？可分别对照构图代码、超时测试与状态字段核查。
