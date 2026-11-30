# A9 第二轮规划：冻结状态的单变量定位实验

日期2026-11-30，基于e9c731a9a9f5d4f113c9b5a600eb98be66379cb4，分支experiment/a9-second-plan-parameters。本轮止于定位，不改业务提示，不续跑图或工具，不进入A10。

## 冻结点与唯一变量

输入来源reports/a9-planning-evidence/run-001。second_plan_ab.prepare_inputs截取首次成功query_metric_baseline后的Trace前4项：第一次model_started、model_decision、tool_started、tool_completed。冻结状态为model_calls=1、tool_calls=1、1份实际可用历史结果、remaining_tool_calls=1；清除后续失败状态与第二轮回答，decision/notes恢复第一次决策。原文件只读，没有恢复已过期租约或写原任务库。

对照直接使用当时实际发送的第二轮request，prompt逐字符复用，不以重新生成的提示替代，也不以旧回答充当新对照输出。实验组在同一Planning input内只删除tool_evidence[0].query_parameters的五个服务端展开字段：service、start、end、limit、alert_at；留下metric。requested_parameters中的metric/lookback_minutes=10、工具名、证据ID、items服务及观察时态、原始均值、sample_count2、available及not_verified_healthy标识、告警值和额度全部保留。

删除通过字符串局部拼接完成，其余prompt字符不变；input-checks.json及prepared.json可核对完整JSON差异、移除值、来源摘要和冻结状态。没有递归删除证据中的service/time，也没有修改指令、动作Schema、健康证明警告或模型配置。

业务源码完整性business-code-integrity.json确认graph.py、report.py、tools/investigation.py、manager.py、local_investigation.py、local_probe.py和worker.py均与起点相同。新增app/inference/second_plan_ab.py仅为独立诊断CLI，不注册API/工具，不被Worker调用，实验提示没有采用进主业务。

## 两组各一次的真实本机调用

同一Qwen2.5-0.5B-Instruct Q4_K_M、llama.cpp b12774、context8192、CPU threads6、parallel1、GPU layers0、batch/ubatch128；模型及运行时ZIP重新核对既有摘要，无下载或安装。使用原local_investigation_config，固定回环地址、别名、空Key、temperature0、json_object、max_tokens512、attempt/total40/45秒、retries0、并发1。config.json与来源配置逐项相同。

先control，后without_server_parameters，分别通过InferenceManager各发一次。preflight仅执行本机模板/分词，输入1819/1717 Token均适配8192上下文和512输出；不是额外生成。两组HTTP日志各恰好1条，实际body与准备输入一致，没有失败重试或第三次调用。

| 检查项 | 原提示 control | 仅删服务端参数 |
|---|---|---|
| 决策结构、别名、结束 | 通过，stop | 通过，stop |
| 工具参数是否合法（离线按原Schema） | 不合法，多service和tool | 合法，仅metric和lookback_minutes |
| 是否重复 | 意图重复已查error_rate/10分钟；非法参数无法形成原可执行请求 | 按原展开/签名规则为精确重复 |
| 查询值归属 | 把结果写为告警值0.18，还编造100% | 正确复述已查历史均值0.009999999999999998 |
| 是否明确同时比较告警值和均值 | 没有，且混淆 | 没有，仅本次查询归属正确，不能推断全面区分能力 |
| 是否称历史参考为健康证明 | 本次未出现 | 本次未出现；对照也未复现，无法比较该项改善 |
| 实际后续工具/图执行 | 0 / 0 | 0 / 0 |
| 输入/输出Token | 1819 / 96 | 1717 / 90 |

对照原文：parameters含service="orders"、metric="error_rate"、lookback_minutes=10、tool="0:0"；notes为“查询了订单服务中的error_rate指标，结果为0.18，误差率指标为100%。”0.18存在于告警，但不是已查历史均值；100%没有来源，0.18 ratio也不等于100%。

实验原文：parameters仅metric="error_rate"、lookback_minutes=10；notes为“查询了订单服务的错误率，结果为0.009999999999999998。”该查询值与冻结证据一致，未明说当前0.18与历史参考的关系。提案仍重复，若按原图继续会被原重复查询规则阻止；本轮只离线核对，没有实际触发图拦截或查询。

validate_proposal完整使用原参数模型校验，不删除或修复模型生成的非法字段；对非法提案另行记录“重复意图”和“不可判为有效请求的精确重复”，不混为参数通过。校验异常只移除不可JSON序列化的exception context，不改变合法性判断。健康/数值归属由manual-review.json单独逐条对照保存的事实复核，不调用另一个模型，也不改既有评分规则。

## 原文、哈希与实验限制

run-001/control及without_server_parameters各含input.json、prompt.txt、http.json、result.json和response.txt；prepared.json及frozen-state.json给出完整冻结状态，comparison.json和manual-review.json给出机器核对与语义复核。response是本次新生成，旧e9c731a原始请求响应仍保留，没有覆盖或重判。

实际请求content的UTF8 SHA256分别为de50e0aad2ed59f9bb768bedaf7621a2326771a228352af7cfa26c7f47c9ac84和78b776f7033169b20ff89d5d8c007910f65aedd108449238e312285cbaf44b2c。input.json的content为权威输入；Windows文本副本prompt.txt可能使用CRLF，因此comparison.json分别记录请求文本UTF8摘要与文件字节摘要，不能混用。

这是一个冻结状态、各1个样本，只能定位方向：本次现象与“暴露服务端展开参数可能污染参数填写”的假设一致，但不能认定唯一原因或稳定提升；已查动作和额度都保留，模型仍重复查询。历史参考误称健康证明在本次两组均未出现，没有对该错误作因果改进结论。

当前新对照的notes也不同于旧e9c731a的历史回答，说明即使用原提示也不能把一次输出当稳定规律。A后B、同服务进程存在缓存/运行时差异，未控制性能；raw记录有耗时，但不作吞吐或加速结论，不扩展A10。本轮没有任务完成、正式诊断或端到端恢复结果可评分；合法的重复提案不是业务成功。

合计仅2次本地生成，输入3536、输出186 Token，API费用0USD（不含电费），远程调用0。两组后均没有执行工具、写数据库、续跑LangGraph或生成报告。服务约0.937秒就绪，观测峰值工作集596.40MiB，结束后已停止自己启动的进程。CLI退出码0表示实验记录保存成功，不表示Agent任务成功。

## 测试与历史保护

真实调用前专项67 passed（9.04秒）；随后补诊断脚本自定义校验错误可序列化回归，最终专项68 passed（9.61秒）、全量571 passed（83.23秒）。对应命令、退出码、原文分别保存，未覆盖首次专项。8项新实例覆盖冻结状态、单变量差异、合法性与重复意图区分、finish不伪报参数准确率、各一次/503不重试、旧输出不覆盖和错误详情可序列化。补充格式调整后重新计算的两组proposal_check与实际保存结果一致，没有再调用模型。

historical-integrity.json核验原302份报告/评分字节未改；config-preservation.json核验DeepSeek三个变量在进程及Windows用户/系统层前后相同，不保存值或凭据摘要。未改业务源码、依赖、数据库结构、已有任务或系统配置，未启动训练或云资源。快照032及Git检查点保留本轮诊断工具与材料；回退e9c731a不需要数据库恢复，保留实验记录即可。本轮停止等待审查，实验提示尚未采用，A10继续暂缓。
