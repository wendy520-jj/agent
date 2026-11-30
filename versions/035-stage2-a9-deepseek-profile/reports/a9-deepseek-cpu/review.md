# A9 DeepSeek CPU 实验（进行中）

回溯起点45f0722，功能分支experiment/a9-deepseek-cpu。用户授权同一模型最多5轮迭代；问题解决提前结束，5轮仍未解决停止并如实报告。A10暂缓。

批准模型：DeepSeek-R1-Distill-Qwen-1.5B-Q4_K_M.gguf，来源bartowski固定755373c，1117320800字节，SHA256 1741e5b2d062b07acf048bf0d2c514dadf2a48f94e2b4aa0cfe069af3838ee2f。下载仍在进行，未加载。该模型为DeepSeek发布的Qwen蒸馏模型的社区量化版，不能描述为完整DeepSeek-R1。

接入仅增加显式deepseek本机profile/别名，原qwen默认保留。端点、无密钥、零重试、1并发、512规划输出、2048报告输出、3规划/2工具、40秒单次/45秒Manager/60秒Graph/110秒handler/135秒租约保持不变。服务CPU6线程、8192上下文、单并发，显式reasoning-format=deepseek区分思考和正文；该服务配置与Qwen不同必须在比较中注明。报告、Decision、工具参数、去重和评分没有放宽。

首轮配置接入离线专项71项通过，完整585项通过，真实输出见round01-full-tests.txt/json。此处测试通过不代表模型调查成功。

每轮独立round-NN保存真实请求/原始响应/Trace/诊断或失败原因；只有实际到达的阶段才可验收。保留历史报告和Qwen权重；没有数据库结构迁移、生产数据升级或远程调用。未披露密钥；配置指纹留在忽略的.runtime中。

版本035为加载前配置检查点；后续每轮另存独立快照和Git提交。回滚可从45f0722或035对应提交创建分支，不删除任何实验历史。模型不加入Git，校验清单和下载脚本可复现。
