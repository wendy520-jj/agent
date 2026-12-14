# 第121版 混合取证离线验收

基线 c83b6da。仓库根目录运行 python -m aiops_evidence --hybrid，去掉 --hybrid 可运行纯动态对照。两者都用临时 SQLite、真实只读工具、HTTP Mock 和任务详情 API。输出 actions 中 model 指规划通道，本次使用脚本响应，未调用云端。命令不会审批、执行修复或改写历史评测。

EvidenceWorker 默认保留纯动态路径。显式 hybrid=True 时复用旧图的 orders 策略入口。首次依赖回看五分钟，由服务端按告警时间展开。随后以服务名检索手册，取前三条。两次程序查询均走原参数、权限、重复、额度与任务所有权检查。工具返回查空或失败仍保留实际状态，不承诺取得数据。无该服务策略时不预取。程序查询的开始和完成事件都带来源，最后一个工具额度由规划通道选择，也可结束。没有手册证据仍不能当作报告成功。报告仅作待审稿。

专项 python -m pytest -q -p no:cacheprovider tests/test_evidence_worker.py tests/test_a11_readiness.py tests/test_a11_independent.py
34 passed in 9.93s。覆盖双点、查空、单点、工具失败、重复请求、超额和主动结束。

首轮修改共享图使历史文件哈希校验失败，26 failed, 1076 passed, 6 errors。已将共享图恢复到原始字节，将适配限定在 EvidenceGraph 内，原冻结检查未放宽。最终回归见 full-tests.txt。

局限：程序只保障查询尝试，未证明语义准确。预取两次后只剩一次自由查询，不能同时补齐多个缺口。真实模型在此模式下的动作和诊断质量未验证。
