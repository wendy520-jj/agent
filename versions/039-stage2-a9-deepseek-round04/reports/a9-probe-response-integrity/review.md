# A9 本机探针响应完整性修正

日期：2026-11-30。起点e5dc031cf9ec199cc6b08932757d0baeac2091da，修复分支fix/a9-probe-response-integrity。范围仅为本机探针验收，不接入真实Agent。

## 两处误报及修复

1. app/inference/local_probe.py / LocalProbeProvider.complete：普通响应的provider_model必须严格等于config.model；不匹配或缺失返回model_alias_mismatch。检查发生在探针专用适配层、Manager接收结果之前，因此调用账本和ordinary状态都为failed，整体passed=false；保留raw_response及raw_output供审查。此类拒绝的usage_complete=false，原始响应中的usage仍可审查，不将未接受的响应伪装为完整统计。没有修改通用CompatibleProvider、InferenceManager或任何DeepSeek参数。
2. 同文件stream_probe：每个JSON数据事件都校验model，包括后续文本和末尾usage事件；不匹配或空值立即失败，已接收原始行保留。不只检查首块。finish_reasons记录所有结束原因；首个非stop原因不能被后续stop覆盖。出现length则返回truncated_output，即使后续stop、usage和[DONE]齐全，也保留失败及partial文本、原始行和可用Token统计。

别名检查校验服务自报字段是否符合预期，不等于证明实际权重身份。流式检查仍是有限本机能力探针，不是新增生产级流式服务。

## 两个新增回归测试

- tests/test_local_probe.py / test_response_model_alias_must_match：2种返回值（不同别名、null）×3处位置（普通响应、流式后续文本、流式末尾usage）=6个实例。验证具体error_code、子结果失败、整体未通过、原始响应/行可审查；普通调用账本必须failed。传输只用Mock且断言无Authorization、目标为回环地址。
- test_stream_length_cannot_be_overwritten_by_later_stop：构造length→stop→usage→[DONE]，验证整体失败、truncated_output、finish_reason=length、完整finish_reasons=[length,stop]、partial文本、96输出Token及DONE都保留，原始行也确实包含后续stop。

既有SSE成功夹具补齐真实协议的model字段；普通截断夹具也补别名，以继续验证原来的截断路径，而不提前被身份检查拦截。未删除既有断言或放宽成功标准。

## 真实测试结果

修复前只增加测试，7个实例均失败，直接复现误报；before-fix-tests.txt/.json保存完整原文、命令、退出码与运行时间。修复后：

- 专项：52 passed in 6.14s，退出码0；targeted-tests.txt/.json。
- 全量：511 passed in 85.79s，退出码0；full-tests.txt/.json。

复跑命令：

```powershell
.\.venv\Scripts\python.exe -B -m pytest -q -p no:cacheprovider tests/test_local_probe.py tests/test_inference.py
.\.venv\Scripts\python.exe -B -m pytest -q -p no:cacheprovider
```

本轮全部模型请求为HTTP Mock，数据库测试用既有临时库机制，没有启动本机模型、调用远程API、下载或安装依赖。费用0。没有生成新的真实推理或业务诊断结论。

## 配置、历史和回退

config-preservation.json：AIOPS_LLM_ENDPOINT、AIOPS_LLM_MODEL、AIOPS_LLM_API_KEY的进程/Windows用户/系统配置前后相同，比较摘要只在内存保留；报告不含值或摘要。没有修改环境变量、配置文件或系统设置。

historical-integrity.json：原192份报告与起点Git内容一致，另保存本轮检查时的工作字节SHA256用于导出后复核。此前A7/A8原文、评分和A9真实运行均不覆盖、不改判。原027及更早快照保留，本轮完整快照028。敏感信息扫描和脱敏导出只处理审查副本。

本轮没有DDL、迁移或运行库写入。回退可切回e5dc031，但这会重新引入两处已知探针误报；回退后不要用旧探针作为严格验收依据。没有需要回退的数据库或DeepSeek配置。提交后停在探针验收点，暂不接入真实LangGraph，也不执行负载实验。
