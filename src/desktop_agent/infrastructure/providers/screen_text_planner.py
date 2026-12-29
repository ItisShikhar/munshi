"""Tool contract and prompt for navigation from a local OCR map."""

from collections.abc import Callable
from dataclasses import asdict
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from desktop_agent.application.errors import VisualTargetPlanningError
from desktop_agent.application.ocr_context import OcrTargetAmbiguity
from desktop_agent.application.prompt_csv import CSV_EVIDENCE_POLICY, prompt_csv
from desktop_agent.application.screen_text import ScreenTextMap
from desktop_agent.domain.desktop_action import ActionRisk, ExecutionStrategy
from desktop_agent.domain.internal_text import InternalEnglishText
from desktop_agent.domain.screen_capture import VisualTargetProposal
from desktop_agent.infrastructure.prompt_templates import render_prompt


FinishAfterHover = Annotated[
    bool,
    Field(description=(
        "True only for a final hover that points out the already identified item the user "
        "asked to find. Include the answer in companion_message. Leave false for hover to "
        "reveal, inspect, verify an outcome, or prepare a follow-up action."
    )),
]


class _ScreenTextAction(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    element_id: str = Field(pattern=r"^e[1-9][0-9]*$", max_length=8)
    action: Literal["click", "double_click", "right_click", "hover", "scroll_up", "scroll_down"]
    risk: ActionRisk
    expected_change: InternalEnglishText = Field(max_length=240)
    icon_label: str | None = Field(
        default=None,
        max_length=96,
        description="Ranked icon label used to identify this target, when applicable.",
    )
    scroll_amount: Literal["fine", "medium", "coarse"] | None = None
    finish_after_hover: FinishAfterHover = False
    companion_message: str | None = Field(
        default=None,
        min_length=1,
        max_length=200,
        description=(
            "Short user-facing explanation for this action. Optionally wrap key words "
            "in **bold**, for example 'Click the **Performance** tab'."
        ),
    )


class _ScreenTextCompletion(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    summary: str = Field(min_length=1, max_length=500)
    evidence_ids: list[str] = Field(min_length=1, max_length=8)


class ScreenTextHandoff(StrEnum):
    FULL_PLANNER = "full_planner"


class _SnapshotScreenTextAction(_ScreenTextAction):
    snapshot_id: str | None = Field(default=None, max_length=64)


class _SnapshotScreenTextCompletion(_ScreenTextCompletion):
    snapshot_id: str | None = Field(default=None, max_length=64)


def screen_element_tool(*, allow_snapshot_reference: bool = False):
    from langchain_core.tools import tool

    schema = _SnapshotScreenTextAction if allow_snapshot_reference else _ScreenTextAction

    @tool(args_schema=schema)
    def select_screen_element(**_arguments) -> str:
        """Propose an action by map ID. Use snapshot_id for requested descriptions."""
        return "Element proposed for local validation."

    return select_screen_element


def screen_text_completion_tool(*, allow_snapshot_reference: bool = False):
    from langchain_core.tools import tool

    schema = _SnapshotScreenTextCompletion if allow_snapshot_reference else _ScreenTextCompletion

    @tool(args_schema=schema)
    def finish_from_screen_text(**_arguments) -> str:
        """Report completion when current OCR text alone establishes the result."""
        return "Completion proposed from OCR evidence."

    return finish_from_screen_text


def plan_screen_text_target(
    transcript: str,
    goal: str,
    completed_steps: tuple[str, ...],
    screen_text: ScreenTextMap,
    *,
    allow_pointer: bool,
    allow_completion: bool,
    invoke: Callable[..., dict[str, object]],
    allow_full_planner: bool = False,
    allow_desktop_context: bool = False,
    ocr_ambiguity: OcrTargetAmbiguity | None = None,
    environment: dict[str, object] | None = None,
    local_sequence_tool=None,
    local_sequence_policy: str = "",
    accept_local_sequence=None,
) -> VisualTargetProposal | ScreenTextHandoff | None:
    """Return None only when the model explicitly asks for pixels."""
    from langchain_core.messages import HumanMessage, SystemMessage
    from langchain_core.tools import tool

    @tool
    def request_screenshot() -> str:
        """See the current captured surface when the screen map is insufficient."""
        return "Request the current image."

    @tool
    def continue_with_description() -> str:
        """Ask for more planning tools while keeping the current screen as text."""
        return "Continue with the full planner using the screen description."

    @tool
    def request_desktop_context() -> str:
        """Expand from the app to a screen map of the monitors."""
        return "Request a desktop description."

    @tool
    def ask_for_clarification(question: Annotated[str, Field(min_length=1, max_length=500)]) -> str:
        """Ask one question when a user decision is required."""
        return "Clarification requested."

    tools = [request_screenshot, ask_for_clarification]
    if allow_full_planner:
        tools.append(continue_with_description)
    if local_sequence_tool is not None:
        tools.append(local_sequence_tool)
    if allow_desktop_context:
        tools.append(request_desktop_context)
    if allow_pointer and any(row.kind != "unknown" for row in screen_text.elements):
        tools.append(screen_element_tool())
    if allow_completion and any(row.kind == "text" for row in screen_text.elements):
        tools.append(screen_text_completion_tool())
    context = {
        "user_request": transcript,
        "goal": goal,
        "runtime_context": environment or {},
        "recent_actions": [step[:900] for step in completed_steps[-6:]],
        "screen_map": screen_text.for_model(),
    }
    if ocr_ambiguity is not None:
        evidence: dict[str, object] = {
            "candidate_count": ocr_ambiguity.count,
            "target_clicked": False,
            "candidates": (
                [asdict(candidate) for candidate in ocr_ambiguity.candidates]
                or ocr_ambiguity.labels
            ),
        }
        if ocr_ambiguity.plan_choice is not None:
            evidence["plan_choice"] = asdict(ocr_ambiguity.plan_choice)
        context["prior_ocr_ambiguity"] = evidence
    messages = [
        SystemMessage(
            content=CSV_EVIDENCE_POLICY
            + "\n\n"
            + render_prompt("screen_text_system.txt")
            + local_sequence_policy
        ),
        HumanMessage(content=prompt_csv(context)),
    ]

    def decide() -> VisualTargetProposal | ScreenTextHandoff | None:
        call = invoke(tools, messages)
        name, arguments = call.get("name"), call.get("args")
        if name not in {candidate.name for candidate in tools} or not isinstance(arguments, dict):
            raise VisualTargetPlanningError("screen_text_tool_invalid")
        if name in {"request_screenshot", "request_desktop_context", "continue_with_description"}:
            if arguments:
                raise VisualTargetPlanningError("screen_text_handoff_arguments_invalid")
            if name == "request_screenshot":
                return None
            if name == "request_desktop_context":
                return VisualTargetProposal(needs_desktop_context=True)
            return ScreenTextHandoff.FULL_PLANNER
        if name == "ask_for_clarification":
            question = arguments.get("question")
            if (
                set(arguments) == {"question"}
                and isinstance(question, str)
                and 0 < len(question.strip()) <= 500
            ):
                return VisualTargetProposal(
                    execution_strategy=ExecutionStrategy.CLARIFY,
                    message=question.strip(),
                )
            raise VisualTargetPlanningError("screen_text_question_invalid")
        if name == "finish_from_screen_text":
            return finish_from_screen_map(arguments, screen_text)
        if name == "local_action_sequence" and accept_local_sequence is not None:
            return accept_local_sequence(arguments)
        return select_screen_map_element(arguments, screen_text)

    try:
        return decide()
    except VisualTargetPlanningError as exc:
        if exc.failure_code != "screen_text_rejected_target_reselected":
            raise
        context["rejected_action"] = {
            "element_id": exc.details["element_id"],
            "reason": "click_unavailable_after_hit_test",
        }
        messages[1] = HumanMessage(content=prompt_csv(context))
        return decide()


def finish_from_screen_map(arguments: dict[str, object], screen_text: ScreenTextMap):
    try:
        completion = _ScreenTextCompletion.model_validate(arguments)
        evidence = tuple(screen_text.find(item) for item in completion.evidence_ids)
        if (
            not all(row is not None and row.kind in {"text", "icon"} for row in evidence)
            or not any(row is not None and row.kind == "text" for row in evidence)
            or not completion.summary.strip()
        ):
            raise ValueError("completion requires OCR evidence and a summary")
    except ValueError as exc:
        raise VisualTargetPlanningError("screen_text_completion_invalid") from exc
    return VisualTargetProposal(complete=True, message=completion.summary.strip())


def select_screen_map_element(arguments: dict[str, object], screen_text: ScreenTextMap):
    try:
        action = _ScreenTextAction.model_validate(
            {**arguments, "risk": ActionRisk(arguments.get("risk"))}
        )
        element = screen_text.find(action.element_id)
        if element is None or element.kind == "unknown" or not action.expected_change.strip():
            raise ValueError("invalid target or expected change")
    except (TypeError, ValueError) as exc:
        raise VisualTargetPlanningError("screen_text_selection_invalid") from exc
    if element.click_rejection and action.action in {"click", "double_click", "right_click"}:
        raise VisualTargetPlanningError(
            "screen_text_rejected_target_reselected",
            details={"element_id": element.id},
        )
    selected_label = element.text
    if action.icon_label is not None:
        labels = (element.text, *(label for label, _ in element.alternatives))
        selected_label = next(
            (label for label in labels if label.casefold() == action.icon_label.casefold()), ""
        )
        if element.kind != "icon" or not selected_label:
            raise VisualTargetPlanningError("screen_text_icon_label_invalid")
    return VisualTargetProposal(
        screen_index=element.screen_index,
        box_1000=element.box_1000,
        confidence=1.0,
        risk=action.risk,
        description=selected_label[:240],
        companion_message=action.companion_message.strip() if action.companion_message else None,
        action_kind=action.action,
        finish_after_hover=action.action == "hover" and action.finish_after_hover,
        scroll_amount=(
            (action.scroll_amount or "medium") if action.action.startswith("scroll_") else None
        ),
        expected_change=action.expected_change.strip(),
        grounding_method="ocr_first" if element.kind == "text" else "visual_only",
        screen_text_grounded=(element.kind == "text" or element.label_source == "accessibility"),
        screen_icon_label=(
            selected_label
            if element.kind == "icon" and element.label_source != "accessibility"
            else None
        ),
        screen_icon_label_source=(
            element.label_source
            if element.kind == "icon" and element.label_source != "accessibility"
            else None
        ),
    )
