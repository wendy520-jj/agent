# A7 DeepSeek 真实接口验证与人工审查

查询日期为2026-11-29。模型请求与返回标识均为 `deepseek-flash`。业务观测是手工模拟回放，模型响应来自真实远程接口。

真实生成请求4次，自动重试0次。输入3617 Token，输出323 Token。
按官方周末费率估算 ¥0.004909，高峰价上界估算 ¥0.009818，预算 ¥20。账单实扣金额未知。

| 案例 | 输入/输出 Token | 耗时 ms | 周末费用估算 CNY | 技术检查 | 内容审查 |
| --- | --- | --- | --- | --- | --- |
| smoke | 526/72 | 707.45 | 0.000814 | 通过 | acceptable_on_this_fixture |
| database-pressure | 1021/82 | 1290.77 | 0.001349 | 通过 | acceptable_on_this_fixture |
| downstream-timeout | 1057/91 | 842.04 | 0.001421 | 通过 | needs_improvement |
| insufficient-evidence | 1013/78 | 777.94 | 0.001325 | 通过 | acceptable_on_this_fixture |

## 内容问题

观察正确复述依赖耗时1420ms和超时12次，但缺失证据列表又说无直接证据，与已给观测不一致。引用没有依赖明细时不能确诊的条件语句，未说明当前已有部分依赖明细。应区分已有直接观测与仍缺完整调用链，而非一概说无直接证据。

四例来源出处均有效，但出处有效不等于引用在语义上支持结论。三例在本次小样本审查中符合预期，一例需要改进；这不是正式诊断准确率。

## 复现与预算

每例JSON保存完整prompt、模拟证据、检索来源、模型原始回答、脱敏配置、Token和耗时。ledger.json保存调用前预算预留与调用后保守估算。
重跑会产生新费用，本轮计划的四次请求已完成，脚本拒绝隐式重跑。剩余预算不会自动触发更多请求。中断后处于in_flight的调用也拒绝自动继续，避免重复计费。
后续真实调用仍须计入同一个20元授权范围并保留累计账本；本报告没有授权额外调用次数。

[DeepSeek 官方价格](https://api-docs.deepseek.com/zh-cn/quick_start/pricing/)；[思考模式](https://api-docs.deepseek.com/zh-cn/guides/thinking_mode/)；[JSON模式](https://api-docs.deepseek.com/zh-cn/guides/json_mode/)。
