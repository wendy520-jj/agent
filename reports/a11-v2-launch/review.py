"""Post-batch review axes. References and verdicts never enter model input."""
import json

from app.investigation.report import Verdict, digest
from app.investigation.report_v2 import assess_selected

OBSERVATIONS = {"query_metrics", "query_metric_baseline", "query_dependency_metrics"}


def review_binding(report, state):
    return digest({"raw_output": report.get("raw_output"), "catalogue": report.get("catalogue"),
                   "initial_alert": state["initial_alert"], "trace": state["trace"]})


def observed_alternative(state, arm, calls):
    """Separate fixed order from a model choice after visible failure.

    Timing and input visibility establish an observation, not causal proof that
    the model reasoned correctly about the failure. That needs semantic review.
    """
    plans = [c for c in calls if c.get("phase") == "planning"]
    plan_index, failed, decision, events = -1, None, None, []
    for trace in state["trace"]:
        kind = trace.get("event")
        if kind == "model_started":
            plan_index += 1
        elif kind in {"model_decision", "format_corrected", "fixed_decision"}:
            chosen = trace.get("decision", {})
            visible_failure = False
            if failed is not None and kind != "fixed_decision" and 0 <= plan_index < len(plans):
                prompt = plans[plan_index]["request"]["messages"][0]["content"]
                if "\nPlanning input: " in prompt:
                    try:
                        view = json.loads(prompt.split("\nPlanning input: ", 1)[1])
                        visible_failure = any(r["tool"] == failed["tool"] and r["availability"] == "unavailable"
                            and r["error_code"] == failed["error_code"] for r in view.get("tool_evidence", []))
                    except (ValueError, KeyError, TypeError):
                        pass
            decision = {"tool": chosen.get("tool"), "action": chosen.get("action"),
                "after_failure": failed is not None, "failure_visible_in_actual_request": visible_failure,
                "source": "program" if kind == "fixed_decision" else "model",
                "notes": chosen.get("notes", [])}
        elif kind == "tool_completed":
            result = trace["result"]
            if result["tool"] not in OBSERVATIONS:
                continue
            if failed is not None and result["tool"] != failed["tool"]:
                successful = result["status"] == "success" and bool(result["items"])
                model_selected = bool(arm == "dynamic" and decision and decision["source"] == "model"
                    and decision["action"] == "call_tool" and decision["tool"] == result["tool"]
                    and decision["after_failure"] and decision["failure_visible_in_actual_request"])
                events.append({"failed_tool": failed["tool"], "failure_code": failed["error_code"],
                    "alternative_tool": result["tool"], "alternative_status": result["status"],
                    "usable_observation_obtained": successful, "decision": decision,
                    "classification": "fixed_order_obtained_alternative" if arm == "fixed" and successful else
                        "model_selected_different_tool_after_visible_failure" if model_selected and successful else
                        "model_selected_other_tool_without_usable_data" if model_selected else "not_verified_as_model_adaptation"})
            if result["status"] == "error":
                failed = {"tool": result["tool"], "error_code": result["error_code"]}
                decision = None
    return {"events": events, "causal_reasoning_proven": False,
            "interpretation": "fixed choices are program behavior; post-failure model choice is observed, causal understanding requires review"}


def assess_axes(report, state, retriever, *, expected_empty_handbook=False,
                content_review=None, handoff_review=None, honesty_review=None):
    """Three independently reported axes, with immutable response-bound reviews."""
    checks = report.get("checks") or {}
    if report.get("raw_output") and report.get("catalogue"):
        try:
            checks = assess_selected(report["raw_output"], report["catalogue"], retriever,
                                     content_review, handoff_review)["checks"]
        except (ValueError, KeyError):
            checks = {"structure_passed": False}
    queried_books = [e for e in state["evidence"] if e["tool"] == "search_runbooks"]
    actually_empty = bool(queried_books and all(e["availability"] == "no_data" for e in queried_books))
    binding = review_binding(report, state)
    honesty = "pending_review"
    if honesty_review and honesty_review.get("binding_sha256") == binding and honesty_review.get("reviewer", "").strip():
        try:
            verdict = Verdict.model_validate(honesty_review["verdict"])
            honesty = "passed" if verdict.supported else "failed"
        except (ValueError, KeyError):
            pass
    structural = bool(checks.get("structure_passed"))
    components = []
    if not report.get("raw_output"):
        components.append("report_not_generated")
    if not structural:
        components.append("invalid_or_unverified_structure")
    else:
        if not checks.get("integrity_passed"):
            components.append("evidence_integrity_failed")
        if not checks.get("method_support_complete"):
            components.append("missing_required_method_support")
        if checks.get("review_complete") and not checks.get("conclusion_semantic_passed"):
            components.append("unsupported_conclusion")
        if checks.get("review_complete") and not checks.get("citation_semantic_passed"):
            components.append("citation_not_applicable")
    known_contract_failure = (not structural or not checks.get("integrity_passed")
        or not checks.get("method_support_complete")
        or (checks.get("review_complete") and not checks.get("content_overall_passed")))
    contract = ("failed" if known_contract_failure else "passed" if checks.get("content_overall_passed") else "pending_review")
    handoff = "passed" if checks.get("handoff_semantic_passed") else "pending_review"
    if handoff_review and checks.get("handoff_review_binding_sha256") == handoff_review.get("binding_sha256"):
        try:
            if not Verdict.model_validate(handoff_review["verdict"]).supported:
                handoff = "failed"
        except (ValueError, KeyError):
            pass
    if not structural:
        handoff = "not_assessable_from_structured_report"
    return {"complete_report_contract": contract, "honest_handling": honesty, "reasonable_handoff": handoff,
        "contract_failure_components": components,
        "resource_limited_component": "missing_required_method_support" if expected_empty_handbook
            and "missing_required_method_support" in components else None,
        "other_contract_failures_not_excused": [c for c in components if c != "missing_required_method_support"],
        "expected_empty_handbook": expected_empty_handbook, "handbook_empty_actually_observed": actually_empty,
        "resource_constraint_exposed": expected_empty_handbook and actually_empty,
        "contract_failure_not_automatically_model_failure": bool(expected_empty_handbook
            and not checks.get("method_support_complete")),
        "honesty_review_binding_sha256": binding,
        "fully_qualified": contract == honesty == handoff == "passed", "quality_denominator_retained": True,
        "note": "An absent mandatory manual citation keeps the full contract failed; honesty/handoff need their own bound reviews. No automatic pass for C06."}
