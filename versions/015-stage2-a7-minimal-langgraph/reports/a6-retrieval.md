# A6 实际检索评估

语料摘要 `16f9052763c5349b09cecd4ee6cff7d73a1218a5eb4e9534a8e57353fd55c7cb`。
共 7 段，10 条有相关段落查询，2 条空结果查询。
Top-3 命中 10/10，平均 Recall@3=1.0000；空结果正确 2/2。

Top-1 命中 9/10。

| ID | 查询 | 预期段落 | 实际 Top-3 | 失败原因 |
| --- | --- | --- | --- | --- |
| q01 | 数据库连接数 db_connections 升高 | orders-database#signals | orders-database#checks, orders-database#signals, orders-downstream#signals | — |
| q02 | 连接池检查顺序 | orders-database#checks | orders-database#checks, orders-database#signals, orders-downstream#actions | — |
| q03 | 数据库模拟修复审批 | orders-database#actions | orders-database#actions, orders-downstream#actions, orders-database#signals | — |
| q04 | 下游超时的错误率和延迟信号 | orders-downstream#signals | orders-downstream#signals, orders-downstream#limits, orders-downstream#checks | — |
| q05 | trace_id dependency span 调用链 | orders-downstream#checks | orders-downstream#checks | — |
| q06 | 下游修复后恢复验证旧采样 | orders-downstream#actions | orders-downstream#actions, orders-database#actions, orders-downstream#signals | — |
| q07 | 只有订单总延迟高，没有依赖明细能确认原因吗 | orders-downstream#limits | orders-downstream#limits, orders-downstream#checks, orders-downstream#signals | — |
| q08 | 数据库连接数正常应该继续检查什么 | orders-database#checks | orders-database#checks, orders-database#signals, orders-database#actions | — |
| q09 | connection pool 压力 | orders-database#signals | orders-database#signals, orders-downstream#limits, orders-downstream#signals | — |
| q10 | 远端调用拖慢订单 | orders-downstream#checks | orders-downstream#checks, orders-downstream#signals, orders-database#signals | — |
| q11 | 数据库连接池 | 空 | 空 | — |
| q12 | 火星许可证ZXY987 | 空 | 空 | — |

本报告使用自编模拟业务文档及人工标注查询，结果仅描述该小样本。
模型最终引用是否支持诊断结论仍需单独评估；本报告没有执行真实模型推理。
