# 第122版 混合组同案例复核

2026-12-14。基线 e5238b8，运行提交 6bade3a。只运行 R1、R2 混合组，第120版动态和固定结果原样读取。未修改业务逻辑、提示、评分和历史记录。每例两次真实 deepseek-flash 调用，一次规划、一次成稿，无修订、无重跑。临时 SQLite 模拟业务数据，调查图与报告真实运行，未测 Worker 租约。

|两例合计|调用|输入|输出|高峰未命中估算元|依赖状态覆盖|最终结构通过|
|---|---:|---:|---:|---:|---:|---:|
|历史动态|9|20051|3932|0.071558|0/2|2/2，含一次修订|
|历史固定|2|5980|1606|0.024808|2/2|2/2|
|本轮混合|4|10083|2044|0.036518|2/2|2/2|

累计预留 0.252986 元。估算按百万输入2元、输出8元，非实际账单。计价 https://api-docs.deepseek.com/zh-cn/quick_start/pricing/ 。仅为已调试模板的探索性对照，模型别名不保证后端版本一致。历史动态没有遇到依赖故障，不能比较其故障处理能力。

## 逐项复核

证据目录为 evaluations/hybrid_v1/live 下 R1-hybrid 和 R2-hybrid。paid-calls.json 的第一个回答为规划，第二个为报告。result.json 的 graph_state.trace 记录来源，catalogue.quote_options 提供下列引文短码对应原文。两例均由程序先读依赖、检索手册，模型剩一次额度选择 finish。没有模型补查，程序交接保留独立标识。以下为独立审阅，不回写 pending_review，不授予审批。

### R1

- 依赖耗时 115→420 ms、超时 1→5，两个时间点支持相对上升。告警 0.09、480 ms、26 没有查询历史。没有把错误率上升写作已观测事实。
- method-align-dependency 的 477b 和 method-fill-gaps 的 012e 支持同窗、同请求核对及缺口登记。5e8d、83df 支持一般规则。下游超时与数据库压力均作为候选。尚缺验证订单错误率升高这一规则前提，不能依据一般规则认定候选条件全部成立。
- 接手角色与链路核查具体。但首项交接把连接池配置列在 query_metric_baseline、query_metrics 的取证目标中。两工具只提供指标，配置需另查。结论为相对比较有据，交接工具边界不清，暂不认定完整通过。

### R2

- 依赖查询实际 tool_failed，正确报告失败。规划 notes 明确“缺少可比基线，不能确认异常幅度或根因”。成稿 cand-db-pressure 和 cand-downstream-timeout 均写“同时偏高”。0.15、590 ms、31 是单点，没有可用阈值或对照。即便根因写作待验证，偏高仍是无依据事实断言。
- 477b、9bf9 支持时间及链路核对，83e3、012e 支持连接数对照与缺口登记。83df、b630 和 5e8d、08ca 支持规则原文，不能证明现场满足该规则。事实与候选依据未通过。
- 交由订单服务值班工程师补证合理。重试 query_dependency_metrics 只能取得依赖耗时和超时次数，不能直接取得服务状态。工具范围见 app/tools/investigation.py 的 MetricQuery、BaselineQuery 与依赖观测模型。未改写原回答。

## 验证

仓库根目录运行 python versions/122-a11-hybrid-pair/verify.py，核对六项原始告警、报告原文、调用与成本，并核对新组动作来源及预算。专项回归 python -m pytest -q -p no:cacheprovider tests/test_evidence_worker.py tests/test_a11_readiness.py tests/test_a11_independent.py，34 passed in 8.63s。未复跑全量。下一步建议保留三模式与失败样例，演示时分开展示程序取证和待审草稿，不以两例推断诊断成功率。
