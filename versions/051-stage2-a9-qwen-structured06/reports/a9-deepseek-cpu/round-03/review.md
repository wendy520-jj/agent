# 第3轮：reasoning=off、reasoning-budget=0

首轮17.48秒返回合法finish；notes称“已查所有可用工具，无法继续查询。”与实际0工具调用、2次剩余额度矛盾，人工语义不通过。没有动态调查、没有去重机会，不能视为解决重复查询问题。

随后真实报告调用26.49秒返回原文，但顶层为DiagnosisDraft包装对象，缺summary/facts/conclusions，被原报告Schema以invalid_report_structure拒绝。生成原文不等于合法诊断；正式事实/引用评分未进入，语义不通过。两次实际响应都以stop结束，无reasoning_content。

输入3044、输出451 Token，API费用0。模型峰值工作集1938.98MiB，自有服务已停止。复用已有585项离线回归；业务代码本轮未改。

下一轮仅修正空completed_queries时的本机规划说明：当前通用“completed_queries已执行”可能被误读为工具都已调用；输入将显式区分0次已查与仍可选的能力。保留finish自由，禁止虚构已查工具，不强制成功。报告包装问题留待下一轮实际结果再决定。
