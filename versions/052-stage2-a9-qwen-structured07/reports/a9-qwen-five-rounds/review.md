# Qwen 0.5B 五轮本机迭代

起点528b18c（DeepSeek五轮已保留），分支fix/a9-qwen-history-contract。用户明确要求本轮Qwen迭代5次，已完成，无第6轮，A10暂缓。没有下载、远程模型调用或API费用。

## 结果与修改

1. 第一轮仅提示历史查询parameters只允许metric/lookback_minutes，server字段不可抄入；首查error_rate/5min成功，第二步仍填写service且重复，被invalid_history_parameters拒绝。
2. 第二轮只将模型可见的历史query_parameters投影为原requested_parameters，完整展开参数保留原Trace，不修改状态、证据数值或执行参数；第二步不再填写service，但仍重复相同查询，被repeated_tool_request拒绝。
3. 第三轮末尾列出已完成组合并提醒不可再查；仍重复。notes混淆查询结果与告警值，没有诊断可评。
4. 第四轮改为正向列出尚未尝试的工具及缺口，不假定有数据；仍重复，notes照抄提示片段。无诊断。
5. 第五轮用指标到剩余回看分钟数的紧凑映射呈现未完成选项，仍可选其他工具或finish。首查error_rate/5min后，第二步真实选择query_dependency_metrics，在告警时刻做允许的点查询，查到dependency_latency_ms=1420ms、dependency_timeout_count=12count。第三步额度0仍选择历史查询，被tool_budget_exhausted拒绝，未进入重复判断。没有诊断原文。

第五轮证明本次第二步选到了不同工具且获得证据，不证明整体重复选择和结束条件问题已经解决。未自动改写请求、未强制finish、未放宽预算或将失败改判成功。三步原始回答/实际请求/Trace见round-05，未到达的报告结构、事实、引用及诊断语义均标为未验证。

## 校验与资源

模型固定现有Qwen2.5-0.5B-Instruct Q4_K_M，SHA256 74a4da8c9fdbcd15bd1f6d01d621410d31c6fc00986f5eb687824e7b93d7a9db；沿用llama.cpp b12774，CPU6线程、8192上下文、并发1。40秒调用/45秒Manager/60秒图/110秒handler/135秒租约；512规划输出、2048报告输出、最多3规划/2工具，零重试。新脚本显式qwen profile，未调用DeepSeek模型或远程API。

唯一业务修改为graph.py的_local_planning_input呈现，原Decision、参数校验、去重、工具执行、Manager、Worker、报告评分不变，AST/文件对比见preservation.json。518份历史报告字节不变，原DeepSeek五轮不重判。每轮真实请求/响应、机械复核、Trace和失败原因均保留。

每轮运行前专项49项通过；最后全量586项通过，82.29秒，命令/退出码/完整输出见full-tests.json/txt。测试通过不是模型诊断通过。全部11次本机生成完整返回，输入25557、输出535 Token，远程模型请求0，API费用0。模型工作集峰值约597.49MiB，不代表全机内存。

## 版本、限制与建议

041/b1f0efc、042/c6df2ce、043/69acaaa、044/921c503分别保存前四轮；045保存第五轮、最终测试和报告，每轮已推送。起点528b18c及更早45f0722均保留。无DDL或迁移，临时测试库不影响已有数据；回滚从任一检查点新建分支，不删除历史。

本轮只有同一合成告警的有限实验；事件/任务UUID每轮新建，观测数据相同。未做统计显著性或泛化结论。Qwen0.5B可作为轻量工程验证基线，但本轮未满足自主调查和诊断验收，不宜只继续堆叠提示宣称能力达标。后续若继续，应另行审查结束约束/结构化生成或更适合工具调用的模型，不自动扩大此次范围或下载新模型。

离线复现：.venv\Scripts\python.exe -B -m pytest -q -p no:cacheprovider。真实复跑会拒绝覆盖已有轮次；本次授权已完成，不执行第6轮。
