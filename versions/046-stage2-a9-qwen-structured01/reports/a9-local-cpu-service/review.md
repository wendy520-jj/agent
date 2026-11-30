# A9 第一步：CPU 本地模型服务审查

日期：2026-11-30。起点829f563；功能分支feat/a9-local-cpu-inference。用户明确解除A9暂缓。本步限于加载、普通请求、流式能力；真实Agent诊断接入留到下一小步，A10/A11未开始。

## 实现和边界

- app/inference/local_probe.py：LocalRuntime生成CPU/回环地址的启动参数；local_config显式构造配置，不继承任何AIOPS_LLM变量。require_local拒绝远程地址、Key和重试。普通请求调用现有CompatibleProvider/InferenceManager；stream_probe是独立、串行、有限的SSE验证，不是生产级Manager流式接口。run_probe保存原文，已有目录拒绝覆盖，失败退出码2。
- tests/test_local_probe.py：19项新实例；验证环境隔离、拒绝远程/Key/重试、CPU参数、普通Manager实际结果、原始响应、未知usage保留null、截断、异常流、空流、缺结束、流上限、总超时和历史输出不可覆盖。
- .gitignore：新增.runtime/，不提交可执行文件/权重/下载临时文件。README补独立启动和验证命令。未修改Worker、LangGraph、审批、恢复验证或任何数据库定义。
- 请求最大输出96 Token，temperature=0，普通attempt/total timeout=90/95秒，retries=0；流式总时限95秒。流式原始文本上限64KiB/512行（HTTP客户端行解码后检查，非面向恶意服务器的传输级硬内存限额）。不读取应用数据库，无模型输出执行。
- 启动验证用本轮独有子进程，移除子进程的LLAMA_/AIOPS_LLM_及常见远程Key配置，未修改父进程/用户/系统环境。绑定127.0.0.1:18080，无管理员安装和常驻系统服务。

## 模型及真实运行

硬件检查：Windows GlobalMemoryStatusEx返回物理15.31GiB、当时可用2.31GiB；12逻辑处理器、39.49GiB可用磁盘。CPU型号沿用用户提供的Ryzen 5 7530U，不把它伪称为本轮WMI测量。

选官方Qwen2.5-0.5B-Instruct-GGUF，固定revision 9217f5db79a29953eb74d5343926648285ec7e67，Q4_K_M文件491,400,032字节；Apache-2.0。服务为官方llama.cpp b12774 Windows x64 CPU，实际版本1.1.0-dev/build12774/commit171527522，MIT。ZIP和GGUF的SHA256均与官方发布元数据一致；详见environment-and-artifacts.json。

GitHub最新语义版本条目仅提供nightly-tag，遂按官方指向选择b12774；REST随后限流，使用官方发布HTML核对ZIP摘要。两次串行模型下载慢而中断，最后仅从官方固定revision源Range分段下载，校验每段Content-Range和最终SHA256；分段下载约202.95秒。没有访问镜像、使用私有仓库或支付费用。

服务配置：GPU layers=0、threads/threads-batch=6、context=2048、parallel=1、batch/ubatch=128；无CUDA依赖。独立启动命令见README及launch.json。实际启动到health200约1.604秒。Windows进程工作集：加载后507.58MiB，探针后515.91MiB；本次已观测的峰值工作集515.91MiB。这不是整机峰值或长上下文容量保证。

原文：run-001/probe.json。服务原始日志：server-stderr.txt/server-stdout.txt。CLI输出：probe-cli-output.txt。launch.json记录PID、配置、启动及停止结果。验证完成后停止本轮自己的进程，owned_server_stopped=true。Windows terminate结束码1是主动清理结果，非启动崩溃；probe退出码0。

| 项目 | 普通请求 | 随后的流式请求 |
|---|---|---|
| 实际输出 | CPU使用率升高并不足以确定根因。 | CPU使用率升高不一定意味着根因。 |
| 输入/输出Token | 56 / 11 | 56 / 10 |
| 请求耗时 | 491.66ms（Manager） | 206.46ms（探针） |
| 首段非空文本 | 未测，不从普通响应估算 | 23.00ms |
| 终止 | stop | stop及[DONE] |
| 服务协议验收 | 通过 | 通过 |

普通请求queue约0.02ms、attempts=1、usage_complete=true、估算API费用0USD。两次共输入112、输出21 Token，usage来自本机服务，非Mock。两次请求不同层的计时不可用于性能优劣结论。第二次用相同提示，服务日志显示只重新评估1个prompt Token，有缓存影响；23ms不能当冷启动TTFT、吞吐或负载实验结果。

人工语义检查：普通句子符合“单一CPU升高不足以确诊”的常识；流式句子措辞不严谨，最多说明未明确确诊，不能由协议检查推导为业务诊断正确。事实ID校验、引用和真实事件诊断本步均不适用/未评估。probe.json的passed仅表示两个服务能力检查通过；business_diagnosis_evaluated=false，不计入诊断成功率。A7旧评分不变。

## 测试与历史

初次专项43通过/2个setup-teardown错误；仅探针重跑17通过/2错误的原文保存在initial-tests.txt。原因是巨大SSE参数被pytest用作ID，使Windows PYTEST_CURRENT_TEST超过32767字符；改为短ID，不放宽流上限判定。

修正后专项44通过（5.82秒），首次全量503通过（81.01秒）。再补真实异步流总时限测试，最终专项45通过（5.85秒），最终全量504通过（83.08秒）。完整命令、退出码和输出分别保存在targeted-tests[-final].json/.txt及full-tests[-final].json/.txt；没有覆盖初次运行。

本轮测试由临时目录/临时SQLite/HTTP Mock完成，未改运行库。原174份历史报告逐份与起点Git内容比较，并记录当前工作字节摘要，见historical-integrity.json。没有DDL/数据迁移；回退仅需切回829f563，停止本轮服务并保留新报告；不需要恢复旧数据库。完整版本快照027单独保存，不覆盖026。

## 下一小步和学习重点

本轮不接入真实图。当前Worker只允许Mock图、短graph/handler预算；不能直接给90秒模型调用套45秒租约。下一步先设计一致的模型/图/handler/租约上界（或续租），再用统一接口跑一例中性告警真实调查，分开核验结构、工具参数、事实、引用和人工语义。0.5B若不可靠，保留失败原文，不以返回文本或宽松评分充当成功，也不自动换云GPU/大模型。

应能讲清：①GGUF量化权重、KV缓存和计算缓冲分别占什么；②为什么6个CPU线程不等于6并发；③服务监听回环与API鉴权的区别；④总时限为何包含排队/重试；⑤SSE role/空内容事件为何不算首段文本；⑥服务缓存如何影响第二次请求；⑦为什么加载/协议通过仍不足以证明Agent诊断正确。当前这份记录是实验和学习材料，不声称用户已经掌握这些知识。

官方资料（查询2026-11-30）：

- https://huggingface.co/Qwen/Qwen2.5-0.5B-Instruct-GGUF
- https://github.com/ggml-org/llama.cpp/releases/tag/b12774
- https://github.com/ggml-org/llama.cpp/tree/b12774/tools/server

本轮远程模型调用0次，API费用0USD，原A7人民币20元授权预算及账本未动；不计本机电费。没有安装Python依赖、训练、GPU/云实例或第二项目改动。本步完成后暂停供审查，A9完整验收尚未完成。
