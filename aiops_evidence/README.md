# SQLite 调查 Worker 离线验收

在仓库根目录运行：

    .venv\Scripts\python.exe -X utf8 -B -m aiops_evidence
    .venv\Scripts\python.exe -X utf8 -B -m pytest -q -p no:cacheprovider tests/test_evidence_worker.py

本入口从源码运行，使用第 109 版手册目录和临时 SQLite。现有安装包只包含 app，旧版冻结清单还校验 app 全部文件和 pyproject.toml，因而这里不更改安装包、默认命令或数据库。

## 实际路径

1. 模拟采样触发事件，TaskService 入队，EvidenceWorker 继承 Worker 的领取、租约和终态检查。
2. InvestigationGraphV2 经 InferenceManager 接收模拟决策。工具注册器实际执行服务范围检查、手册检索和依赖查询。示例的依赖查询无数据。
3. catalogue_v3 校验 Trace 与工具结果、手册版本和摘录。compact_report 从第 113 版合同迁入，单独绑定新版输入。原始请求、规划备注、搜索词和别名展开留在审计侧。报告只接收允许的参数、查询状态、观测、比较和手册。规划轮次仍可看到此前查询以便去重。
4. 无更早可比值的观测单列。单点不能证明升降，历史参考不能证明健康。程序不会识别所有自然语言矛盾。
5. 最多 4 次规划、3 次只读工具、1 次报告和 1 次程序可定位问题修订。模型调用总计最多 6 次，网络自动重试为零。HTTP 失败不触发修订。无手册时保留证据与交接，停止生成完整报告。演示配置为图 12 秒、每次模型总时限 2 秒、处理 20 秒、租约 32 秒。
6. 原任务详情 API 仍能读取审计记录。program_evidence 与 handoff_summary 来自程序，compact_draft 为待审草稿。执行 succeeded 只表示任务完成，不能当成语义验收。该分支不向旧版通知或审批流程提交草稿，不执行修复。

## 范围

只允许 HTTP Mock，测试以人工编写的决策和回答检查工程行为。未运行远程模型、固定流程对照或独立多案例评测。不能据此宣称模型的无依据推断减少。对照检验需要另行固定相同证据和模型设置，只改变报告能否看到检索词。
