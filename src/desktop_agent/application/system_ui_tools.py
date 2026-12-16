"""Composable local tools for visible operating-system navigation."""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Literal

from pydantic import Field, model_validator

from desktop_agent.application.input_checks import (
    normalize_text,
    text_already_present,
    text_is_authorized,
)
from desktop_agent.application.ports import DesktopUIAutomation
from desktop_agent.application.tool_registry import ToolDefinition, ToolModel, ToolRegistry
from desktop_agent.domain.text_limits import MAX_DESKTOP_TEXT_CHARACTERS
from desktop_agent.domain.text_reference import UserTextReference, resolve_user_text
from desktop_agent.domain.desktop_action import ControlTarget, TextEditMode
from desktop_agent.domain.internal_text import InternalEnglishText


class SurfaceTracker:
    """Track a visible surface reached by this route, independent of foreground focus."""

    def __init__(
        self,
        observer: DesktopUIAutomation,
        is_requested_app: Callable[[tuple[int, int]], bool] | None = None,
        *,
        discover_target: bool = False,
    ) -> None:
        self._observer = observer
        self._is_requested_app = is_requested_app
        self._discover_target = discover_target
        self._anchor: tuple[int, int] | None = None
        self._source: tuple[int, int] | None = None
        self._system_control = False
        self._baseline: set[tuple[int, int]] | None = None
        self._previous_targets: list[tuple[tuple[int, int], bool]] = []
        self._resumed_target: tuple[int, int] | None = None
        self._may_transition = False
        self.identity: tuple[int, int] | None = None
        self.ambiguous = False

    def _visible(self) -> set[tuple[int, int]] | None:
        try:
            return set(self._observer.visible_surface_identities(self._anchor))
        except Exception:
            return None

    def expect_transition(
        self,
        point: tuple[int, int] | None = None,
        *,
        source: tuple[int, int] | None = None,
        system_control: bool = False,
    ) -> None:
        self._anchor = point
        self._source = source or self.identity
        if self._resumed_target != self._source:
            self._resumed_target = None
        self._system_control = system_control
        self._baseline = self._visible()
        self._may_transition = True
        self.ambiguous = False

    def cancel_transition(self) -> None:
        """Discard a transition when the input that could cause it was not dispatched."""
        self._may_transition = False
        self._baseline = None
        self._anchor = None
        self._system_control = False
        self.ambiguous = False

    def resolve(self) -> tuple[int, int] | None:
        if not self._may_transition:
            if self.identity is not None and not self.is_exposed(self.identity):
                return self._restore_previous_target()
            return self.identity or self._resumed_target
        visible = self._visible()
        if visible is None:
            return self.identity or self._resumed_target
        if self._baseline is not None:
            try:
                foreground = self._observer.foreground_identity()
                if (
                    self._is_requested_app
                    and foreground != self._source
                    and self.is_exposed(foreground)
                    and self._is_requested_app(foreground)
                ):
                    self.reset(target=foreground)
                    return foreground
            except Exception:
                foreground = None
            candidates = {
                identity
                for identity in visible - self._baseline
                if self._is_related(identity, foreground) and self.is_exposed(identity)
            }
            self.ambiguous = len(candidates) > 1
            if len(candidates) == 1:
                surface = next(iter(candidates))
                previous = self.identity or self._source
                if previous is not None and previous != surface:
                    self._previous_targets.append((previous, previous == self.identity))
                self.identity = surface
                self._may_transition = False
            elif self.ambiguous:
                return None
        if self.identity is not None and self.identity not in visible:
            return self._restore_previous_target()
        return self.identity or self._resumed_target

    def _is_related(
        self,
        identity: tuple[int, int],
        foreground: tuple[int, int] | None,
    ) -> bool:
        is_tooltip = getattr(self._observer, "surface_is_tooltip", None)
        if callable(is_tooltip):
            try:
                if is_tooltip(identity) is True:
                    return False
            except Exception:
                pass
        if self._source is None or identity[1] == self._source[1]:
            return True
        try:
            return (
                (
                    self._anchor is not None
                    and self._observer.surface_owns_point(identity, self._anchor) is True
                )
                or (
                    foreground == self._source
                    and self._observer.keyboard_surface_identity() == identity
                )
                or (self._observer.surface_owner_identity(identity) == self._source)
            )
        except Exception:
            return False

    def _restore_previous_target(self) -> tuple[int, int] | None:
        self.identity = None
        while self._previous_targets:
            previous, was_surface = self._previous_targets.pop()
            if self.is_exposed(previous):
                self.identity = previous if was_surface else None
                self._resumed_target = None if was_surface else previous
                return previous
        return self._resumed_target

    def reset(self, *, target: tuple[int, int] | None = None) -> None:
        """Clear transient state after an explicit app or window selection."""
        self.identity = None
        self.ambiguous = False
        self._may_transition = False
        self._previous_targets.clear()
        self._resumed_target = target

    def observe(self, identity: tuple[int, int], *, verified_transition: bool = False) -> None:
        if not self.is_exposed(identity):
            return
        if verified_transition and (self._may_transition or self.ambiguous):
            previous = self.identity or self._source
            if previous is not None and previous != identity:
                self._previous_targets.append((previous, previous == self.identity))
            self._may_transition = False
            self.ambiguous = False
            self.identity = identity
        elif self.identity is None and not self.ambiguous:
            self.identity = identity

    @property
    def needs_desktop_capture(self) -> bool:
        return (
            self.ambiguous
            or (self._system_control and self._may_transition)
            or (self._discover_target and self.identity is None and self._resumed_target is None)
        )

    def is_exposed(self, identity: tuple[int, int]) -> bool:
        try:
            left, top, right, bottom = self._observer.window_bounds_for_identity(identity)
            width, height = right - left, bottom - top
            return any(
                self._observer.surface_owns_point(
                    identity, (left + width * x // 4, top + height * y // 4)
                )
                is True
                for x, y in ((2, 2), (1, 1), (3, 1), (1, 3), (3, 3))
            )
        except Exception:
            return False


def _normalized_label(value: str) -> str:
    """Compare UIA labels without treating partial text as an exact control match."""
    return re.sub(r"\s+", " ", value).strip().casefold()


class SystemControlReference(ToolModel):
    """A fresh, locally observed control in a system-owned interface."""

    name: str
    role: str
    automation_id: str
    rectangle: tuple[int, int, int, int]
    process_id: int
    surface_identity: tuple[int, int]
    enabled: bool


class FindSystemControlInput(ToolModel):
    """Find one exact visible label in a supported operating-system surface."""

    surface: Literal["taskbar", "start_menu"]
    query: str | None = Field(default=None, min_length=1, max_length=120)
    role: Literal["Button", "MenuItem", "ListItem", "Edit", "ComboBox"] | None = None

    @model_validator(mode="after")
    def query_or_role_is_required(self) -> FindSystemControlInput:
        if self.query is None and self.role is None:
            raise ValueError("system_control_query_or_role_required")
        return self


class FindSystemControlResult(ToolModel):
    """Report a unique match instead of guessing between similar controls."""

    status: Literal["found", "missing", "ambiguous", "unavailable"]
    surface: Literal["taskbar", "start_menu"]
    query: str | None = None
    control: SystemControlReference | None = None
    candidate_count: int = 0


class SequenceSystemPointerInput(ToolModel):
    """Move or click a locally observed system control with real pointer input."""

    control: SystemControlReference
    action: Literal[
        "hover",
        "click",
        "double_click",
        "right_click",
        "middle_click",
        "scroll_up",
        "scroll_down",
    ]
    description: InternalEnglishText = Field(
        max_length=240,
        description="Describe the intended system control action in English.",
    )


class SequenceSystemPointerResult(ToolModel):
    point: tuple[int, int]
    action: str


class SequenceSystemTextInput(ToolModel):
    """Type authorized request text into the focused system search control."""

    control: SystemControlReference
    text: str | None = Field(default=None, min_length=1, max_length=MAX_DESKTOP_TEXT_CHARACTERS)
    text_reference: UserTextReference | None = None
    mode: Literal["update", "append", "prepend"]

    @model_validator(mode="after")
    def validate_text_choice(self):
        if (self.text is None) == (self.text_reference is None):
            raise ValueError("Provide either text or text_reference.")
        return self


class SequenceSystemTextResult(ToolModel):
    characters_sent: int
    already_present: bool = False


def _control_reference(
    control: ControlTarget, surface_identity: tuple[int, int]
) -> SystemControlReference:
    return SystemControlReference(
        name=control.name,
        role=control.control_type,
        automation_id=control.automation_id,
        rectangle=control.rectangle,
        process_id=control.process_id or surface_identity[1],
        surface_identity=surface_identity,
        enabled=control.enabled,
    )


def _same_control(current: dict[str, object], expected: SystemControlReference) -> bool:
    """Match the live UIA control against the tool's earlier observation."""
    return (
        _normalized_label(str(current.get("name", ""))) == _normalized_label(expected.name)
        and str(current.get("role", "")) == expected.role
        and str(current.get("automation_id", "")) == expected.automation_id
        and tuple(current.get("rectangle", ())) == expected.rectangle
        and current.get("process_id") == expected.process_id
    )


def register_system_ui_navigation(
    registry: ToolRegistry,
    *,
    observer: object,
    pointer: object,
    text_input: object,
) -> None:
    """Register UIA-first, pointer-visible navigation for taskbar and Start."""

    def find(args: FindSystemControlInput, context=None) -> FindSystemControlResult:
        observe = (
            getattr(observer, "observe_system_controls", None)
            if args.surface == "taskbar"
            else getattr(observer, "observe_start_menu", None)
        )
        if not callable(observe):
            return FindSystemControlResult(
                status="unavailable", surface=args.surface, query=args.query
            )
        try:
            tracker = getattr(context, "surface_tracker", None)
            observation = observe()
        except Exception:
            return FindSystemControlResult(
                status="unavailable", surface=args.surface, query=args.query
            )
        if observation is None:
            return FindSystemControlResult(
                status="unavailable", surface=args.surface, query=args.query
            )
        if tracker is not None:
            tracker.observe(
                (observation.handle, observation.process_id),
                verified_transition=args.surface == "start_menu",
            )
        normalized_query = _normalized_label(args.query) if args.query else None
        matches = [
            control
            for control in observation.controls
            if control.enabled
            and (normalized_query is None or _normalized_label(control.name) == normalized_query)
            and (args.role is None or control.control_type == args.role)
        ]
        if len(matches) == 1:
            return FindSystemControlResult(
                status="found",
                surface=args.surface,
                query=args.query,
                control=_control_reference(
                    matches[0], (observation.handle, observation.process_id)
                ),
                candidate_count=1,
            )
        return FindSystemControlResult(
            status="missing" if not matches else "ambiguous",
            surface=args.surface,
            query=args.query,
            candidate_count=len(matches),
        )

    def validate_control(
        control: SystemControlReference,
        context: object | None,
    ) -> tuple[int, int]:
        check_interruption = getattr(context, "check_interruption", None)
        if callable(check_interruption):
            check_interruption()
        left, top, right, bottom = control.rectangle
        if not control.enabled or right <= left or bottom <= top:
            raise ValueError("system_control_unavailable")
        point = ((left + right) // 2, (top + bottom) // 2)
        if not observer.surface_owns_point(control.surface_identity, point):
            raise ValueError("system_control_changed_or_covered")
        current = observer.element_at_point(point)
        if not _same_control(current, control):
            raise ValueError("system_control_changed_or_covered")
        return point

    def pointer_action(
        args: SequenceSystemPointerInput,
        context=None,
    ) -> SequenceSystemPointerResult:
        point = validate_control(args.control, context)
        target = ControlTarget(
            target_id="system-ui-target",
            name=args.control.name,
            control_type=args.control.role,
            automation_id=args.control.automation_id,
            enabled=True,
            rectangle=args.control.rectangle,
        )

        def validate() -> None:
            validate_control(args.control, context)
            tracker = getattr(context, "surface_tracker", None)
            if tracker is not None and args.action != "hover":
                tracker.expect_transition(
                    point,
                    source=args.control.surface_identity,
                    system_control=True,
                )
                validate_control(args.control, context)

        animate = bool(getattr(context, "animate", False))
        if args.action == "hover":
            pointer.move_to(target, animate=animate, validate_after_move=validate)
        elif args.action in {"scroll_up", "scroll_down"}:
            pointer.move_to_and_scroll(
                target,
                wheel_delta=120 if args.action == "scroll_up" else -120,
                animate=animate,
                validate_before_action=validate,
                restore_after_action=False,
            )
        else:
            pointer.move_to_and_click(
                target,
                animate=animate,
                validate_before_click=validate,
                click_count=2 if args.action == "double_click" else 1,
                button={
                    "right_click": "right",
                    "middle_click": "middle",
                }.get(args.action, "left"),
                restore_after_action=False,
            )
        return SequenceSystemPointerResult(point=point, action=args.action)

    def type_text(args: SequenceSystemTextInput, context=None) -> SequenceSystemTextResult:
        plan = getattr(context, "plan", None)
        original = getattr(plan, "original_request", None) or str(getattr(context, "transcript", ""))
        try:
            text = resolve_user_text(args.text, args.text_reference, original)
        except ValueError as exc:
            raise ValueError("system_text_reference_invalid") from exc
        expected_mode = getattr(plan, "text_edit_mode", None)
        application = getattr(plan, "application_reference", None)
        app_search = (
            application
            and getattr(plan, "teaching_mode", False)
            and args.mode == "update"
            and normalize_text(text) == normalize_text(application)
        )
        if (
            expected_mode is None
            or args.mode != expected_mode.value
            or not (
                app_search
                or text_is_authorized(
                    text,
                    original,
                    getattr(plan, "prepared_text", None),
                )
            )
        ):
            raise ValueError("system_text_not_authorized")
        check_interruption = getattr(context, "check_interruption", None)
        if callable(check_interruption):
            check_interruption()
        current = observer.focused_surface_edit(args.control.surface_identity)
        if current is None or not _same_control(current, args.control):
            raise ValueError("system_text_focus_unconfirmed")
        already_present = text_already_present(args.mode, current.get("value"), text)
        sent = 0
        if not already_present:
            tracker = getattr(context, "surface_tracker", None)
            if tracker is not None:
                tracker.expect_transition(source=args.control.surface_identity)
            if not _same_control(
                observer.focused_surface_edit(args.control.surface_identity) or {},
                args.control,
            ):
                raise ValueError("system_text_focus_unconfirmed")
            sent = text_input.type_text(text, mode=TextEditMode(args.mode))
        return SequenceSystemTextResult(
            characters_sent=sent,
            already_present=already_present,
        )

    registry.register(
        ToolDefinition(
            "find_system_control",
            "Find a unique visible control in the taskbar or open Start menu by exact label, "
            "control role, or both. Returns no target when the match is not unique.",
            FindSystemControlInput,
            FindSystemControlResult,
            find,
            planning_safe=True,
            conditional_plan_safe=True,
            requires_capabilities=("ui_automation",),
        )
    )
    registry.register(
        ToolDefinition(
            "sequence_system_pointer",
            "Use the real pointer on a fresh find_system_control result. "
            "This is visible to the user and revalidates the target immediately before dispatch.",
            SequenceSystemPointerInput,
            SequenceSystemPointerResult,
            pointer_action,
            conditional_plan_safe=True,
            invalidates_snapshots=True,
            requires_capabilities=("ui_automation", "pointer_input"),
        )
    )
    registry.register(
        ToolDefinition(
            "sequence_system_text",
            "Type authorized request text into a focused system Edit or ComboBox control "
            "identified by find_system_control.",
            SequenceSystemTextInput,
            SequenceSystemTextResult,
            type_text,
            conditional_plan_safe=True,
            invalidates_snapshots=True,
            requires_capabilities=("ui_automation", "text_input"),
        )
    )
