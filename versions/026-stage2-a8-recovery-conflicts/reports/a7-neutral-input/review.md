# A7 调查输入去答案泄漏：离线小步审查

初始告警是告警当时已可见的业务观测，不包含故障生成标签或调查答案。调查证据是在之后显式执行工具查询才返回的信息；没有查询不能使用，查询为空也不能补默认值。业务时间与信息可见性不同：记录可以发生在告警时间附近，但依赖侧信息仍必须经调查工具获得。

本轮API调用0次、费用0元，没有实现或安装LangGraph。此前v3.1真实回答及其失败判定均保留，不把历史结果改判为诊断成功。

## 源码审查结果

| 位置 | 发现 | 本步处理 |
| --- | --- | --- |
| app/inference/smoke.py:20 | fixture_id含insufficient-evidence；固定检索语句含下游超时，预先给入手册与unavailable | 保留历史验证代码，不复用作新调查初始输入 |
| app/inference/deepseek_validation.py:71 | fixture_id由场景名组成并进入prompt；部分检索按场景选路；补充依赖记录一次性给入 | 历史脚本与原报告不改，新入口不导入这些案例构造器 |
| app/inference/downstream_contract_v3.py:62 | 格式示例直接从METRIC_VALUES写入五项固定数值，包括调查应获取的依赖观测 | 不将此历史诊断契约用于新调查初始prompt，新prompt没有固定数值答案示例 |
| app/inference/downstream_validation_v3.py:84 | 请求复用旧的准备prompt，仍带上述提示 | 保留唯一一次真实请求及原失败判定，不再执行 |
| app/main.py:85 | 模拟控制/指标调试接口保留scenario_id | 保留模拟与评分用途；不能把此调试响应整体作为模型输入 |
| app/tools/investigation.py:139 | query_metrics的SQL只选实际指标字段，已不返回scenario_id | 保留白名单查询方式 |
| app/worker.py:84、111 | 原模型摘要直接序列化incident，其中的rule_id、reason等自由字段可能夹带诊断提示 | 现在单独构造InitialAlert；原始事件快照只留服务端，不进入模型prompt |
| app/api/infrastructure.py 的 summarize() | 低层调试接口允许调用者直接提供prompt | 不是去泄漏入口；新的告警流程必须经过InitialAlert构造器，不能宣称任意调用者文本都已被净化 |
| 运维手册的标题、source_id、正文 | 会提到故障类别，但用于排查方法，不是本例故障标签 | 不预塞进初始告警；只在search_runbooks实际执行后作为方法材料返回，不把标题等同于根因 |

## 新的输入边界

`app/investigation/inputs.py` 的 InitialAlert 只含event_id（UUID）、service、alert_at、metrics。指标只允许现有五类告警指标，并校验数值、单位、时间及重复。事件UUID不由场景字符串重命名或派生。构造器显式读取service/metric/value/observed_at，不复制fixture_id、scenario_id、case_id、场景名、reason、description或expected_diagnosis，也不把它们改写进描述。

Worker从detected_at对应的指标行构造原始告警；如果该时刻没有存档，只能使用同一时刻的检测观测。后续事件更新的最新证据不能倒灌进初始告警；无法还原时保留空指标列表，不用模拟器中心值填空。原incident对象仍供服务端记录，后续模型摘要只使用白名单投影和实际工具结果。

**实现边界：**新initial_prompt()本轮仅离线准备，没有接模型或动态编排。已有Worker继续固定调用指标和手册工具后生成摘要，其summary_prompt()是工具执行后的输入，不是“模型先决定调用什么”的初始回合。本轮没有增加模型调用，也没有把该兼容流程包装成LangGraph Agent。

## 工具查询与无数据

- query_dependency_metrics：校验UUID记录编号、服务、时间窗、指标、数值、单位、来源枚举及重复记录；含额外诊断字段或场景化来源的后端输出会被拒绝。当前无真实依赖采集适配器，默认返回空数据；离线“查到”分支显式注入手写模拟观测后端。
- query_metric_baseline：只读已有metric_samples，根据服务、指标和告警之前的指定时间窗计算统计量，不按scenario_id筛选，也不使用模拟器正常中心。请求必须满足end < alert_at；这里的alert_at由当前流程调用者传入，未来动态图仍需从可信事件状态提供此参数。返回historical_reference_not_verified_healthy，不能把普通历史窗口直接称为已验证正常基线。
- tool_evidence()将成功、有空结果、工具错误分别表示为available、no_data、unavailable。无数据返回items=[]；显式观测为0时仍是available，不混淆零值与缺失。

## 两份实际生成的脱敏样例

found.json与no-data.json使用完全相同的中性初始输入：事件11111111-1111-4111-8111-111111111111、服务orders、告警时间2026-11-29T00:00:00Z；可见错误率0.18 ratio、总延迟1500 ms、连接数24 count，均附采样时间。

- found.json：明确执行一次依赖查询及三次历史查询后，新增1420 ms、超时12次；历史参考均值分别约0.01 ratio、90 ms、24 count，每项2个样本。记录是手写测试观测，不是生产数据；统计量保留浮点运算原值。
- no-data.json：相同的四个查询返回empty/no_data/items=[]，没有从告警指标或场景标签推导依赖耗时、次数或历史均值。

两份样例都区分model_initial与after_tool_queries，没有模型回答或诊断评分。样例字段是数据可见性的演示，不是新一轮诊断成功实验。

## 真实离线验证

定向回归76项通过。新增28个参数化测试，全量238项通过，保留1条既有Starlette/httpx弃用警告；完整输出见offline-tests.txt。

覆盖：更换私有答案标签后初始prompt完全不变；自由描述不转发；标签化事件编号、未来/跨服务/重复初始指标被拒绝；后端输出夹带标签、错误单位、字符串数值、越界时间与重复记录被拒绝；查到/查不到；0值与无数据区分；历史查询服务/指标/时间过滤与故障标签无关；Worker在HTTP Mock下不转发原始事件描述，且不把更新后的指标冒充最初告警。

复跑：

```powershell
.\.venv\Scripts\python.exe -B -m app.investigation.offline_examples --output reports/a7-neutral-input-next
.\.venv\Scripts\python.exe -B -m pytest -q -p no:cacheprovider
```

生成器只使用自动清理的临时SQLite，输出目录存在即拒绝覆盖；未修改项目运行数据库、数据库结构或依赖。历史报告完整性见historical-integrity.json。回退可用727c70c或013快照，全部真实请求和预算账本须继续保留。

仍未做新的盲测模型实验；数值与根因在小模拟器中的固有相关性也没有被消除。当前仅验证输入和工具边界，不声称诊断质量提升。
