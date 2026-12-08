"""Clarify query-state expression without changing v4 schema or scoring.

The prompt adapter runs BEFORE the existing bounded Manager admission, so the
actual augmented prompt is counted, timed, recorded and sent exactly once.
"""
import importlib

base = importlib.import_module("reports.a11-v4-minimal.report")
assess_v4 = base.assess_v4
catalogue_v3 = base.catalogue_v3
AtomicDraft = base.AtomicDraft

QUERY_STATE_INSTRUCTIONS = (
    "查询状态与数值观测分别表达：facts只写真实数值证据，value为JSON数字；"
    "observation只用于数值事实/有依据的数值比较，evidence_ids引用实际facts的数值ID。"
    "工具未查、查空或失败本身不是数值事实，不添加到facts，不虚构数值证据ID或value=0。"
    "纯查询状态单列kind=limitation，evidence_ids=[]、citations=[]、conditions=[]，gaps写实际缺口；"
    "statement依据query_states写明工具以及已查询窗口或query_id；未查询不编造query_id。"
    "queried=false只表示未查询；availability=no_data只说明对应已查询窗口无结果；"
    "availability=unavailable且error_code=tool_failed说明本次查询执行失败。"
    "查空或失败不能推导全局不存在、指标为零或系统健康；部分已有数据与缺失信息应分别说明。"
    "查询状态结论由实际query_states逐条复核，不要求手册支持工具执行状态，也不要求数字ID证明查询状态。"
    "数值事实、方法、候选及交接仍遵守原证据和引用要求，不混在同一主张中。"
)


def augment(prompt):
    instructions, schema = prompt.split(" Schema: ", 1)
    return instructions + QUERY_STATE_INSTRUCTIONS + " Schema: " + schema


def prompt_v4(catalogue):
    return augment(base.prompt_v4(catalogue))


async def generate_report_v4(manager, state, retriever, task_id):
    class ReportPromptAdapter:
        async def generate(self, prompt, **kwargs):
            # manager is the real existing NotesBudgetedManager, not a provider.
            return await manager.generate(augment(prompt), **kwargs)

    result = await base.generate_report_v4(ReportPromptAdapter(), state, retriever, task_id)
    if result.get("request_prompt"):
        result["base_request_prompt"] = result["request_prompt"]
        result["request_prompt"] = augment(result["request_prompt"])
    result["query_state_prompt_policy"] = "v4-query-states-as-limitations-v1"
    return result
