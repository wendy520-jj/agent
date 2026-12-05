"""Versioned presentation/selection changes; legacy execution guards are reused."""
from copy import deepcopy
from datetime import timedelta
import json
from typing import Literal

from pydantic import BaseModel, ConfigDict

from app.investigation.graph import InvestigationGraph
from app.investigation.inputs import InitialAlert
from app.tools.investigation import DependencyQuery


class DependencyLookbackQuery(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    lookback_minutes: Literal[5, 10, 30]


def dependency_window(parameters, alert):
    selection = DependencyLookbackQuery.model_validate(parameters)
    # Literal[int] alone also admits 5.0 in Pydantic. Preserve integer selection.
    if type(parameters["lookback_minutes"]) is not int:
        raise ValueError("Integer lookback required")
    return DependencyQuery(service=alert.service, start=alert.alert_at - timedelta(minutes=selection.lookback_minutes),
                           end=alert.alert_at, limit=100)


class InvestigationGraphV2(InvestigationGraph):
    def _prompt(self, state):
        prompt = super()._prompt(state)
        if not self.structured_planning:
            raise ValueError("v2 requires compact planning")
        instructions, rest = prompt.split("Tools:", 1)
        tools_text, payload_text = rest.split("\nPlanning input: ", 1)
        tools, payload = json.loads(tools_text), json.loads(payload_text)
        # Never refer to a field removed by compact.project. Completed-query
        # exclusions and the original server dedup still apply to every tool.
        payload.pop("final_decision_rule", None)
        for result in payload["tool_evidence"]:
            if result["tool"] == "query_dependency_metrics" and result["requested_parameters"] is not None:
                result["query_parameters"] = deepcopy(result["requested_parameters"])
        for tool in tools:
            if tool["name"] == "query_dependency_metrics":
                tool["parameters"] = DependencyLookbackQuery.model_json_schema()
                tool["description"] = ("Read existing service-level dependency metric rows in a server-computed "
                    "window ending at the alert. Choose integer lookback_minutes only. May return multiple "
                    "times, partial rows, no_data or tool_failed. No endpoint identity or healthy baseline is implied.")
        instructions = instructions.replace(
            "仅baseline的时间窗由服务端计算，其余工具仍按现有时间参数填写。",
            "baseline与dependency的时间窗由服务端计算；query_metrics仍按Schema填时间参数。")
        instructions = instructions.replace("只有2次时应按任务所需选择", "额度不足时应按任务所需选择")
        instructions += ("本次工具总上限=" + str(self.limits.max_tool_calls) + "，剩余="
            + str(payload["remaining_tool_calls"]) + "；失败和查空也占额度。按已知缺口选择其他合法查询或finish，"
            "不保证另一个通道有数据；不预设必须先查哪一个。candidate只能写候选业务原因，交接行动不是根因。\n")
        return instructions + "Tools:" + json.dumps(tools, ensure_ascii=False) + "\nPlanning input: " + json.dumps(payload, ensure_ascii=False)

    def _decision_schema(self, state):
        schema = super()._decision_schema(state)
        for variant in schema.get("anyOf", []):
            if variant["properties"].get("tool", {}).get("const") == "query_dependency_metrics":
                variant["properties"]["parameters"] = DependencyLookbackQuery.model_json_schema()
        return schema

    def _prepare_tool(self, state):
        decision = state["decision"]
        if (decision.get("tool") != "query_dependency_metrics" or "query_dependency_metrics" not in self.allowed_tools
                or state["tool_calls"] >= self.limits.max_tool_calls):
            return super()._prepare_tool(state)
        try:
            selected = deepcopy(decision["parameters"])
            alert = InitialAlert.model_validate(state["initial_alert"])
            expanded = dependency_window(selected, alert).model_dump(mode="json")
        except (ValueError, OverflowError, KeyError):
            return self._stop("failed", "invalid_dependency_parameters")
        changed = {**state, "decision": {**decision, "parameters": expanded}}
        result = super()._prepare_tool(changed)
        if result.get("pending_request"):
            result["trace"][-1].update(requested_parameters=selected, window_source="server_alert_time")
        return result
