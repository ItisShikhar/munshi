"""Validate and execute finite local plans with deterministic result branches."""

import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from time import perf_counter
from typing import Literal

from pydantic import BaseModel, ValidationError

from desktop_agent.application.errors import UserInterruptedPointerMove
from desktop_agent.application.ocr_context import (
    OcrPlanChoice,
    OcrTargetAmbiguity,
    find_ocr_target_ambiguity,
)
from desktop_agent.application.ocr_decisions import unresolved_choices
from desktop_agent.application.request_steering import check_for_steering
from desktop_agent.application.screen_text import ScreenMapData
from desktop_agent.application.tool_registry import (
    RecognizeWindowTextResult,
    ToolRegistry,
    wait_with_interruption,
)
from desktop_agent.domain.conditional_plan import (
    OCR_DECISION_TOOLS,
    PLAN_TERMINALS,
    ConditionalPlan,
    ConditionalPlanStep,
    ConditionOperator,
    PlanCondition,
)
from desktop_agent.domain.screen_capture import OcrLine
from desktop_agent.domain.settings import AutomationLimits

_MAX_PLAN_STEPS = 1024
_PATH_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_-]*(?:\.(?:[A-Za-z_][A-Za-z0-9_-]*|[0-9]+))*$")
_STEP_ID_PATTERN = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_DECISION_MATCH_REFERENCE = re.compile(
    r"^([a-z][a-z0-9_]*)\.result\.decisions\.[a-z][a-z0-9_]*\.match$"
)
_INTERACTION_CAPABILITIES = frozenset({"pointer_input", "keyboard_input", "text_input"})
_SYSTEM_CONTROL_ACTIONS = frozenset({"sequence_system_pointer", "sequence_system_text"})
_FOCUS_VALIDATED_ACTIONS = frozenset({"sequence_press_keys", "sequence_replace_document_text", "sequence_append_document_text"})


@dataclass(frozen=True, slots=True)
class ConditionalPlanResult:
    """Outcome of one local graph execution."""

    disposition: Literal["complete", "visual_fallback", "verify_ocr"]
    last_step: str | None = None
    last_result: dict[str, object] | None = None
    reason: str | None = None
    history: tuple[dict[str, object], ...] = ()
    ocr_lines: tuple[OcrLine, ...] = ()
    ocr_ambiguity: OcrTargetAmbiguity | None = None


class ConditionalPlanError(ValueError):
    """The proposed plan is invalid for the current local tool registry."""


