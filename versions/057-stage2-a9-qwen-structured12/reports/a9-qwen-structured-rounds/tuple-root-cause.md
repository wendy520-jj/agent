# 第10轮约束失配定位更正

早期review.md的“未实现prefixItems”仅是初步推断。进一步核对同构建171527522的common/json-schema.cpp:186-200可见：解析器支持数组元组，但同时存在items和prefixItems时items优先，因此原先prefixItems被忽略。https://github.com/ggml-org/llama.cpp/blob/171527522/common/json-schema.cpp

保留第10轮原请求、响应和原始评分，不覆盖早期定位记录；新增generation-contract-review.json明确真实失配。新版本只保留prefixItems并设定恰好两个条目，同时追加客户端有限槽位复查。原DiagnosisDraft和assess_report不放宽，客户端不修改模型正文。旧第10轮离线回放应拒绝角色失配；这不是重新运行或重判它为成功。

用户另外授权三轮，编号11～13；不下载模型、不调用远程模型、不执行修复、不进入A10。
