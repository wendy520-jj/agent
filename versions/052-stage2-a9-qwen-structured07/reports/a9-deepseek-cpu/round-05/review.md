# 第5轮：DeepSeek专用报告格式提示

只调整DeepSeek profile的报告输入，根字段直接summary/facts/conclusions，明确facts仅含evidence_id/value/unit，禁止schema路径当引文，区分服务错误率与告警识别错误。原Qwen/远程模型报告提示默认保持原样，原Schema与assess_report不变。

首轮18.18秒合法finish，未调用工具；报告24.74秒返回stop，已去掉DiagnosisDraft外包装，但3条facts各复制kind/metric/observed_at，共9项extra_forbidden，原结构校验拒绝invalid_report_structure。不得自动删除字段后算通过。

人工原文复核独立报告：3/3条数值、单位及事实ID与初始输入一致；这不是结构通过。结论“low error rate of 18%”不受证据支持；实际error_rate_high_v1阈值0.05，本例0.18。没有手册检索、没有引文，引用正确率不可报告为100%。正式事实/引文校验因结构失败未到达，整体未通过。

测试流程错误如实保留：初次专项使用了不存在的test_investigation_report.py，没有运行测试；PowerShell继续启动了第五轮。随后纠正为test_diagnosis_report.py，82项通过。原错误输出见round05-targeted-tests-command-error.*，正确输出见round05-targeted-tests.*；第五轮计入授权上限，没有额外重跑模型。最终全量回归另见根目录final-full-tests.*。

峰值模型工作集1939.39MiB；自有服务已停止，API费用0。达到5轮上限，停止本轮模型迭代，不进行第6轮。动态调查、真实工具选择及去重未得到本模型验证，A10继续暂缓。