class ConditionalPlanExecutor:
    """Run only allowlisted typed tools and evaluate the model's declared branches."""

    def validate(self, plan: ConditionalPlan, registry: ToolRegistry) -> ConditionalPlan:
        steps = tuple(
            replace(
                step,
                arguments=registry.recognized_arguments(
                    step.tool_name,
                    step.arguments,
                    preserve_result_references=True,
                ),
            )
            if isinstance(step.arguments, dict)
            else step
            for step in plan.steps
        )
        plan = replace(plan, steps=steps)
        by_id = {step.step_id: step for step in steps}
        if not steps:
            raise ConditionalPlanError("plan_steps_empty")
        if len(steps) > _MAX_PLAN_STEPS:
            raise ConditionalPlanError("plan_step_limit_exceeded")
        if type(plan.max_executions) is not int or not 1 <= plan.max_executions <= 1024:
            raise ConditionalPlanError("plan_execution_limit_invalid")
        if len(by_id) != len(steps):
            raise ConditionalPlanError("plan_step_ids_duplicate")
        if steps[0].step_id != plan.start_step:
            raise ConditionalPlanError("plan_start_must_be_first")
        if PLAN_TERMINALS.intersection(by_id):
            raise ConditionalPlanError("plan_step_id_reserved")
        if any(not _STEP_ID_PATTERN.fullmatch(step.step_id) for step in steps):
            raise ConditionalPlanError("plan_step_id_invalid")

        index = {step.step_id: position for position, step in enumerate(steps)}
        predecessors = {step.step_id: set() for step in steps}
        for _position, step in enumerate(steps):
            if not isinstance(step.arguments, dict):
                raise ConditionalPlanError("plan_arguments_must_be_object")
            window_id = step.arguments.get("window_id")
            if isinstance(window_id, str) and window_id.startswith("$"):
                raise ConditionalPlanError("plan_window_id_placeholder_invalid")
            if step.ocr_decision is not None:
                if step.tool_name not in OCR_DECISION_TOOLS:
                    raise ConditionalPlanError("decision_requires_ocr_step")
                from desktop_agent.application.ocr_context import candidate_queries

                try:
                    queries = {
                        query.casefold()
                        for query in candidate_queries(
                            step.arguments.get("query"),
                            step.arguments.get("queries"),
                        )
                    }
                except (TypeError, AttributeError, ValueError) as exc:
                    raise ConditionalPlanError("decision_requires_literal_ocr_queries") from exc
                if any(
                    candidate.label.casefold() not in queries
                    for question in step.ocr_decision.questions
                    for candidate in question.candidates
                ):
                    raise ConditionalPlanError("decision_candidate_missing_from_ocr_queries")
            definition = registry.get_definition(step.tool_name)
            if definition is None or not definition.conditional_plan_safe:
                raise ConditionalPlanError("plan_tool_not_allowed")
            destinations = [branch.next_step for branch in step.branches] + [step.otherwise]
            if not destinations:
                raise ConditionalPlanError("plan_step_has_no_route")
            if definition.completes_task and any(
                destination not in PLAN_TERMINALS for destination in destinations
            ):
                raise ConditionalPlanError("completing_tool_must_be_terminal")
            for destination in destinations:
                if destination in PLAN_TERMINALS:
                    if destination == "complete" and not definition.completes_task:
                        raise ConditionalPlanError("non_completing_tool_cannot_finish_plan")
                    if destination == "verify_ocr" and step.tool_name != "recognize_window_text":
                        raise ConditionalPlanError("verification_requires_window_ocr")
                    continue
                if destination not in by_id:
                    raise ConditionalPlanError("plan_edge_destination_unknown")
                predecessors[destination].add(step.step_id)

        # Compute reachability and dominators for graphs with loop edges.
        reachable = {plan.start_step}
        pending = [plan.start_step]
        while pending:
            step = by_id[pending.pop()]
            for destination in [branch.next_step for branch in step.branches] + [step.otherwise]:
                if destination in by_id and destination not in reachable:
                    reachable.add(destination)
                    pending.append(destination)
        if len(reachable) != len(steps):
            raise ConditionalPlanError("plan_contains_unreachable_step")
        dominators = {step_id: set(by_id) for step_id in by_id}
        dominators[plan.start_step] = {plan.start_step}
        changed = True
        while changed:
            changed = False
            for step in steps[1:]:
                parents = predecessors[step.step_id]
                current = {step.step_id}.union(set.intersection(*(dominators[p] for p in parents)))
                if current != dominators[step.step_id]:
                    dominators[step.step_id] = current
                    changed = True
        for step in steps:
            for destination in [branch.next_step for branch in step.branches] + [step.otherwise]:
                if (
                    destination in by_id
                    and index[destination] <= index[step.step_id]
                    and destination not in dominators[step.step_id]
                ):
                    raise ConditionalPlanError("plan_loop_entry_must_dominate_source")

        for step in steps:
            for branch in step.branches:
                self._validate_condition(branch.condition, step.step_id, dominators)
            if step.tool_name == "sequence_pointer":
                element = step.arguments.get("element")
                if not isinstance(element, dict) or set(element) != {"$result"}:
                    raise ConditionalPlanError("sequence_pointer_requires_observed_element")
                reference = element.get("$result")
                if not isinstance(reference, str) or not reference.endswith(".result.element"):
                    raise ConditionalPlanError("sequence_pointer_requires_observed_element")
                source = reference.split(".", 1)[0]
                if source not in by_id or by_id[source].tool_name != "inspect_point":
                    raise ConditionalPlanError("sequence_pointer_requires_observed_element")
                destination = step.arguments.get("destination")
                if destination is not None:
                    if not isinstance(destination, dict) or set(destination) != {"$result"}:
                        raise ConditionalPlanError("sequence_drag_requires_observed_destination")
                    dest_ref = destination.get("$result")
                    if (
                        not isinstance(dest_ref, str)
                        or not dest_ref.endswith(".result.element")
                        or dest_ref.split(".", 1)[0] not in by_id
                        or by_id[dest_ref.split(".", 1)[0]].tool_name != "inspect_point"
                    ):
                        raise ConditionalPlanError("sequence_drag_requires_observed_destination")
            if step.tool_name in _SYSTEM_CONTROL_ACTIONS:
                control = step.arguments.get("control")
                if not isinstance(control, dict) or set(control) != {"$result"}:
                    raise ConditionalPlanError("sequence_system_control_requires_observation")
                reference = control.get("$result")
                if not isinstance(reference, str) or not reference.endswith(".result.control"):
                    raise ConditionalPlanError("sequence_system_control_requires_observation")
                source = reference.split(".", 1)[0]
                if source not in by_id or by_id[source].tool_name != "find_system_control":
                    raise ConditionalPlanError("sequence_system_control_requires_observation")
            references = self._result_references(step.arguments)
            for source_step, _path in references:
                if source_step == step.step_id or source_step not in dominators[step.step_id]:
                    raise ConditionalPlanError("plan_result_reference_not_available")
            if step.tool_name == "recognize_window_text" and not (
                step.arguments.get("query") or step.arguments.get("queries")
            ):
                raise ConditionalPlanError("ocr_query_required")
            if not references:
                definition = registry.get_definition(step.tool_name)
                if definition is None:
                    raise ConditionalPlanError("plan_tool_not_allowed")
                try:
                    definition.input_model.model_validate(step.arguments)
                except (TypeError, ValueError) as exc:
                    raise ConditionalPlanError("plan_tool_arguments_invalid") from exc

        if plan.ocr_strategy not in {"ocr_first", "visual_required"}:
            raise ConditionalPlanError("plan_ocr_strategy_invalid")
        if plan.ocr_strategy == "ocr_first":
            if plan.ocr_bypass_reason is not None:
                raise ConditionalPlanError("ocr_first_cannot_include_bypass_reason")
            self._validate_ocr_first_paths(plan, registry, by_id)
        elif plan.ocr_bypass_reason not in {
            "no_text_target",
            "visual_layout_or_appearance",
            "ocr_unavailable",
        }:
            raise ConditionalPlanError("visual_route_requires_ocr_bypass_reason")
        elif plan.ocr_bypass_reason == "ocr_unavailable" and any(
            "local_ocr" in definition.requires_capabilities
            for definition in (*registry.planning_tools(), *registry.conditional_plan_tools())
        ):
            raise ConditionalPlanError("ocr_bypass_claims_unavailable_tool")
        return plan

    @staticmethod
    def _validate_ocr_first_paths(
        plan: ConditionalPlan,
        registry: ToolRegistry,
        by_id: dict[str, ConditionalPlanStep],
    ) -> None:
        """Require successful OCR on every route before each local UI interaction."""
        pending = [(plan.start_step, False)]
        visited: set[tuple[str, bool]] = set()
        while pending:
            step_id, has_fresh_ocr = pending.pop()
            state = (step_id, has_fresh_ocr)
            if state in visited:
                continue
            visited.add(state)
            step = by_id[step_id]
            definition = registry.get_definition(step.tool_name)
            if definition is None:
                raise ConditionalPlanError("plan_tool_not_allowed")
            is_ocr = "local_ocr" in definition.requires_capabilities
            is_interaction = bool(
                _INTERACTION_CAPABILITIES.intersection(definition.requires_capabilities)
            )
            if (
                is_interaction
                and not has_fresh_ocr
                and not is_ocr
                and step.tool_name not in _SYSTEM_CONTROL_ACTIONS | _FOCUS_VALIDATED_ACTIONS
            ):
                raise ConditionalPlanError("ocr_required_before_interaction")
            next_has_fresh_ocr = has_fresh_ocr or is_ocr
            if is_interaction:
                next_has_fresh_ocr = False
            destinations = [branch.next_step for branch in step.branches]
            destinations.append(step.otherwise)
            pending.extend(
                (destination, next_has_fresh_ocr)
                for destination in destinations
                if destination in by_id
            )

    def execute(
        self,
        plan: ConditionalPlan,
        registry: ToolRegistry,
        *,
        execution_context: object | None = None,
        on_step: Callable[[str, str, dict[str, object]], None] | None = None,
        execution_limit: int | None = None,
        step_limit: int | None = None,
        automation_limits: AutomationLimits | None = None,
    ) -> ConditionalPlanResult:
        """Execute a bounded graph. Tool errors follow declared error branches."""
        plan = self.validate(plan, registry)
        if step_limit is not None and (
            type(step_limit) is not int or not 1 <= step_limit <= _MAX_PLAN_STEPS
        ):
            raise ConditionalPlanError("step_limit_invalid")
        if step_limit is not None and len(plan.steps) > step_limit:
            return ConditionalPlanResult("visual_fallback", reason="plan_step_limit_reached")
        if execution_limit is not None and (
            type(execution_limit) is not int or not 1 <= execution_limit <= 1024
        ):
            raise ConditionalPlanError("execution_limit_invalid")
        limits = automation_limits or AutomationLimits()
        request_limit = execution_limit or 1024
        graph_executions = 0
        steps = {step.step_id: step for step in plan.steps}
        outputs: dict[str, dict[str, object]] = {}
        previous_outputs: dict[str, dict[str, object]] = {}
        history: list[dict[str, object]] = []
        launch_completed_at: dict[str, float] = {}
        current = plan.start_step
        successful_ocr_since_action = False
        successful_ocr_match_count: int | None = None
        ocr_ambiguity = None
        ambiguous_lookups: dict[str, OcrTargetAmbiguity] = {}
        decision_sources: set[str] = set()
        described_snapshot = getattr(execution_context, "described_snapshot", None)
        post_action_completed_at: float | None = None
        previous_step_started = 0.0
        last_step: str | None = None
        last_payload: dict[str, object] | None = None
        index = {step.step_id: position for position, step in enumerate(plan.steps)}

        while current not in PLAN_TERMINALS:
            check_for_steering(history)
            check_interruption = getattr(execution_context, "check_interruption", None)
            if callable(check_interruption):
                check_interruption()
            if graph_executions >= plan.max_executions or len(history) >= request_limit:
                return ConditionalPlanResult(
                    "visual_fallback",
                    last_step,
                    last_payload,
                    "plan_execution_limit_reached",
                    tuple(history),
                )
            step = steps[current]
            graph_executions += 1
            definition = registry.get_definition(step.tool_name)
            is_ocr_step = bool(definition and "local_ocr" in definition.requires_capabilities)
            is_interaction_step = bool(
                definition
                and _INTERACTION_CAPABILITIES.intersection(definition.requires_capabilities)
            )
            needs_ocr = (
                plan.ocr_strategy == "ocr_first"
                and is_interaction_step
                and step.tool_name not in _SYSTEM_CONTROL_ACTIONS | _FOCUS_VALIDATED_ACTIONS
            )
            pointer_decision = None
            if step.tool_name == "sequence_pointer" and step.arguments.get("action") not in (
                "scroll_up",
                "scroll_down",
            ):
                # The latest scan may be unique while the proposed pointer still
                # references a point picked from an earlier, ambiguous scan.
                ambiguity = ocr_ambiguity
                used_decision = False
                for source, path in self._result_references(step.arguments):
                    inspection = steps[source]
                    if inspection.tool_name == "inspect_point":
                        reference = self._ocr_point_reference(inspection.arguments)
                        if reference:
                            ambiguity = (
                                ambiguous_lookups.get(reference.split(".", 1)[0]) or ambiguity
                            )
                            decision_reference = _DECISION_MATCH_REFERENCE.fullmatch(reference)
                            if decision_reference:
                                if decision_reference[1] not in decision_sources:
                                    return ConditionalPlanResult(
                                        "visual_fallback",
                                        last_step,
                                        last_payload,
                                        "ocr_decision_stale",
                                        tuple(history),
                                        ocr_ambiguity=ambiguity,
                                    )
                                used_decision |= (
                                    path == "result.element"
                                    and outputs.get(source, {}).get("status") == "ok"
                                )
                                if used_decision:
                                    pointer_decision = self._resolve_arguments(
                                        {"$result": reference.removesuffix(".match")},
                                        outputs,
                                    )
                    else:
                        ambiguity = ambiguous_lookups.get(source) or ambiguity
                # A decision may justify only the inspected click it selected.
                if ambiguity is not None and not (
                    used_decision and step.arguments.get("action") == "click"
                ):
                    element_reference = step.arguments.get("element")
                    try:
                        inspected = self._resolve_arguments(element_reference, outputs)
                    except ConditionalPlanError:
                        inspected = None
                    inspected = inspected if isinstance(inspected, dict) else {}
                    enabled = inspected.get("enabled")
                    choice = OcrPlanChoice(
                        intended_action=str(step.arguments.get("description") or "")[:240],
                        inspected_name=str(inspected["name"])[:120]
                        if inspected.get("name")
                        else None,
                        inspected_role=str(inspected["role"])[:64]
                        if inspected.get("role")
                        else None,
                        enabled=enabled if isinstance(enabled, bool) else None,
                    )
                    return ConditionalPlanResult(
                        "visual_fallback",
                        last_step,
                        last_payload,
                        "ocr_target_ambiguous",
                        tuple(history),
                        ocr_ambiguity=replace(ambiguity, plan_choice=choice),
                    )
            if needs_ocr and not successful_ocr_since_action:
                return ConditionalPlanResult(
                    "visual_fallback",
                    last_step,
                    last_payload,
                    "ocr_observation_not_successful_before_interaction",
                    tuple(history),
                )
            if (
                needs_ocr
                and successful_ocr_match_count is None
                and not (
                    step.tool_name == "sequence_pointer"
                    and step.arguments.get("action") in {"scroll_up", "scroll_down"}
                )
            ):
                return ConditionalPlanResult(
                    "visual_fallback",
                    last_step,
                    last_payload,
                    "ocr_target_match_count_unknown_before_interaction",
                    tuple(history),
                )
            if (
                needs_ocr
                and successful_ocr_match_count == 0
                and not (
                    step.tool_name == "sequence_pointer"
                    and step.arguments.get("action") in {"scroll_up", "scroll_down"}
                )
            ):
                return ConditionalPlanResult(
                    "visual_fallback",
                    last_step,
                    last_payload,
                    "ocr_found_no_target_before_interaction",
                    tuple(history),
                )
            if on_step is not None:
                on_step("started", current, {"tool": step.tool_name})
            if step.tool_name == "sequence_pointer" and hasattr(
                execution_context, "pointer_dispatch_started"
            ):
                execution_context.pointer_dispatch_started = False
            step_started = perf_counter()
            reused_snapshot = False
            snapshot_source = None
            snapshot_fallback = False
            point_conflict = None
            post_action_ocr_retries = 0
            ocr_transition = None
            settle_wait = None
            result = None
            decision_job = None
            resolver = registry.ocr_decisions if step.ocr_decision is not None else None
            skip_startup_wait = self._skip_wait_after_detected_launch(step, history)
            launch_to_keyboard_ms = None
            try:
                arguments = self._resolve_arguments(step.arguments, outputs)
                if step.tool_name in {"recognize_window_text", "capture_window", "capture_window_snapshot", "inspect_window"}:
                    from desktop_agent.application.window_tool_session import window_tool_session

                    session = window_tool_session.get()
                    request_plan = getattr(execution_context, "plan", None)
                    if (
                        session is not None and request_plan is not None
                        and not request_plan.needs_desktop and not request_plan.teaching_mode
                        and registry.is_available("find_accessible_control")
                        and session.needs_uia_before_pixels(arguments.get("window_id"))
                    ):
                        return ConditionalPlanResult(
                            "visual_fallback", last_step, last_payload,
                            "uia_preflight_required", tuple(history),
                        )
                fresh_label_lookup = (
                    step.tool_name == "recognize_window_text"
                    and not arguments.get("snapshot_id")
                    and bool(arguments.get("query") or arguments.get("queries"))
                )
                if fresh_label_lookup:
                    launch_snapshot = self._launch_ocr_snapshot(history, arguments.get("window_id"))
                    if launch_snapshot:
                        arguments = {**arguments, "snapshot_id": launch_snapshot}
                        reused_snapshot = True
                        snapshot_source = "launch_probe"
                if resolver is not None:
                    snapshot_id = arguments.get("snapshot_id")
                    description = self._decision_description(
                        outputs, snapshot_id, described_snapshot
                    )
                    decision_job = resolver.prefetch(
                        step.ocr_decision,
                        description,
                        snapshot_id if description else None,
                    )
                settle_deadline = None
                if fresh_label_lookup and post_action_completed_at is not None:
                    settle_deadline = (
                        step_started
                        if reused_snapshot
                        else post_action_completed_at + limits.post_action_ocr_settle_seconds
                    )
                    post_action_completed_at = None
                    settle_wait = max(0.0, settle_deadline - perf_counter())
                    if settle_wait:
                        wait_with_interruption(settle_wait, execution_context)
                if (
                    step.tool_name == "recognize_window_text"
                    and not arguments.get("snapshot_id")
                    and history
                    and history[-1].get("tool") == "inspect_window"
                    and history[-1].get("status") == "ok"
                    and (settle_deadline is None or previous_step_started >= settle_deadline)
                ):
                    previous = history[-1].get("result", {})
                    if (
                        isinstance(previous, dict)
                        and previous.get("window_id") == arguments.get("window_id")
                        and previous.get("snapshot_id")
                    ):
                        arguments = {**arguments, "snapshot_id": previous["snapshot_id"]}
                        reused_snapshot = True
                        snapshot_source = "inspect_window"
                if skip_startup_wait:
                    arguments["seconds"] = 0
                if step.tool_name == "sequence_press_keys":
                    window_id = arguments.get("window_id")
                    if isinstance(window_id, str) and window_id in launch_completed_at:
                        launched_at = launch_completed_at.pop(window_id)
                        launch_to_keyboard_ms = round(
                            (perf_counter() - launched_at) * 1000,
                            3,
                        )
                try:
                    result = registry.call(
                        step.tool_name,
                        arguments,
                        execution_context=execution_context,
                    )
                except ValueError as exc:
                    if not reused_snapshot or str(exc) not in {
                        "snapshot_missing_or_stale",
                        "snapshot_window_geometry_changed",
                        "snapshot_window_dpi_changed",
                        "snapshot_window_mismatch",
                    }:
                        raise
                    arguments = {
                        key: value for key, value in arguments.items() if key != "snapshot_id"
                    }
                    snapshot_fallback = True
                    result = registry.call(
                        step.tool_name,
                        arguments,
                        execution_context=execution_context,
                    )
                result_data = self._serialize_result(result)
                if (
                    step.tool_name == "launch_application"
                    and isinstance(result_data, dict)
                    and result_data.get("launched") is True
                ):
                    window_id = result_data.get("window_id")
                    if isinstance(window_id, str):
                        launch_completed_at[window_id] = perf_counter()
                if settle_deadline is not None:
                    previous = previous_outputs
                    if current in outputs:
                        previous = previous_outputs | {current: outputs[current]}
                    interval_cap = limits.post_action_ocr_max_retry_interval_seconds
                    delay = min(limits.post_action_ocr_interval_seconds, interval_cap)
                    # A miss alone cannot distinguish a loading page from an
                    # offscreen target. One fresh comparison establishes progress.
                    ocr_transition = "unobserved"
                    while (
                        post_action_ocr_retries < limits.post_action_ocr_retries
                        and len(history) + 1 < request_limit
                        and self._ocr_match_count(result_data) == 0
                        and ocr_transition in {"unobserved", "changed"}
                        and self._next_step(
                            step,
                            outputs | {current: {"status": "ok", "result": result_data}},
                            previous,
                        )
                        is not None
                    ):
                        post_action_ocr_retries += 1
                        details = {
                            "tool": step.tool_name,
                            "post_action_ocr_retry_attempt": post_action_ocr_retries,
                            "delay_seconds": delay,
                            "ocr_match_count": 0,
                            "transition_evidence": ocr_transition,
                        }
                        history.append({"step_id": current, **details, "status": "ok"})
                        if on_step is not None:
                            on_step("ocr_retry", current, details)
                        wait_with_interruption(delay, execution_context)
                        arguments.pop("snapshot_id", None)
                        reused_snapshot = False
                        earlier_result = result_data
                        result = registry.call(
                            step.tool_name,
                            arguments,
                            execution_context=execution_context,
                        )
                        result_data = self._serialize_result(result)
                        ocr_transition = self._ocr_transition(earlier_result, result_data)
                        delay = min(delay * 2, interval_cap)
                if step.ocr_decision is not None:
                    if resolver is not None and resolver.is_available():

                        def inspect_candidate(point, check_interruption=check_interruption):
                            if callable(check_interruption):
                                check_interruption()
                            try:
                                return registry.call(
                                    "inspect_point",
                                    {"x": point[0], "y": point[1]},
                                ).element
                            except UserInterruptedPointerMove:
                                raise
                            except Exception:
                                return {}

                        evidence = dict(result_data)
                        if "capture_bounds" not in evidence and evidence.get("snapshot_id"):
                            from desktop_agent.application.window_tool_session import (
                                window_tool_session,
                            )

                            session = window_tool_session.get()
                            if session is not None:
                                evidence["capture_bounds"] = session.snapshots.get(
                                    evidence["snapshot_id"],
                                ).bounds
                        result_data["decisions"] = resolver.resolve(
                            step.ocr_decision,
                            evidence,
                            decision_job,
                            description=self._decision_description(
                                outputs,
                                result_data.get("snapshot_id"),
                                described_snapshot,
                            ),
                            inspect=inspect_candidate,
                            check_interruption=check_interruption,
                        )
                        decision_sources.add(current)
                    else:
                        if resolver is not None:
                            resolver.discard(decision_job, "unavailable")
                        result_data["decisions"] = unresolved_choices(step.ocr_decision)
                if step.tool_name == "inspect_point" and isinstance(result_data, dict):
                    reference = self._ocr_point_reference(step.arguments)
                    decision_reference = _DECISION_MATCH_REFERENCE.fullmatch(reference or "")
                    if decision_reference:
                        if decision_reference[1] not in decision_sources:
                            raise ConditionalPlanError("ocr_decision_stale")
                        self._validate_decision_point(
                            reference, outputs, result_data, execution_context
                        )
                    point_conflict = self._ocr_point_conflict(step.arguments, outputs, result_data)
                    if point_conflict is not None:

                        def retry_call(tool, args, attempt, check_interruption=check_interruption, current=current):
                            if callable(check_interruption):
                                check_interruption()
                            started = perf_counter()
                            details = {"tool": tool, "ocr_retry_attempt": attempt}
                            if on_step is not None:
                                on_step("started", current, details)
                            status = "ok"
                            error_type = None
                            try:
                                return self._serialize_result(
                                    registry.call(
                                        tool,
                                        args,
                                        execution_context=execution_context,
                                    )
                                )
                            except UserInterruptedPointerMove:
                                status = "interrupted"
                                raise
                            except Exception as exc:
                                status, error_type = "error", type(exc).__name__
                                return None
                            finally:
                                history.append({"step_id": current, **details, "status": status})
                                if on_step is not None:
                                    on_step(
                                        "completed",
                                        current,
                                        {
                                            **details,
                                            "status": status,
                                            "error_type": error_type,
                                            "duration_ms": round((perf_counter() - started) * 1000),
                                        },
                                    )

                        recovered = self._refresh_ocr_point(
                            step.arguments,
                            outputs,
                            steps,
                            retry_call,
                            retries=limits.ocr_target_retries,
                            remaining=lambda: request_limit - len(history) - 1,
                        )
                        if recovered is None:
                            raise ConditionalPlanError("ocr_point_target_mismatch")
                        result_data = recovered
                if callable(check_interruption):
                    check_interruption()
                payload = {
                    "status": "ok",
                    "result": result_data,
                }
                if step.tool_name in {"sequence_replace_document_text", "sequence_append_document_text"} and result_data.get("verified") is not True:
                    # Input occurred, but the resulting document could not be proven.
                    # Stop rather than retrying a potentially completed mutation.
                    payload["input_may_be_partial"] = True
                    payload["characters_sent"] = result_data.get("characters_sent")
            except UserInterruptedPointerMove:
                if resolver is not None:
                    resolver.discard(decision_job, "interrupted")
                raise
            except Exception as exc:
                if resolver is not None:
                    resolver.discard(decision_job, "ocr_step_failed")
                payload = {
                    "status": "error",
                    "error_type": type(exc).__name__,
                }
                error_code = getattr(exc, "failure_code", None) or str(exc)
                if isinstance(error_code, str) and re.fullmatch(
                    r"[a-z][a-z0-9_]{0,79}", error_code
                ):
                    payload["error_code"] = error_code
                if isinstance(exc, ValidationError):
                    payload["validation_issues"] = [
                        {"path": ".".join(map(str, item["loc"])), "type": item["type"]}
                        for item in exc.errors(include_input=False, include_context=False)[:8]
                    ]
                unavailable_capability = getattr(exc, "capability", None)
                if isinstance(unavailable_capability, str):
                    payload["unavailable_capability"] = unavailable_capability
                    capability_reason = getattr(exc, "reason_code", None)
                    if isinstance(capability_reason, str):
                        payload["capability_reason"] = capability_reason
                if step.tool_name == "sequence_pointer":
                    payload["effect_unconfirmed"] = (
                        getattr(execution_context, "pointer_dispatch_started", True) is not False
                    )
                if step.tool_name in {"sequence_type_text", "sequence_press_keys", "sequence_replace_document_text", "sequence_append_document_text"}:
                    from desktop_agent.application.sequence_tools import SequenceInputNotStarted

                    count = getattr(exc, "characters_sent", None)
                    if isinstance(exc, SequenceInputNotStarted):
                        count = 0
                    payload["characters_sent"] = count if type(count) is int else None
                    payload["input_may_be_partial"] = count != 0 or bool(
                        getattr(exc, "input_may_be_partial", False)
                    )

            if step.step_id in outputs:
                previous_outputs[step.step_id] = outputs[step.step_id]
            outputs[step.step_id] = payload
            if is_ocr_step:
                decision_sources.intersection_update({current})
                if payload["status"] != "ok":
                    decision_sources.discard(current)
                successful_ocr_since_action = payload.get("status") == "ok"
                successful_ocr_match_count = (
                    self._ocr_match_count(payload.get("result"))
                    if successful_ocr_since_action
                    else None
                )
                ocr_ambiguity = find_ocr_target_ambiguity(payload.get("result"))
                if ocr_ambiguity is None:
                    ambiguous_lookups.pop(current, None)
                else:
                    ambiguous_lookups[current] = ocr_ambiguity
            elif is_interaction_step:
                successful_ocr_since_action = False
                successful_ocr_match_count = None
                ocr_ambiguity = None
            if definition is not None and definition.invalidates_snapshots:
                decision_sources.clear()
                described_snapshot = None
                post_action_completed_at = perf_counter() if payload["status"] == "ok" else None
            previous_step_started = step_started
            last_step = step.step_id
            last_payload = payload
            step_record: dict[str, object] = {
                "step_id": step.step_id,
                "tool": step.tool_name,
                "status": payload["status"],
            }
            if skip_startup_wait:
                step_record["skipped"] = True
                step_record["skip_reason"] = "launch_probe_detected_elements"
            if reused_snapshot or snapshot_fallback:
                step_record["snapshot_reused"] = not snapshot_fallback
                step_record["snapshot_fallback"] = snapshot_fallback
            if snapshot_source is not None:
                step_record["snapshot_source"] = snapshot_source
            if ocr_transition is not None:
                step_record["ocr_transition_evidence"] = ocr_transition
            if payload.get("error_type") is not None:
                step_record["error_type"] = payload["error_type"]
                if "error_code" in payload:
                    step_record["error_code"] = payload["error_code"]
                if "unavailable_capability" in payload:
                    step_record["unavailable_capability"] = payload["unavailable_capability"]
                    step_record["capability_reason"] = payload.get("capability_reason")
                if payload.get("effect_unconfirmed"):
                    step_record["effect_unconfirmed"] = True
                if "input_may_be_partial" in payload:
                    step_record["input_may_be_partial"] = payload["input_may_be_partial"]
                    step_record["characters_sent"] = payload["characters_sent"]
            elif isinstance(payload.get("result"), dict):
                step_record["result"] = payload["result"]
                if step.tool_name == "sequence_pointer":
                    step_record["action"] = payload["result"].get("action")
                    step_record["point"] = payload["result"].get("point")
                    description = step.arguments.get("description")
                    if isinstance(description, str):
                        step_record["target_description"] = description[:240]
                elif step.tool_name == "sequence_type_text":
                    step_record["characters_sent"] = payload["result"].get("characters_sent")
                elif step.tool_name == "sequence_press_keys":
                    step_record["keys_sent"] = payload["result"].get("keys_sent")
            history.append(step_record)
            if on_step is not None:
                event_details: dict[str, object] = {
                    "tool": step.tool_name,
                    "status": payload["status"],
                    "error_type": payload.get("error_type"),
                    "error_code": payload.get("error_code"),
                    "unavailable_capability": payload.get("unavailable_capability"),
                    "capability_reason": payload.get("capability_reason"),
                    "duration_ms": round((perf_counter() - step_started) * 1_000),
                    "snapshot_reused": reused_snapshot and not snapshot_fallback,
                    "snapshot_fallback": snapshot_fallback,
                }
                if post_action_ocr_retries:
                    event_details["post_action_ocr_retries"] = post_action_ocr_retries
                if launch_to_keyboard_ms is not None:
                    event_details["launch_result_to_keyboard_step_ms"] = launch_to_keyboard_ms
                if snapshot_source is not None:
                    event_details["snapshot_source"] = snapshot_source
                if settle_wait is not None:
                    event_details["post_action_ocr_settle_wait_seconds"] = round(settle_wait, 3)
                if ocr_transition is not None:
                    event_details["ocr_transition_evidence"] = ocr_transition
                if is_ocr_step and payload["status"] == "ok":
                    event_details["ocr_match_count"] = successful_ocr_match_count
                if skip_startup_wait:
                    event_details["skipped"] = True
                    event_details["skip_reason"] = "launch_probe_detected_elements"
                if point_conflict is not None:
                    event_details["ocr_point_conflict"] = point_conflict
                if payload.get("validation_issues"):
                    event_details["validation_issues"] = payload["validation_issues"]
                if isinstance(pointer_decision, dict):
                    event_details["ocr_decision_candidate"] = pointer_decision.get("candidate_id")
                    event_details["ocr_decision_job_id"] = pointer_decision.get("job_id")
                    event_details["ocr_decision_action_succeeded"] = payload["status"] == "ok"
                on_step("completed", step.step_id, event_details)

            destination = (
                None
                if payload.get("input_may_be_partial") or payload.get("effect_unconfirmed")
                else self._next_step(step, outputs, previous_outputs)
            )
            if (
                payload["status"] == "ok"
                and ocr_transition in {"changed", "unavailable"}
                and self._ocr_match_count(payload["result"]) == 0
            ):
                destination = "visual_fallback"
            step_record["next_step"] = destination or "visual_fallback"
            if on_step is not None:
                on_step(
                    "routed",
                    step.step_id,
                    {
                        "tool": step.tool_name,
                        "next_step": destination or "visual_fallback",
                    },
                )
            if not (
                step_record.get("input_may_be_partial") or step_record.get("effect_unconfirmed")
            ):
                check_for_steering(history)
            if destination is None:
                return ConditionalPlanResult(
                    "visual_fallback",
                    step.step_id,
                    payload,
                    "conditional_result_unexpected",
                    tuple(history),
                    ocr_ambiguity=ocr_ambiguity,
                )
            if destination == "complete":
                definition = registry.get_definition(step.tool_name)
                result_data = payload.get("result")
                if (
                    payload.get("status") != "ok"
                    or definition is None
                    or not definition.completes_task
                    or not isinstance(result_data, dict)
                    or result_data.get("completed") is not True
                ):
                    return ConditionalPlanResult(
                        "visual_fallback",
                        step.step_id,
                        payload,
                        "completion_not_locally_confirmed",
                        tuple(history),
                    )
                return ConditionalPlanResult(
                    "complete", step.step_id, payload, history=tuple(history)
                )
            if destination in {"visual_fallback", "verify_ocr"}:
                return ConditionalPlanResult(
                    destination,
                    step.step_id,
                    payload,
                    "declared_visual_fallback" if destination == "visual_fallback" else None,
                    tuple(history),
                    ocr_lines=(
                        result.ocr_lines
                        if destination == "verify_ocr"
                        and payload["status"] == "ok"
                        and isinstance(result, RecognizeWindowTextResult)
                        else ()
                    ),
                    ocr_ambiguity=ocr_ambiguity if destination == "visual_fallback" else None,
                )
            if index[destination] <= index[current]:
                # Clear outputs from this loop body so a later iteration cannot
                # consume a result from an earlier one.
                for key in list(outputs):
                    if index[key] >= index[destination]:
                        previous_outputs[key] = outputs[key]
                        del outputs[key]
                        ambiguous_lookups.pop(key, None)
                        decision_sources.discard(key)
            current = destination

        return ConditionalPlanResult(
            "visual_fallback",
            last_step,
            outputs.get(last_step or ""),
            "plan_terminated_without_completion",
            tuple(history),
        )

    @staticmethod
    def _decision_description(outputs, snapshot_id, described_snapshot) -> ScreenMapData | None:
        if snapshot_id:
            if described_snapshot and described_snapshot[0] == snapshot_id:
                return described_snapshot[1]
            for payload in reversed(tuple(outputs.values())):
                result = payload.get("result")
                if (
                    isinstance(result, dict)
                    and result.get("snapshot_id") == snapshot_id
                    and isinstance(result.get("description"), dict)
                ):
                    return result["description"]
        return None

    @staticmethod
    def _validate_decision_point(reference, outputs, result, context) -> None:
        match = ConditionalPlanExecutor._resolve_arguments({"$result": reference}, outputs)
        element = result.get("element")
        resolve_control = getattr(context, "resolve_ocr_control", None)
        if (
            not isinstance(match, dict)
            or not isinstance(element, dict)
            or not callable(resolve_control)
            or resolve_control(tuple(match["desktop_point"]), match["text"], element) is None
        ):
            raise ConditionalPlanError("ocr_decision_control_unconfirmed")
        ranked = ConditionalPlanExecutor._resolve_arguments(
            {"$result": reference.removesuffix(".match")},
            outputs,
        )
        previous = ranked.get("observed_control")
        if previous and any(
            previous.get(key) != element.get(key)
            for key in ("name", "role", "automation_id", "process_id", "rectangle", "enabled")
        ):
            raise ConditionalPlanError("ocr_decision_control_changed")

    @staticmethod
    def _ocr_point_reference(arguments: dict[str, object]) -> str | None:
        x, y = arguments.get("x"), arguments.get("y")
        if not isinstance(x, dict) or not isinstance(y, dict):
            return None
        x_ref = x.get("$result")
        suffix = ".desktop_point.0"
        if not isinstance(x_ref, str) or not x_ref.endswith(suffix):
            return None
        match_ref = x_ref.removesuffix(suffix)
        return match_ref if y.get("$result") == match_ref + ".desktop_point.1" else None

    def _refresh_ocr_point(self, arguments, outputs, steps, call, *, retries, remaining):
        """Observe the same label again without replaying any graph actions."""
        from desktop_agent.application.input_checks import normalize_text
        from desktop_agent.application.ocr_context import ocr_label_matches_control
        from desktop_agent.application.window_tool_session import window_tool_session

        if retries == 0 or remaining() < 2:
            return None
        reference = self._ocr_point_reference(arguments)
        if reference is None:
            return None
        source_id, _, path = reference.partition(".")
        source_tool = steps[source_id].tool_name
        if source_tool not in {
            "recognize_window_text",
            "recognize_snapshot_text",
            "recognize_snapshots_text",
        }:
            return None
        ocr_result_path = path.split(".groups.", 1)[0].split(".matches.", 1)[0]
        _, original_result = self._read_path(outputs[source_id], ocr_result_path)
        _, original_match = self._read_path(outputs[source_id], path)
        if not isinstance(original_result, dict) or not isinstance(original_match, dict):
            return None
        label = normalize_text(original_match["text"])

        def same_label(result):
            return [
                match
                for match in result.get("matches", ())
                if normalize_text(match["text"]) == label
            ]

        if not label or len(same_label(original_result)) != 1:
            return None
        fresh_arguments = self._resolve_arguments(steps[source_id].arguments, outputs)
        display = None
        if source_tool == "recognize_window_text":
            fresh_arguments.pop("snapshot_id", None)
        else:
            session = window_tool_session.get()
            if session is None:
                return None
            try:
                snapshot, image = session.snapshots.copy(original_result["snapshot_id"])
                image.close()
            except (KeyError, ValueError):
                return None
            fresh_arguments.pop("snapshot_ids", None)
            fresh_arguments.pop("snapshot_id", None)
            if snapshot.identity is not None:
                fresh_arguments["window_id"] = session.register(snapshot.identity)
            elif snapshot.source.startswith("display-"):
                display = int(snapshot.source.removeprefix("display-"))
            else:
                return None

        for attempt in range(1, retries + 1):
            if remaining() < (3 if display is not None else 2):
                break
            if display is None:
                fresh = call("recognize_window_text", fresh_arguments, attempt)
            else:
                displays = call("capture_display_snapshots", {}, attempt)
                snapshots = displays.get("snapshots", ()) if displays else ()
                if (
                    display >= len(snapshots)
                    or tuple(snapshots[display]["bounds"]) != snapshot.bounds
                ):
                    continue
                fresh = call(
                    "recognize_snapshot_text",
                    {
                        **fresh_arguments,
                        "snapshot_id": snapshots[display]["snapshot_id"],
                    },
                    attempt,
                )
            matches = same_label(fresh) if fresh else []
            if len(matches) != 1:
                continue
            x, y = matches[0]["desktop_point"]
            inspection = call("inspect_point", {"x": x, "y": y}, attempt)
            hit = inspection.get("element", {}) if inspection else {}
            name = hit.get("name")
            if isinstance(name, str) and name.strip() and ocr_label_matches_control(label, name):
                return inspection
        return None

    @staticmethod
    def _ocr_point_conflict(
        arguments: dict[str, object],
        outputs: dict[str, dict[str, object]],
        inspection: dict[str, object],
    ) -> dict[str, object] | None:
        """Check the actual UIA label against the OCR match supplying this point."""
        from desktop_agent.application.ocr_context import ocr_label_matches_control

        match_ref = ConditionalPlanExecutor._ocr_point_reference(arguments)
        if match_ref is None:
            return None
        match = ConditionalPlanExecutor._resolve_arguments({"$result": match_ref}, outputs)
        element = inspection.get("element")
        if not isinstance(match, dict) or not isinstance(element, dict):
            return None
        label, name = match.get("text"), element.get("name")
        if not isinstance(label, str) or not isinstance(name, str):
            return None
        if ocr_label_matches_control(label, name):
            return None
        source = outputs[match_ref.split(".", 1)[0]].get("result")
        return {
            "ocr_label": label[:120],
            "ocr_image_bounds": match.get("image_bounds"),
            "ocr_desktop_bounds": match.get("desktop_bounds"),
            "ocr_capture_bounds": source.get("capture_bounds")
            if isinstance(source, dict)
            else None,
            "point": match.get("desktop_point"),
            "hit_name": name[:120],
            "hit_role": element.get("role"),
            "hit_bounds": element.get("rectangle"),
        }

    @staticmethod
    def _launch_ocr_snapshot(history: list[dict[str, object]], window_id) -> str | None:
        """Reuse only the frame from the immediately preceding launch action."""
        if not history:
            return None
        previous = history[-1]
        if previous.get("skip_reason") == "launch_probe_detected_elements" and len(history) >= 2:
            previous = history[-2]
        if previous.get("tool") != "launch_application" or previous.get("status") != "ok":
            return None
        result = previous.get("result")
        if not isinstance(result, dict) or result.get("window_id") != window_id:
            return None
        probe = result.get("launch_ui_observation")
        if isinstance(probe, dict) and probe.get("status") in {"ready", "elements_detected"}:
            snapshot_id = probe.get("snapshot_id")
            if isinstance(snapshot_id, str):
                return snapshot_id
        return None

    @staticmethod
    def _skip_wait_after_detected_launch(
        step: ConditionalPlanStep,
        history: list[dict[str, object]],
    ) -> bool:
        if step.tool_name != "wait" or not history:
            return False
        previous = history[-1]
        if previous.get("tool") != "launch_application" or previous.get("status") != "ok":
            return False
        result = previous.get("result")
        if not isinstance(result, dict):
            return False
        observation = result.get("launch_ui_observation")
        return isinstance(observation, dict) and (
            observation.get("status") == "ready"
            or (
                observation.get("status") == "elements_detected"
                and type(observation.get("detection_count")) is int
                and observation["detection_count"] > 0
            )
        )

    @staticmethod
    def _ocr_transition(previous: dict[str, object], current: dict[str, object]) -> str:
        """Compare fresh OCR views without mistaking geometry changes for loading."""
        for key in ("window_id", "capture_bounds", "image_size", "used_languages"):
            if previous.get(key) != current.get(key):
                return "unavailable"
        before, after = previous.get("view_fingerprint"), current.get("view_fingerprint")
        if not isinstance(before, str) or not before or not isinstance(after, str) or not after:
            return "unavailable"
        return "stable" if before == after else "changed"

    @staticmethod
    def _ocr_match_count(value: object) -> int | None:
        if not isinstance(value, dict):
            return None
        matches = value.get("matches")
        if isinstance(matches, list):
            return len(matches)
        nested_result = value.get("result")
        if isinstance(nested_result, dict):
            return ConditionalPlanExecutor._ocr_match_count(nested_result)
        results = value.get("results")
        if isinstance(results, list):
            counts = [ConditionalPlanExecutor._ocr_match_count(item) for item in results]
            if all(type(count) is int for count in counts):
                return sum(counts)
        return None

    @staticmethod
    def _serialize_result(result: object) -> dict[str, object]:
        if isinstance(result, BaseModel):
            value = result.model_dump(mode="python")
        elif isinstance(result, dict):
            value = result
        else:
            raise ConditionalPlanError("tool_result_must_be_structured")
        if not isinstance(value, dict):
            raise ConditionalPlanError("tool_result_must_be_object")

        def without_image_bytes(item):
            if isinstance(item, dict):
                return {
                    key: without_image_bytes(nested)
                    for key, nested in item.items()
                    if key != "image_bytes"
                }
            if isinstance(item, list):
                return [without_image_bytes(nested) for nested in item]
            if isinstance(item, tuple):
                return tuple(without_image_bytes(nested) for nested in item)
            return item

        return without_image_bytes(value)

    @staticmethod
    def _resolve_arguments(
        value: object,
        outputs: dict[str, dict[str, object]],
    ) -> object:
        if isinstance(value, dict):
            if "$result" in value:
                if set(value) != {"$result"} or not isinstance(value["$result"], str):
                    raise ConditionalPlanError("plan_result_reference_invalid")
                source, separator, path = value["$result"].partition(".")
                if not separator or source not in outputs:
                    raise ConditionalPlanError("plan_result_reference_unavailable")
                found, resolved = ConditionalPlanExecutor._read_path(outputs[source], path)
                if not found:
                    raise ConditionalPlanError("plan_result_reference_path_missing")
                return resolved
            if any(key.startswith("$") for key in value):
                raise ConditionalPlanError("plan_argument_marker_invalid")
            return {
                str(key): ConditionalPlanExecutor._resolve_arguments(nested, outputs)
                for key, nested in value.items()
            }
        if isinstance(value, list):
            return [ConditionalPlanExecutor._resolve_arguments(item, outputs) for item in value]
        return value

    @staticmethod
    def _next_step(
        step: ConditionalPlanStep,
        outputs: dict[str, dict[str, object]],
        previous_outputs: dict[str, dict[str, object]] | None = None,
    ) -> str | None:
        failed = outputs.get(step.step_id, {}).get("status") == "error"
        for branch in step.branches:
            if failed and not (
                branch.condition.source_step == step.step_id
                and branch.condition.path == "status"
                and branch.condition.operator is ConditionOperator.EQ
                and branch.condition.value == "error"
                and branch.condition.value_reference is None
            ):
                continue
            try:
                if ConditionalPlanExecutor._matches(
                    branch.condition, outputs, previous_outputs or {}
                ):
                    return branch.next_step
            except (TypeError, ValueError):
                return None
        # An error must be handled by an explicit matching branch. A default
        # success path must not run after an operation failed.
        if failed:
            return None
        return step.otherwise

    @classmethod
    def _matches(
        cls,
        condition: PlanCondition,
        outputs: dict[str, dict[str, object]],
        previous_outputs: dict[str, dict[str, object]] | None = None,
    ) -> bool:
        if condition.source_step not in outputs:
            raise ValueError("condition_source_unavailable")
        exists, actual = cls._read_path(outputs[condition.source_step], condition.path)
        operator = condition.operator
        if operator is ConditionOperator.SAME_AS_PREVIOUS:
            prior_payload = (previous_outputs or {}).get(condition.source_step)
            if prior_payload is None:
                return False
            prior_exists, prior_value = cls._read_path(prior_payload, condition.path)
            return (
                exists
                and prior_exists
                and cls._compatible_types(actual, prior_value)
                and actual == prior_value
            )
        if operator is ConditionOperator.EXISTS:
            return exists
        if operator is ConditionOperator.IS_NULL:
            if not exists:
                raise ValueError("condition_value_missing")
            return actual is None
        if operator is ConditionOperator.IS_TRUE:
            if not exists:
                raise ValueError("condition_value_missing")
            if type(actual) is not bool:
                raise TypeError("boolean_condition_requires_boolean")
            return actual is True
        if operator is ConditionOperator.IS_FALSE:
            if not exists:
                raise ValueError("condition_value_missing")
            if type(actual) is not bool:
                raise TypeError("boolean_condition_requires_boolean")
            return actual is False
        if not exists:
            raise ValueError("condition_value_missing")
        expected = condition.value
        if condition.value_reference is not None:
            source_step, separator, value_path = condition.value_reference.partition(".")
            if not separator or source_step not in outputs:
                raise ValueError("condition_comparison_value_unavailable")
            value_found, expected = cls._read_path(outputs[source_step], value_path)
            if not value_found:
                raise ValueError("condition_comparison_value_missing")
        if type(expected) not in (str, int, float, bool):
            raise TypeError("condition_comparison_requires_scalar")
        if operator is ConditionOperator.EQ:
            if not cls._compatible_types(actual, expected):
                raise TypeError("condition_value_types_do_not_match")
            return actual == expected
        if operator is ConditionOperator.NE:
            if not cls._compatible_types(actual, expected):
                raise TypeError("condition_value_types_do_not_match")
            return actual != expected
        if operator in {
            ConditionOperator.GT,
            ConditionOperator.GTE,
            ConditionOperator.LT,
            ConditionOperator.LTE,
        }:
            if type(actual) not in (int, float) or type(expected) not in (int, float):
                raise TypeError("numeric_condition_requires_numbers")
            return {
                ConditionOperator.GT: actual > expected,
                ConditionOperator.GTE: actual >= expected,
                ConditionOperator.LT: actual < expected,
                ConditionOperator.LTE: actual <= expected,
            }[operator]
        if operator is ConditionOperator.CONTAINS:
            if isinstance(actual, str):
                if not isinstance(expected, str):
                    raise TypeError("string_contains_requires_string")
                return expected in actual
            if isinstance(actual, (list, tuple)):
                return any(
                    cls._compatible_types(item, expected) and item == expected for item in actual
                )
            if isinstance(actual, dict):
                return expected in actual
            raise TypeError("contains_condition_requires_container")
        raise ValueError("condition_operator_unknown")

    @staticmethod
    def _compatible_types(actual: object, expected: object) -> bool:
        scalar_types = (str, int, float, bool)
        if type(actual) not in scalar_types or type(expected) not in scalar_types:
            return False
        numeric_types = (int, float)
        if type(actual) in numeric_types and type(expected) in numeric_types:
            return True
        return type(actual) is type(expected)

    @staticmethod
    def _read_path(value: object, path: str) -> tuple[bool, object]:
        if not _PATH_PATTERN.fullmatch(path):
            raise ValueError("result_path_invalid")
        current = value
        for segment in path.split("."):
            if isinstance(current, dict) and segment in current:
                current = current[segment]
            elif isinstance(current, (list, tuple)) and segment.isdigit():
                index = int(segment)
                if index >= len(current):
                    return False, None
                current = current[index]
            else:
                return False, None
        return True, current

    @classmethod
    def _validate_condition(
        cls,
        condition: PlanCondition,
        current_step: str,
        dominators: dict[str, set[str]],
    ) -> None:
        if not isinstance(condition.operator, ConditionOperator):
            raise ConditionalPlanError("plan_condition_operator_invalid")
        if condition.source_step not in dominators.get(current_step, set()):
            raise ConditionalPlanError("plan_condition_source_not_available")
        if len(condition.path) > 160 or not _PATH_PATTERN.fullmatch(condition.path):
            raise ConditionalPlanError("plan_condition_path_invalid")
        unary_operators = {
            ConditionOperator.EXISTS,
            ConditionOperator.IS_NULL,
            ConditionOperator.IS_TRUE,
            ConditionOperator.IS_FALSE,
            ConditionOperator.SAME_AS_PREVIOUS,
        }
        has_literal = condition.value is not None
        has_reference = condition.value_reference is not None
        if condition.operator in unary_operators:
            if has_literal or has_reference:
                raise ConditionalPlanError("plan_condition_value_not_allowed")
        elif has_literal == has_reference:
            raise ConditionalPlanError("plan_condition_requires_one_comparison_value")
        if has_literal and type(condition.value) not in (str, int, float, bool):
            raise ConditionalPlanError("plan_condition_value_must_be_scalar")
        if condition.value_reference is not None:
            source_step, separator, value_path = condition.value_reference.partition(".")
            if (
                not separator
                or len(condition.value_reference) > 160
                or not _STEP_ID_PATTERN.fullmatch(source_step)
                or not _PATH_PATTERN.fullmatch(value_path)
            ):
                raise ConditionalPlanError("plan_condition_reference_invalid")
            if source_step not in dominators.get(current_step, set()):
                raise ConditionalPlanError("plan_condition_reference_not_available")
        if (
            condition.operator
            in {
                ConditionOperator.GT,
                ConditionOperator.GTE,
                ConditionOperator.LT,
                ConditionOperator.LTE,
            }
            and has_literal
            and type(condition.value) not in (int, float)
        ):
            raise ConditionalPlanError("numeric_condition_requires_number")

    @classmethod
    def _result_references(cls, value: object) -> list[tuple[str, str]]:
        references: list[tuple[str, str]] = []
        if isinstance(value, dict):
            if "$result" in value:
                if set(value) != {"$result"} or not isinstance(value["$result"], str):
                    raise ConditionalPlanError("plan_result_reference_invalid")
                source, separator, path = value["$result"].partition(".")
                if (
                    not separator
                    or not _STEP_ID_PATTERN.fullmatch(source)
                    or not _PATH_PATTERN.fullmatch(path)
                ):
                    raise ConditionalPlanError("plan_result_reference_invalid")
                references.append((source, path))
            elif any(key.startswith("$") for key in value):
                raise ConditionalPlanError("plan_argument_marker_invalid")
            else:
                for nested in value.values():
                    references.extend(cls._result_references(nested))
        elif isinstance(value, list):
            for nested in value:
                references.extend(cls._result_references(nested))
        return references
