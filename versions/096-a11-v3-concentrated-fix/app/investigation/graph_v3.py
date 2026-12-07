"""Same tools, dedup, correction and deadlines; explicit evidence responsibilities."""
from app.investigation.graph_v2 import InvestigationGraphV2
from app.rag.retrieval_v3 import explain_query


class InvestigationGraphV3(InvestigationGraphV2):
    def _prompt(self, state):
        prompt = super()._prompt(state)
        instructions, rest = prompt.split("Tools:", 1)
        return instructions + (
            "报告需区分现场观测、手册方法和模型条件式推断；无同指标对照时不能把升高当既有事实，"
            "候选未确诊也不能掩盖无据前提。引用需标明所支持的具体方法/限制/条件子句；"
            "方法来源需真正包含该方法，limits不能代替正向方法。检索支持显式中英文指标别名，"
            "可自行选query、工具或finish，查空/失败计额度且不保证换查成功。"
            "未查询不等于不存在，交接需具体岗位和可执行补证行动。"
            "\nTools:" + rest)

    async def _execute_tool(self, state, runtime):
        changed = await super()._execute_tool(state, runtime)
        for event in changed.get("trace", []):
            if event.get("event") == "tool_completed" and event["request"]["tool"] == "search_runbooks":
                # Trace only. Never mutate query parameters, tool output or
                # pretend the expanded query was chosen by the model.
                event["query_normalization"] = explain_query(event["request"]["parameters"]["query"])
        return changed
