"""Screenshot-based target grounding and guarded navigation clicks."""

import logging
import re
import time
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor, wait
from contextlib import closing, contextmanager
from contextvars import ContextVar, copy_context
from dataclasses import dataclass, replace
from io import BytesIO
from typing import NamedTuple
from uuid import uuid4

from desktop_agent.application.errors import (
    ActionTargetChanged,
    ScreenCaptureError,
    UserInterruptedPointerMove,
    VisualTargetPlanningError,
)
from desktop_agent.application.hover_visual_change import compare_hover_region
from desktop_agent.application.hybrid_execution import (
    HybridExecutionState,
    append_hybrid_checkpoint,
)
from desktop_agent.application.input_checks import (
    input_window_is_current,
    normalize_text,
    text_already_present,
    text_is_authorized,
)
from desktop_agent.application.ocr_context import OcrTargetAmbiguity, ocr_label_matches_control
from desktop_agent.application.ocr_verification import verify_local_ocr
from desktop_agent.application.ports import (
    DesktopActionPlanner,
    DesktopPointerInput,
    DesktopScreenCapture,
    DesktopTextInput,
    DesktopUIAutomation,
    DesktopWindowManager,
    VoiceRequestDiagnostics,
)
from desktop_agent.application.previous_pointer_context import (
    PreviousPointerAction,
    add_coordinate_grid,
    prepare_pointer_context,
)
from desktop_agent.application.prompt_csv import bounded_prompt_csv
from desktop_agent.application.screen_description import describe_capture
from desktop_agent.application.screen_text import (
    ScreenMapData,
    ScreenTextMap,
    build_screen_text_map,
)
from desktop_agent.application.snapshot_tools import snapshot_screen
from desktop_agent.application.system_ui_tools import SurfaceTracker
from desktop_agent.application.visual_change_context import (
    prepare_visual_change_context,
    resize_previous_screen,
)
from desktop_agent.application.window_tool_session import window_tool_session
from desktop_agent.application.window_visibility import (
    fit_window_to_display,
    target_is_on_display,
    window_is_fully_visible,
)
from desktop_agent.domain.text_limits import MAX_DESKTOP_TEXT_CHARACTERS
from desktop_agent.domain.desktop_action import (
    DEFAULT_SETTLE_WAIT_SECONDS,
    MAX_SETTLE_WAIT_SECONDS,
    MIN_SETTLE_WAIT_SECONDS,
    ActionRisk,
    ControlTarget,
    RequestIntent,
    RequestPlan,
)
from desktop_agent.domain.screen_capture import (
    MIN_VISUAL_TARGET_CONFIDENCE,
    CapturedScreen,
    VisualImageContext,
    VisualTargetProposal,
)
from desktop_agent.domain.voice_request import explicit_click_label
from desktop_agent.i18n import PRODUCT_NAME, translate
from desktop_agent.infrastructure.prompt_templates import render_prompt_section


def _icon_edge_similarity(original, current):
    """Compare glyph edges, tolerating uniform hover-color changes in the background."""
    import numpy as np

    if original.size != current.size or min(original.size) < 6:
        return None

    def edges(image):
        with image.convert("L") as gray:
            pixels = np.asarray(gray, dtype=np.float32)
        dx = np.diff(pixels, axis=1).ravel()
        dy = np.diff(pixels, axis=0).ravel()
        return np.concatenate((dx, dy))

    first, second = edges(original), edges(current)
    first_norm, second_norm = np.linalg.norm(first), np.linalg.norm(second)
    if first_norm < 40 or second_norm < 40:
        return None
    return float(np.dot(first, second) / (first_norm * second_norm))


_DISPATCH_CAPTURE_TIMEOUT_SECONDS = 5.0

_dispatch_capture_workers = ThreadPoolExecutor(
    max_workers=2,
    thread_name_prefix="dispatch-capture",
)

_TEXT_CLICK_ROLES = frozenset(
    {
        "button",
        "checkbox",
        "combobox",
        "dataitem",
        "edit",
        "hyperlink",
        "listitem",
        "menuitem",
        "radiobutton",
        "splitbutton",
        "tabitem",
        "treeitem",
    }
)


@dataclass(frozen=True, slots=True)
class _RejectedTextTarget:
    identity: tuple[int, int]
    point: tuple[int, int]
    label: str
    reason: str


class _VisualDecision(NamedTuple):
    screens: tuple[CapturedScreen, ...]
    target_identity: tuple[int, int]
    target_bounds: tuple[int, int, int, int]
    capture_foreground_identity: tuple[int, int]
    proposal: VisualTargetProposal
    surface_focus: dict[str, object] | None = None
    target_unresolved: bool = False
    described_snapshot: tuple[str, ScreenMapData] | None = None


class _PointerDispatchResult(NamedTuple):
    origin: tuple[int, int]
    target: tuple[int, int]


class _ScreenshotGeometryChanged(ActionTargetChanged):
    """Signal that a fresh screenshot is needed before a planned click."""

    def __init__(
        self,
        reason: str,
        *,
        details: dict[str, object] | None = None,
    ) -> None:
        super().__init__(reason)
        self.pointer_route_started = False
        self.details = details or {}


def _post_action_settle(proposal: VisualTargetProposal) -> tuple[float, str]:
    """Apply local wait bounds to the planner's optional settling hint."""
    suggested = proposal.post_action_wait_seconds
    if suggested is None:
        return DEFAULT_SETTLE_WAIT_SECONDS, "default"
    return (
        min(MAX_SETTLE_WAIT_SECONDS, max(MIN_SETTLE_WAIT_SECONDS, suggested)),
        "model",
    )


def _visible_window_bounds(
    bounds: tuple[int, int, int, int],
    displays: tuple[tuple[int, int, int, int], ...],
) -> tuple[int, int, int, int] | None:
    """Bound the visible intersections without changing virtual-desktop coordinates."""
    intersections = [
        (max(bounds[0], left), max(bounds[1], top), min(bounds[2], right), min(bounds[3], bottom))
        for left, top, right, bottom in displays
        if max(bounds[0], left) < min(bounds[2], right)
        and max(bounds[1], top) < min(bounds[3], bottom)
    ]
    if not intersections:
        return None
    return (
        min(r[0] for r in intersections),
        min(r[1] for r in intersections),
        max(r[2] for r in intersections),
        max(r[3] for r in intersections),
    )


def _display_containing_point(
    displays: tuple[tuple[int, int, int, int], ...],
    point: tuple[int, int],
) -> tuple[int, int, int, int] | None:
    """Return the one display that contains a physical pointer position."""
    x, y = point
    return next(
        (
            bounds
            for bounds in displays
            if bounds[0] <= x < bounds[2] and bounds[1] <= y < bounds[3]
        ),
        None,
    )


class ScreenshotActionGrounder:
    """Ground navigation steps using the smallest fresh capture that preserves context."""

    _REPEATED_TARGET_TOLERANCE_PIXELS = 16
    _HOVER_DWELL_MS = 400

    def __init__(
        self,
        *,
        observer: DesktopUIAutomation,
        planner: DesktopActionPlanner,
        pointer: DesktopPointerInput,
        text_input: DesktopTextInput,
        screen_capture: DesktopScreenCapture,
        window_manager: DesktopWindowManager,
        diagnostics: VoiceRequestDiagnostics,
        visual_cursor_presenter: Callable[[tuple[tuple[int, int], tuple[int, int]], bool], None],
        guided_step_limit_provider: Callable[[], int] | None = None,
        local_plan_execution_limit_provider: Callable[[], int] | None = None,
        local_plan_step_limit_provider: Callable[[], int] | None = None,
        previous_pointer_context_provider: Callable[[], str] | None = None,
        include_previous_visual_state_provider: Callable[[], bool] | None = None,
        coordinate_grid_enabled_provider: Callable[[], bool] | None = None,
        screen_text_first_enabled_provider: Callable[[], bool] | None = None,
        screen_map_text_limit_provider: Callable[[], int] | None = None,
        focused_click_grounding_enabled_provider: Callable[[], bool] | None = None,
        foreground_activator: Callable[..., bool] | None = None,
        local_media_verifier: Callable[[RequestPlan], bool] | None = None,
        media_poll_settings_provider: Callable | None = None,
        automation_limits_provider: Callable | None = None,
        process_audio_observer: Callable | None = None,
        tool_registry=None,
    ) -> None:
        self._observer = observer
        if tool_registry is None:
            from desktop_agent.application.tool_registry import (
                ToolRegistry,
                register_change_wait,
                register_display_inspection,
                register_keyboard_actions,
                register_point_inspection,
                register_pointer_actions,
                register_region_inspection,
                register_text_input,
                register_window_capture,
                register_window_inspection,
                register_window_observation,
                register_window_ocr,
            )

            tool_registry = ToolRegistry()
            register_point_inspection(tool_registry, observer)
            register_window_capture(tool_registry, screen_capture)
            register_region_inspection(tool_registry, screen_capture)
            register_window_inspection(tool_registry, screen_capture)
            register_display_inspection(tool_registry, screen_capture)
            register_change_wait(tool_registry)
            register_window_observation(
                tool_registry,
                window_manager=window_manager,
                screen_capture=screen_capture,
                diagnostics=diagnostics,
                automation_limits_provider=automation_limits_provider,
            )
            register_window_ocr(tool_registry, screen_capture)
            from desktop_agent.application.snapshot_tools import register_snapshot_tools

            register_snapshot_tools(
                tool_registry, screen_capture, observer=observer, diagnostics=diagnostics
            )
            register_text_input(tool_registry, text_input)
            register_keyboard_actions(tool_registry, text_input)
            register_pointer_actions(tool_registry, pointer)
        self._tool_registry = tool_registry
        self._planner = planner
        self._pointer = pointer
        self._text_input = text_input
        self._screen_capture = screen_capture
        self._window_manager = window_manager
        self._diagnostics = diagnostics
        self._visual_cursor_presenter = visual_cursor_presenter
        self._guided_step_limit_provider = guided_step_limit_provider
        self._local_plan_execution_limit_provider = local_plan_execution_limit_provider
        self._local_plan_step_limit_provider = local_plan_step_limit_provider
        self._previous_pointer_context_provider = previous_pointer_context_provider
        self._include_previous_visual_state_provider = include_previous_visual_state_provider
        self._coordinate_grid_enabled_provider = coordinate_grid_enabled_provider
        self._screen_text_first_enabled_provider = screen_text_first_enabled_provider
        self._screen_map_text_limit_provider = screen_map_text_limit_provider
        self._focused_click_grounding_enabled_provider = focused_click_grounding_enabled_provider
        self._foreground_activator = foreground_activator
        self._local_media_verifier = local_media_verifier
        self._media_poll_settings_provider = media_poll_settings_provider
        self._automation_limits_provider = automation_limits_provider
        self._process_audio_observer = process_audio_observer
        self._foreground_change_callback: ContextVar[Callable[[tuple[int, int]], None] | None] = (
            ContextVar("screenshot_foreground_change_callback", default=None)
        )
        self._foreground_retry_count: ContextVar[int] = ContextVar(
            "screenshot_foreground_retry_count", default=9
        )
        self._activation_pointer_settings: ContextVar[tuple[bool, bool]] = ContextVar(
            "screenshot_activation_pointer_settings", default=(True, True)
        )
        self._window_adjustment: ContextVar[dict | None] = ContextVar(
            "screenshot_window_adjustment", default=None
        )
        self._surface_tracker: ContextVar[SurfaceTracker | None] = ContextVar(
            "screenshot_surface_tracker", default=None
        )

    def _tracks_surface(self, identity: tuple[int, int]) -> bool:
        tracker = self._surface_tracker.get()
        return tracker is not None and tracker.identity == identity

    @contextmanager
    def track_surfaces(self, tracker: SurfaceTracker | None):
        """Bind the request tracker for local tools that share visual dispatch."""
        token = self._surface_tracker.set(tracker)
        try:
            yield
        finally:
            self._surface_tracker.reset(token)

    def _keyboard_target_is_current(self, decision: _VisualDecision) -> bool:
        identity = decision.target_identity
        if self._tracks_surface(identity):
            return (
                self._observer.keyboard_surface_identity() == identity
                and self._observer.window_bounds_for_identity(identity) == decision.target_bounds
            )
        return decision.capture_foreground_identity == identity and input_window_is_current(
            self._observer,
            identity,
            decision.target_bounds,
        )

    def _focused_surface_edit(self, identity: tuple[int, int]) -> dict[str, object] | None:
        try:
            return self._observer.focused_surface_edit(identity)
        except Exception:
            return None

    def _focused_edit_for_point(
        self,
        identity: tuple[int, int],
        point: tuple[int, int],
    ) -> dict[str, object] | None:
        if not self._tracks_surface(identity):
            read_focus = getattr(self._observer, "focused_text_control_at_point", None)
            return read_focus(point, identity) if callable(read_focus) else None
        field = self._focused_surface_edit(identity)
        bounds = self._rect_tuple(field.get("rectangle")) if field else None
        if bounds and bounds[0] <= point[0] < bounds[2] and bounds[1] <= point[1] < bounds[3]:
            return field
        return None

    def _dispatch_focused_text(self, text, mode, initial_focus, read_focus, can_type):
        if initial_focus.get("native_handle") is None:
            return self._tool_registry.call("type_text", {"text": text, "mode": mode.value}).characters_sent

        from desktop_agent.application.usage_context import check_request_cancelled

        def verify_editor():
            check_request_cancelled()
            current = read_focus()
            if (
                current is None
                or not can_type()
                or any(current.get(field) != initial_focus.get(field)
                       for field in ("native_handle", "native_document", "document_length", "rectangle"))
                or (mode.value == "update" and current.get("document_length") != 0)
            ):
                raise ActionTargetChanged("native_editor_focus_or_document_changed")

        verify_editor()
        return self._text_input.type_text(text, mode=mode, preflight=verify_editor)

    def _automation_limit(self, name: str):
        if self._automation_limits_provider is None:
            from desktop_agent.domain.settings import AutomationLimits

            return getattr(AutomationLimits(), name)
        return getattr(self._automation_limits_provider(), name)

    def _focused_grounding_enabled(self) -> bool:
        if self._focused_click_grounding_enabled_provider is None:
            return False
        try:
            return bool(self._focused_click_grounding_enabled_provider())
        except (OSError, TypeError, ValueError):
            return False

    def handle_request(
        self,
        *,
        transcript: str,
        plan: RequestPlan,
        api_key: str,
        model_id: str,
        request_id: str,
        expected_foreground_identity: tuple[int, int] | None,
        pointer_animation_enabled: bool,
        use_native_cursor: bool,
        screenshot_foreground_retry_count: int = 9,
        initial_capture_delay_seconds: float = 0.0,
        foreground_change_callback: Callable[[tuple[int, int]], None] | None = None,
        execution_state: HybridExecutionState | None = None,
    ) -> tuple[str, tuple[tuple[int, int], tuple[int, int]] | None]:
        """Run one screenshot task with request-scoped focus-change tracking."""
        token = self._foreground_change_callback.set(foreground_change_callback)
        retry_token = self._foreground_retry_count.set(max(0, screenshot_foreground_retry_count))
        pointer_token = self._activation_pointer_settings.set(
            (pointer_animation_enabled, use_native_cursor)
        )
        adjustment_token = self._window_adjustment.set({})
        surface_token = self._surface_tracker.set(
            execution_state.surface_tracker if execution_state is not None else None
        )
        from desktop_agent.application.window_tool_session import (
            WindowToolSession,
            window_tool_session,
        )

        window_session = window_tool_session.get()
        owns_window_session = window_session is None
        if owns_window_session:
            window_session = WindowToolSession(self._window_manager)
        window_session_token = window_tool_session.set(window_session)
        try:
            try:
                return self._handle_request(
                    transcript=transcript,
                    plan=plan,
                    api_key=api_key,
                    model_id=model_id,
                    request_id=request_id,
                    expected_foreground_identity=expected_foreground_identity,
                    pointer_animation_enabled=pointer_animation_enabled,
                    use_native_cursor=use_native_cursor,
                    initial_capture_delay_seconds=initial_capture_delay_seconds,
                    execution_state=execution_state,
                )
            except VisualTargetPlanningError as exc:
                failure_code = getattr(exc, "failure_code", "")
                if failure_code == "strict_schema_endpoint_unavailable":
                    return translate(
                        "error.planner_strict_schema_unavailable",
                        model_id=model_id,
                    ), None
                if failure_code == "strict_tool_schema_invalid":
                    return translate(
                        "error.planner_strict_schema_invalid",
                        model_id=model_id,
                    ), None
                raise
        finally:
            try:
                self._restore_adjusted_window(request_id)
            finally:
                self._window_adjustment.reset(adjustment_token)
                self._surface_tracker.reset(surface_token)
            self._foreground_change_callback.reset(token)
            self._foreground_retry_count.reset(retry_token)
            self._activation_pointer_settings.reset(pointer_token)
            if owns_window_session:
                window_session.close()
            window_tool_session.reset(window_session_token)

    def _restore_adjusted_window(self, request_id: str) -> None:
        adjustment = self._window_adjustment.get()
        if not adjustment:
            return
        try:
            identity = adjustment["identity"]
            current = self._observer.window_bounds_for_identity(identity)
            if current != adjustment["adjusted"]:
                self._diagnostics.record_event(
                    request_id,
                    "window_restore_skipped",
                    reason="window_changed",
                    expected_bounds=adjustment["adjusted"],
                    current_bounds=current,
                )
                return
            restored = self._window_manager.set_window_bounds(
                identity,
                current,
                adjustment["original"],
            )
            self._diagnostics.record_event(
                request_id,
                "window_restore_completed",
                requested_bounds=adjustment["original"],
                actual_bounds=restored,
            )
        except Exception as exc:
            self._diagnostics.record_event(
                request_id,
                "window_restore_failed",
                exception_type=type(exc).__name__,
                reason=str(exc)[:300],
            )

    def _expose_offscreen_target(
        self,
        identity: tuple[int, int],
        bounds: tuple[int, int, int, int],
        point: tuple[int, int],
        request_id: str,
        step_number: int,
    ) -> tuple[int, int, int, int] | None:
        displays = self._screen_capture.display_bounds()
        if target_is_on_display(point, displays):
            return
        adjustment = self._window_adjustment.get()
        if adjustment is None or adjustment:
            raise ActionTargetChanged("offscreen_target_could_not_be_exposed")
        try:
            desired = fit_window_to_display(bounds, displays)
            actual = self._window_manager.set_window_bounds(identity, bounds, desired)
            adjustment.update(identity=identity, original=bounds, adjusted=actual)
            self._diagnostics.record_event(
                request_id,
                "offscreen_window_adjusted",
                step_number=step_number,
                target=point,
                original_bounds=bounds,
                requested_bounds=desired,
                actual_bounds=actual,
            )
        except Exception as exc:
            self._diagnostics.record_event(
                request_id,
                "offscreen_window_adjustment_failed",
                step_number=step_number,
                target=point,
                exception_type=type(exc).__name__,
                reason=str(exc)[:300],
            )
            raise ActionTargetChanged("offscreen_window_adjustment_failed") from exc
        return actual

    def _run_uia_first(self, transcript, plan, identity, api_key, model_id, request_id, execution_state):
        """Try a bounded native continuation before asking for pixels."""
        from desktop_agent.application.request_steering import SteeringPending, check_for_steering
        from desktop_agent.application.usage_context import check_request_cancelled

        session = window_tool_session.get()
        observe = getattr(type(self._observer), "observe_control_tree", None)
        decide = getattr(type(self._planner), "plan_accessible_action", None)
        if (
            session is None or session.selected_capture_window is not None
            or plan.needs_desktop or plan.teaching_mode
            or not callable(observe) or not callable(decide)
            or not self._tool_registry.capability_available("ui_automation")
            or identity in session.uia_preflight_windows
        ):
            return None
        session.uia_preflight_windows.add(identity)
        completed = execution_state.completed_steps if execution_state is not None else []
        goal = plan.target_description or transcript
        typed = False
        progressed = False
        used = set()
        for _ in range(4):
            check_request_cancelled()
            check_for_steering(completed)
            if execution_state is not None and execution_state.execution_limit_for_next_graph() == 0:
                break
            try:
                if self._observer.foreground_identity() != identity:
                    break
                prepared = plan.prepared_text
                allow_text = bool(
                    prepared and not typed and plan.text_edit_mode.value == "update"
                    and text_is_authorized(prepared, plan.original_request or transcript, prepared)
                    and len(prepared) <= MAX_DESKTOP_TEXT_CHARACTERS
                )
                label = explicit_click_label(transcript) if plan.intent is RequestIntent.CLICK else None
                local_target = self._observer.find_named_control(identity, label) if label and not progressed else None
                if local_target is not None:
                    target, summary = local_target, None
                    action = "focus" if target.control_type in {"Edit", "ComboBox"} else "invoke"
                else:
                    controls = {
                        f"c{i}": (control, group)
                        for i, (control, group) in enumerate(observe(self._observer, identity, goal), 1)
                        if control.name or control.automation_id
                    }
                    if not controls:
                        break
                    proposal = decide(
                        self._planner, transcript, [
                            {"id": key, "name": control.name, "role": control.control_type,
                             "automation_id": control.automation_id, "group": group}
                            for key, (control, group) in controls.items()
                        ], completed[-8:], allow_text, api_key, model_id,
                    )
                    if proposal is None or proposal.action == "visual_fallback" or proposal.control_id not in controls:
                        break
                    target = controls[proposal.control_id][0]
                    action, summary = proposal.action, proposal.summary
                check_request_cancelled()
                check_for_steering(completed)
                if action == "finish":
                    if (
                        summary and summary.strip() and target.name
                        and not plan.playback_is_complete_goal
                        and self._observer._validate_native_tree_target(target.target_id, identity) is None
                    ):
                        return summary.strip(), None
                    break
                if action == "type" and not allow_text:
                    break
                native = "focus" if action in {"type", "focus"} else "invoke"
                key = (target.target_id, action)
                if key in used or not self._observer.prepare_tree_action(target.target_id, identity, native):
                    break
            except (SteeringPending, UserInterruptedPointerMove):
                raise
            except Exception as exc:
                self._diagnostics.record_event(request_id, "uia_preflight_unavailable", error_type=type(exc).__name__)
                break

            used.add(key)
            typing_started = False
            try:
                self._observer.perform_tree_action(target.target_id, identity, native)
                if action == "type":
                    def validate_focus():
                        check_request_cancelled()
                        check_for_steering(completed)
                        if not self._observer.tree_target_has_focus(target.target_id, identity):
                            raise ActionTargetChanged("accessible_focus_unconfirmed")

                    validate_focus()
                    typing_started = True
                    self._text_input.type_text(prepared, mode=plan.text_edit_mode, preflight=validate_focus)
                    typed = True
            except (SteeringPending, UserInterruptedPointerMove):
                raise
            except Exception as exc:
                self._diagnostics.record_event(request_id, "uia_preflight_dispatch_unconfirmed", error_type=type(exc).__name__)
                if native == "focus" and not typing_started:
                    break
                return translate("error.sequence_input_uncertain"), None
            session.snapshots.clear()
            progressed = True
            completed.append(f"Native UIA {action} dispatched for {target.name!r} ({target.control_type}).")
            if execution_state is not None:
                execution_state.local_tool_calls_used += 1
                if execution_state.guided_task:
                    execution_state.guide_steps_used += 1
            self._diagnostics.record_event(request_id, "uia_preflight_action_completed", action=action, role=target.control_type)
            if plan.intent is RequestIntent.CLICK and action in {"invoke", "focus"}:
                return plan.success_message or translate("The requested action was completed."), None
        self._diagnostics.record_event(request_id, "uia_preflight_visual_fallback", progressed=progressed)
        return None

    def _handle_request(
        self,
        *,
        transcript: str,
        plan: RequestPlan,
        api_key: str,
        model_id: str,
        request_id: str,
        expected_foreground_identity: tuple[int, int] | None,
        pointer_animation_enabled: bool,
        use_native_cursor: bool,
        initial_capture_delay_seconds: float = 0.0,
        execution_state: HybridExecutionState | None = None,
    ) -> tuple[str, tuple[tuple[int, int], tuple[int, int]] | None]:
        """Try native controls before entering screenshot grounding."""
        if expected_foreground_identity is None:
            self._diagnostics.record_event(request_id, "screenshot_initial_foreground_missing")
            return "Munshi could not identify the active app, so it did nothing.", None
        result = self._run_uia_first(
            transcript, plan, expected_foreground_identity, api_key, model_id, request_id, execution_state,
        )
        if result is not None:
            return result
        self._diagnostics.record_event(
            request_id,
            "visual_planning_started",
            model_id=model_id,
            decision_models_enabled=self._tool_registry.ocr_decisions_available(),
            visual_only=True,
            ui_automation_enabled=False,
        )
        if initial_capture_delay_seconds > 0:
            delay_seconds = min(initial_capture_delay_seconds, 5.0)
            self._diagnostics.record_event(
                request_id,
                "screenshot_initial_settle_started",
                delay_ms=round(delay_seconds * 1_000),
            )
            time.sleep(delay_seconds)
            self._diagnostics.record_event(
                request_id,
                "screenshot_initial_settle_completed",
                delay_ms=round(delay_seconds * 1_000),
            )
        if plan.intent is RequestIntent.GUIDE:
            return self._run_guided_task(
                transcript=transcript,
                plan=plan,
                api_key=api_key,
                model_id=model_id,
                request_id=request_id,
                expected_foreground_identity=expected_foreground_identity,
                pointer_animation_enabled=pointer_animation_enabled,
                use_native_cursor=use_native_cursor,
                execution_state=execution_state,
            )

        cursor_origin: tuple[int, int] | None = None
        origin: tuple[int, int] | None = None
        geometry_feedback = list(
            execution_state.completed_steps if execution_state is not None else ()
        )
        if execution_state is not None:
            geometry_feedback.append(execution_state.record_local_budget_state())
        rejected_text_targets: list[_RejectedTextTarget] = []
        for geometry_attempt in range(self._automation_limit("geometry_replans") + 1):
            from desktop_agent.application.request_steering import check_for_steering

            check_for_steering(geometry_feedback)
            decision = self._capture_and_plan_with_retries(
                transcript=transcript,
                plan=plan,
                completed_steps=tuple(geometry_feedback),
                api_key=api_key,
                model_id=model_id,
                request_id=request_id,
                step_number=1,
                expected_foreground_identity=expected_foreground_identity,
                allow_completion=False,
                geometry_replan=geometry_attempt,
                ocr_ambiguity=execution_state.ocr_ambiguity if execution_state else None,
                rejected_text_targets=rejected_text_targets,
            )
            check_for_steering(geometry_feedback)
            check_interruption = getattr(self._pointer, "check_interruption", None)
            if callable(check_interruption):
                try:
                    check_interruption()
                except UserInterruptedPointerMove:
                    return "Munshi stopped because the action was interrupted.", None
            if decision is None:
                return (
                    "Munshi could not prepare a safe target from the captured displays. "
                    "No action was performed. Check the request diagnostics.",
                    None,
                )

            screens = decision.screens
            observed_identity = decision.target_identity
            proposal = decision.proposal
            if proposal.message:
                self._diagnostics.record_event(
                    request_id,
                    "screenshot_target_clarification_requested",
                )
                return proposal.message, None
            screen = self._selected_screen(screens, proposal)
            point = self._target_point(screen, proposal) if screen is not None else None
            if point is None:
                self._diagnostics.record_event(request_id, "screenshot_target_rejected")
                return (
                    "I could not choose a visible control confidently. No action was performed.",
                    None,
                )
            if decision.target_unresolved:
                selected = self._window_for_desktop_target(screen, proposal, point, None)
                if selected is None:
                    return translate("error.interaction_surface_unconfirmed"), None
                expected_foreground_identity = selected
                tracker = self._surface_tracker.get()
                tracker.reset(target=selected)
                tracker.observe(selected)
                geometry_feedback.append(
                    "The visible control's window was identified. Reassess its fresh screen."
                )
                continue
            try:
                if (
                    not self._tracks_surface(observed_identity)
                    and self._focused_grounding_enabled()
                    and not proposal.screen_text_grounded
                    and not proposal.screen_icon_label
                    and proposal.action_kind
                    in {"click", "double_click", "right_click", "middle_click"}
                ):
                    grid_enabled = False
                    if self._coordinate_grid_enabled_provider is not None:
                        try:
                            grid_enabled = bool(self._coordinate_grid_enabled_provider())
                        except (OSError, TypeError, ValueError):
                            pass
                    screen, proposal = self._refine_click_target(
                        screen=screen,
                        proposal=proposal,
                        transcript=transcript,
                        plan=plan,
                        completed_steps=tuple(geometry_feedback),
                        api_key=api_key,
                        model_id=model_id,
                        request_id=request_id,
                        step_number=1,
                        target_identity=observed_identity,
                        window_bounds=decision.target_bounds,
                        grid_enabled=grid_enabled,
                    )
                    point = self._target_point(screen, proposal)
                    if point is None:
                        raise _ScreenshotGeometryChanged("focused_target_invalid")
                    decision = decision._replace(capture_foreground_identity=observed_identity)
                dispatch = self._dispatch_click(
                    request_id=request_id,
                    step_number=1,
                    point=point,
                    description=proposal.description,
                    proposal=proposal,
                    transcript=transcript,
                    plan=plan,
                    api_key=api_key,
                    screen=screen,
                    expected_foreground_identity=observed_identity,
                    expected_window_bounds=decision.target_bounds,
                    capture_foreground_identity=decision.capture_foreground_identity,
                    pointer_animation_enabled=pointer_animation_enabled,
                    use_native_cursor=use_native_cursor,
                    cursor_origin=cursor_origin,
                )
                origin, point = dispatch
                break
            except _ScreenshotGeometryChanged as exc:
                self._remember_text_rejection(
                    rejected_text_targets, observed_identity, proposal, point, exc
                )
                if exc.details.get("hover_completed"):
                    geometry_feedback.append(
                        f"Hovered {proposal.description!r}; the follow-up action is unconfirmed. "
                        "Reassess the current interface before acting."
                    )
                geometry_feedback.append(
                    f"The previous target {proposal.description!r} at {point} could not be clicked "
                    f"because the window or target changed ({str(exc)[:120]}). Reassess the fresh view."
                )
                self._diagnostics.record_event(
                    request_id,
                    "screenshot_target_context_changed_before_click",
                    step_number=1,
                    geometry_attempt=geometry_attempt + 1,
                    max_geometry_replans=self._automation_limit("geometry_replans"),
                    reason=str(exc),
                    **exc.details,
                )
                if exc.pointer_route_started:
                    cursor_origin = point
                if geometry_attempt == self._automation_limit("geometry_replans"):
                    message = (
                        "Another window covers the requested app at the selected click point. "
                        "Move the target into view and try again. No click was sent."
                        if str(exc) == "target_not_topmost_at_click_point"
                        else "The window or display kept changing while Munshi prepared the click. "
                        "I stopped without clicking. Try the request again."
                    )
                    return (
                        message,
                        None,
                    )
                continue
            except UserInterruptedPointerMove as exc:
                self._diagnostics.record_event(
                    request_id,
                    "action_cancelled_by_pointer_movement",
                    reason=str(exc),
                )
                return (
                    "I stopped because pointer movement, mouse input, or Escape interrupted the action. "
                    "No click was sent.",
                    None,
                )
            except ActionTargetChanged:
                self._diagnostics.record_event(
                    request_id,
                    "screenshot_target_context_unavailable_before_click",
                )
                return (
                    "Munshi could not confirm that the target window was safe to click. "
                    "No action was performed.",
                    None,
                )
            except Exception as exc:
                failure_details: dict[str, object] = {
                    "exception_type": type(exc).__name__,
                    "target_x": point[0],
                    "target_y": point[1],
                }
                for attribute, event_field in (
                    ("failure_stage", "failure_stage"),
                    ("cursor_movement_failed", "cursor_movement_failed"),
                    ("origin_position", "pointer_origin"),
                    ("target_position", "pointer_target"),
                ):
                    value = getattr(exc, attribute, None)
                    if value is not None:
                        failure_details[event_field] = value
                self._diagnostics.record_event(
                    request_id,
                    "screenshot_click_failed",
                    **failure_details,
                )
                return translate("error.screen_action_unconfirmed"), None

        if origin is None:
            return translate("error.target_click_unconfirmed"), None

        self._record_click(
            request_id=request_id,
            step_number=1,
            proposal=proposal,
            screen=screen,
            target_window_bounds=decision.target_bounds,
            origin=origin,
            point=point,
            use_native_cursor=use_native_cursor,
            event="screenshot_click_dispatched",
        )
        try:
            post_click_identity = self._observer.foreground_identity()
        except Exception:
            self._diagnostics.record_event(
                request_id,
                "screenshot_click_post_action_observation_failed",
                click_count=1,
            )
            return (
                "I clicked the control, but could not inspect the screen afterward. "
                "The result is unconfirmed.",
                None,
            )
        tracker = self._surface_tracker.get()
        if tracker is not None:
            resolved = tracker.resolve()
            if tracker.ambiguous:
                return translate("error.interaction_surface_unconfirmed"), None
            verification_identity = resolved or observed_identity
        else:
            verification_identity = post_click_identity
        foreground_changed = post_click_identity[1] != observed_identity[1]
        if foreground_changed:
            self._diagnostics.record_event(
                request_id,
                "screenshot_click_foreground_process_changed",
                click_count=1,
                expected_identity=observed_identity,
                current_identity=post_click_identity,
                verification_only=True,
            )
        return self._verify_direct_click(
            transcript=transcript,
            plan=plan,
            api_key=api_key,
            model_id=model_id,
            request_id=request_id,
            expected_foreground_identity=verification_identity,
            pointer_animation_enabled=pointer_animation_enabled,
            use_native_cursor=use_native_cursor,
            completed_steps=[proposal.description],
            previous_point=point,
            cursor_origin=point,
            allow_retry=not foreground_changed,
        )

    def _verify_direct_click(
        self,
        *,
        transcript: str,
        plan: RequestPlan,
        api_key: str,
        model_id: str,
        request_id: str,
        expected_foreground_identity: tuple[int, int],
        pointer_animation_enabled: bool,
        use_native_cursor: bool,
        completed_steps: list[str],
        previous_point: tuple[int, int],
        cursor_origin: tuple[int, int],
        allow_retry: bool = True,
    ) -> tuple[str, tuple[tuple[int, int], tuple[int, int]] | None]:
        """Check the visible result and allow only bounded, freshly grounded retries."""
        current_identity = expected_foreground_identity
        click_count = 1
        geometry_replans = 0
        rejected_text_targets: list[_RejectedTextTarget] = []
        self._diagnostics.record_event(
            request_id,
            "screenshot_click_verification_started",
            click_count=click_count,
            max_click_attempts=self._automation_limit("direct_click_attempts"),
        )

        while True:
            tracker = self._surface_tracker.get()
            if tracker is not None:
                surface = tracker.resolve()
                if tracker.ambiguous:
                    return translate("error.interaction_surface_unconfirmed"), None
                if surface is not None:
                    current_identity = surface
            decision = self._capture_and_plan_with_retries(
                transcript=transcript,
                plan=plan,
                completed_steps=tuple(completed_steps),
                api_key=api_key,
                model_id=model_id,
                request_id=request_id,
                step_number=click_count + 1,
                expected_foreground_identity=current_identity,
                allow_completion=True,
                geometry_replan=geometry_replans,
                rejected_text_targets=rejected_text_targets,
            )
            if decision is None:
                self._diagnostics.record_event(
                    request_id,
                    "screenshot_click_verification_unavailable",
                    click_count=click_count,
                )
                return (
                    "I clicked the control, but could not verify that the requested result "
                    "appeared. No further action was performed. Check the current screen.",
                    None,
                )

            screens = decision.screens
            observed_identity = decision.target_identity
            observed_window_bounds = decision.target_bounds
            proposal = decision.proposal
            if proposal.complete:
                self._diagnostics.record_event(
                    request_id,
                    "screenshot_click_result_verified",
                    click_count=click_count,
                    visible_result=proposal.message,
                )
                return proposal.message or "The requested result is visible on screen.", None
            if proposal.message:
                self._diagnostics.record_event(
                    request_id,
                    "screenshot_click_result_unclear",
                    click_count=click_count,
                )
                return (
                    "I clicked the control, but could not confirm the requested result. "
                    + proposal.message,
                    None,
                )
            if not allow_retry:
                self._diagnostics.record_event(
                    request_id,
                    "screenshot_click_verification_stopped_after_foreground_change",
                    click_count=click_count,
                )
                return (
                    "I clicked the control, but the active app changed. I checked the "
                    "current screen and could not confirm the result, so I did not retry.",
                    None,
                )
            if proposal.risk is not ActionRisk.NAVIGATION:
                self._diagnostics.record_event(
                    request_id,
                    "screenshot_click_retry_policy_denied",
                    click_count=click_count,
                    risk=proposal.risk.value,
                )
                return (
                    "I clicked the control, but could not verify the requested result. "
                    "The next action was not a safe navigation click, so I stopped.",
                    None,
                )
            if click_count >= self._automation_limit("direct_click_attempts"):
                self._diagnostics.record_event(
                    request_id,
                    "screenshot_click_retries_exhausted",
                    click_count=click_count,
                )
                return (
                    "I could not verify that the requested result appeared after "
                    f"{click_count} navigation clicks. I stopped without claiming success.",
                    None,
                )

            screen = self._selected_screen(screens, proposal)
            point = self._target_point(screen, proposal) if screen is not None else None
            if point is None:
                self._diagnostics.record_event(
                    request_id,
                    "screenshot_click_retry_target_rejected",
                    click_count=click_count,
                )
                return (
                    "I clicked the control, but could not verify the requested result or "
                    "prepare a safe correction. I stopped without claiming success.",
                    None,
                )
            if self._points_are_near(point, previous_point):
                self._diagnostics.record_event(
                    request_id,
                    "screenshot_click_retry_target_repeated",
                    click_count=click_count,
                    target_x=point[0],
                    target_y=point[1],
                )
                return (
                    "I clicked the control, but the screen still does not confirm the result. "
                    "Munshi selected the same target again, so I stopped to avoid an accidental "
                    "second click.",
                    None,
                )

            try:
                dispatch = self._dispatch_click(
                    request_id=request_id,
                    step_number=click_count + 1,
                    point=point,
                    description=proposal.description,
                    proposal=proposal,
                    transcript=transcript,
                    plan=plan,
                    api_key=api_key,
                    screen=screen,
                    expected_foreground_identity=observed_identity,
                    expected_window_bounds=observed_window_bounds,
                    capture_foreground_identity=decision.capture_foreground_identity,
                    pointer_animation_enabled=pointer_animation_enabled,
                    use_native_cursor=use_native_cursor,
                    cursor_origin=cursor_origin,
                )
                origin, point = dispatch
            except _ScreenshotGeometryChanged as exc:
                self._remember_text_rejection(
                    rejected_text_targets, observed_identity, proposal, point, exc
                )
                self._diagnostics.record_event(
                    request_id,
                    "screenshot_target_context_changed_before_click",
                    step_number=click_count + 1,
                    geometry_attempt=geometry_replans + 1,
                    max_geometry_replans=self._automation_limit("geometry_replans"),
                    reason=str(exc),
                    **exc.details,
                )
                if exc.pointer_route_started:
                    cursor_origin = point
                if geometry_replans >= self._automation_limit("geometry_replans"):
                    message = (
                        "Another window covers the requested app at the selected click point. "
                        "The result is unconfirmed, and I stopped without another click."
                        if str(exc) == "target_not_topmost_at_click_point"
                        else "The window or display kept changing while Munshi prepared a "
                        "correction. I stopped without another click."
                    )
                    return (
                        message,
                        None,
                    )
                geometry_replans += 1
                completed_steps.append(
                    f"Correction target {proposal.description!r} at {point} was not clicked: "
                    f"{str(exc)[:120]}. Reassess the current interface."
                )
                continue
            except UserInterruptedPointerMove as exc:
                self._diagnostics.record_event(
                    request_id,
                    "action_cancelled_by_pointer_movement",
                    click_count=click_count + 1,
                    reason=str(exc),
                )
                return (
                    "I stopped because pointer movement, mouse input, or Escape interrupted the action.",
                    None,
                )
            except ActionTargetChanged:
                self._diagnostics.record_event(
                    request_id,
                    "screenshot_target_context_unavailable_before_click",
                    click_count=click_count + 1,
                )
                return "Munshi could not confirm a safe target for the correction.", None
            except Exception:
                self._diagnostics.record_event(
                    request_id,
                    "screenshot_click_failed",
                    click_count=click_count + 1,
                )
                return "Munshi could not safely retry the click. The result is unconfirmed.", None

            click_count += 1
            geometry_replans = 0
            rejected_text_targets.clear()
            completed_steps.append(proposal.description)
            self._record_click(
                request_id=request_id,
                step_number=click_count,
                proposal=proposal,
                screen=screen,
                target_window_bounds=observed_window_bounds,
                origin=origin,
                point=point,
                use_native_cursor=use_native_cursor,
                event="screenshot_click_retry_dispatched",
            )
            previous_point = point
            cursor_origin = point
            try:
                current_identity = self._observer.foreground_identity()
            except Exception:
                self._diagnostics.record_event(
                    request_id,
                    "screenshot_click_post_action_observation_failed",
                    click_count=click_count,
                )
                return (
                    "I retried the click, but could not inspect the screen afterward. "
                    "The result is unconfirmed.",
                    None,
                )
            if current_identity[1] != observed_identity[1]:
                self._diagnostics.record_event(
                    request_id,
                    "screenshot_click_foreground_process_changed",
                    click_count=click_count,
                )
                return (
                    "I retried the click, but the active app changed before I could verify "
                    "the result. The result is unconfirmed.",
                    None,
                )

    @classmethod
    def _points_are_near(
        cls,
        first: tuple[int, int],
        second: tuple[int, int],
    ) -> bool:
        """Return whether two targets are close enough to risk repeating one click."""
        return (
            abs(first[0] - second[0]) <= cls._REPEATED_TARGET_TOLERANCE_PIXELS
            and abs(first[1] - second[1]) <= cls._REPEATED_TARGET_TOLERANCE_PIXELS
        )

    def _run_guided_task(
        self,
        *,
        transcript: str,
        plan: RequestPlan,
        api_key: str,
        model_id: str,
        request_id: str,
        expected_foreground_identity: tuple[int, int],
        pointer_animation_enabled: bool,
        use_native_cursor: bool,
        execution_state: HybridExecutionState | None = None,
    ) -> tuple[str, tuple[tuple[int, int], tuple[int, int]] | None]:
        completed_steps: list[str] = list(
            execution_state.completed_steps if execution_state is not None else ()
        )
        typed_text_count = 0
        search_submitted = False
        require_text_entry = False
        previous_targets: list[tuple[int, int]] = []
        step_limit = 0
        if self._guided_step_limit_provider is not None:
            try:
                step_limit = max(0, int(self._guided_step_limit_provider()))
            except (OSError, TypeError, ValueError):
                step_limit = 0
        media_playback_dispatched = False
        playback_failure_observed = False
        playback_outcome_reassessments = 0
        previous_action_was_playback = False
        playback_recovery_count = 0
        playback_check_pending = False
        last_playback_pointer: PreviousPointerAction | None = None
        changed_interface_retry_count = 0
        previous_action_screens: tuple[CapturedScreen, ...] = ()
        previous_action_point: tuple[int, int] | None = None
        before_last_action: tuple[CapturedScreen, ...] = ()
        last_action_summary = ""
        outcome_comparison_attempted = False
        compare_previous_next = False
        previous_pointer: PreviousPointerAction | None = None
        pointer_context_mode = "off"
        grid_enabled = False
        include_previous_visual_state = False
        focused_click_grounding_enabled = self._focused_grounding_enabled()
        if self._include_previous_visual_state_provider:
            try:
                include_previous_visual_state = bool(self._include_previous_visual_state_provider())
            except (OSError, TypeError, ValueError):
                pass
        if self._previous_pointer_context_provider:
            try:
                pointer_context_mode = self._previous_pointer_context_provider()
            except (OSError, TypeError, ValueError):
                pass
        if self._coordinate_grid_enabled_provider:
            try:
                grid_enabled = bool(self._coordinate_grid_enabled_provider())
            except (OSError, TypeError, ValueError):
                pass
        hovered_target = False
        try:
            cursor_origin = self._pointer.position()
        except OSError:
            cursor_origin = None
        current_identity = expected_foreground_identity
        interface_settle_pending = False
        pending_settle_seconds = DEFAULT_SETTLE_WAIT_SECONDS
        pending_settle_source = "default"
        pending_settle_action = ""
        if execution_state is not None:
            local_tool_calls_used = execution_state.local_tool_calls_used
            local_tool_call_limit = execution_state.local_tool_call_limit
        else:
            local_tool_calls_used = 0
            try:
                local_tool_call_limit = (
                    int(self._local_plan_execution_limit_provider())
                    if self._local_plan_execution_limit_provider
                    else 128
                )
            except (OSError, TypeError, ValueError):
                local_tool_call_limit = 128
            local_tool_call_limit = max(1, min(local_tool_call_limit, 1024))
        step_number = (
            (execution_state.guide_steps_used + 1)
            if execution_state is not None and execution_state.guided_task
            else 1
        )
        ocr_ambiguity = execution_state.ocr_ambiguity if execution_state else None
        ambiguity_step = step_number
        self._diagnostics.record_event(
            request_id,
            "screenshot_guidance_started",
            step_limit=step_limit or "unlimited",
            prior_local_tool_calls=local_tool_calls_used,
            local_tool_call_limit=local_tool_call_limit,
            prior_guide_steps=(step_number - 1),
        )
        while step_limit == 0 or step_number <= step_limit:
            geometry_replans = 0
            previous_blocked_target = None
            rejected_text_targets: list[_RejectedTextTarget] = []
            while True:
                from desktop_agent.application.request_steering import SteeringPending, check_for_steering
                from desktop_agent.application.usage_context import check_request_cancelled

                if execution_state is not None and execution_state.guided_task:
                    execution_state.guide_steps_used = step_number - 1
                check_for_steering(completed_steps)
                check_interruption = getattr(self._pointer, "check_interruption", None)
                if callable(check_interruption):
                    try:
                        check_interruption()
                    except UserInterruptedPointerMove:
                        return "Munshi stopped because the action was interrupted.", None
                if interface_settle_pending:
                    settle_seconds = min(
                        MAX_SETTLE_WAIT_SECONDS,
                        max(MIN_SETTLE_WAIT_SECONDS, pending_settle_seconds),
                    )
                    self._diagnostics.record_event(
                        request_id,
                        "interface_settle_wait_started",
                        step_number=step_number,
                        duration_ms=int(settle_seconds * 1000),
                        after_playback=previous_action_was_playback,
                        action=pending_settle_action,
                        wait_source=pending_settle_source,
                    )
                    time.sleep(settle_seconds)
                    interface_settle_pending = False
                tracker = self._surface_tracker.get()
                if tracker is not None:
                    surface = tracker.resolve()
                    if surface is not None:
                        current_identity = surface
                if playback_check_pending and self._local_media_verifier:
                    playback_check_pending = False
                    started = time.perf_counter()
                    try:
                        if hasattr(self._local_media_verifier, "verify"):
                            from desktop_agent.application.media_polling import (
                                observe_media_with_audio,
                            )

                            settings = (
                                self._media_poll_settings_provider()
                                if self._media_poll_settings_provider
                                else None
                            )
                            options = (
                                {
                                    "min_seconds": settings.media_poll_min_seconds,
                                    "max_seconds": settings.media_poll_max_seconds,
                                    "interval_seconds": settings.media_poll_interval_seconds,
                                }
                                if settings
                                else {}
                            )
                            result = (
                                observe_media_with_audio(
                                    self._local_media_verifier,
                                    plan.application_reference or "",
                                    plan.prepared_text or "",
                                    0.0,
                                    **options,
                                    audio_observer=self._process_audio_observer,
                                    process_id=current_identity[1] if current_identity else None,
                                    check_interruption=check_request_cancelled,
                                )
                                if plan.allow_media_playback and plan.playback_is_complete_goal
                                else {
                                    "status": "unavailable",
                                    "reason": "playback_not_completion_goal",
                                }
                            )
                        else:
                            result = {
                                "status": "confirmed"
                                if self._local_media_verifier(plan)
                                else "unavailable",
                                "reason": "legacy_verifier",
                            }
                    except UserInterruptedPointerMove:
                        raise
                    except Exception as exc:
                        result = {"status": "unavailable", "reason": type(exc).__name__}
                    confirmed = result["status"] == "confirmed"
                    self._diagnostics.record_event(
                        request_id,
                        "playback_media_session_checked",
                        confirmed=confirmed,
                        status=result["status"],
                        reason=result["reason"],
                        attempts=result.get("attempts", 0),
                        poll_timeout_seconds=result.get("poll_timeout_seconds"),
                        audio_status=result.get("audio", {}).get("status"),
                        audio_reason=result.get("audio", {}).get("reason"),
                        audio_session_count=len(result.get("audio", {}).get("sessions", [])),
                        audio_peaks=[
                            item.get("peak") for item in result.get("audio", {}).get("sessions", [])
                        ],
                        duration_ms=round((time.perf_counter() - started) * 1000),
                        step_number=step_number,
                    )
                    if confirmed:
                        return plan.success_message or "Playback confirmed.", None
                    completed_steps.append(
                        "Automatic media-session verification could not confirm the last playback action. "
                        "Use current page evidence rather than repeating a lengthy media-session wait."
                    )
                compare_previous = compare_previous_next
                compare_previous_next = False
                allow_local_sequences = local_tool_calls_used < local_tool_call_limit
                planner_history = tuple(completed_steps)
                if execution_state is not None:
                    planner_history += (execution_state.record_local_budget_state(),)
                elif not allow_local_sequences:
                    planner_history += (
                        "Hybrid runtime state: the request-wide local tool-call budget is "
                        "exhausted. Continue with available visual actions or finish/clarify.",
                    )
                decision = self._capture_and_plan_with_retries(
                    transcript=transcript,
                    plan=plan,
                    completed_steps=planner_history,
                    api_key=api_key,
                    model_id=model_id,
                    request_id=request_id,
                    step_number=step_number,
                    expected_foreground_identity=current_identity,
                    allow_completion=True,
                    allow_text_input=True,
                    require_text_entry=False,
                    geometry_replan=geometry_replans,
                    previous_action_screens=before_last_action,
                    force_previous_comparison=compare_previous,
                    previous_action_point=previous_action_point,
                    previous_pointer=previous_pointer,
                    pointer_context_mode=pointer_context_mode,
                    grid_enabled=grid_enabled,
                    hovered_target=hovered_target,
                    allow_local_sequences=allow_local_sequences,
                    ocr_ambiguity=ocr_ambiguity if step_number == ambiguity_step else None,
                    rejected_text_targets=rejected_text_targets,
                )
                check_for_steering(completed_steps)
                check_interruption = getattr(self._pointer, "check_interruption", None)
                if callable(check_interruption):
                    try:
                        check_interruption()
                    except UserInterruptedPointerMove:
                        return "Munshi stopped because the action was interrupted.", None
                if decision is None:
                    return (
                        "Munshi could not prepare a safe target from the captured displays. "
                        "The task stopped. Check the request diagnostics.",
                        None,
                    )
                proposal = decision.proposal
                screens = decision.screens
                base_screen_count = len(screens) - len(proposal.additional_screens)
                observed_identity = decision.target_identity
                if proposal.window_action:
                    tool_name, window_id = proposal.window_action
                    try:
                        from types import SimpleNamespace

                        activate_window = None
                        if self._foreground_activator:
                            def activate_window(identity):
                                return self._foreground_activator(
                                                            identity,
                                                            request_id,
                                                            retry_count=self._foreground_retry_count.get(),
                                                            animate=pointer_animation_enabled,
                                                            use_native_cursor=use_native_cursor,
                                                        )
                        window_context = SimpleNamespace(
                            activate_window=activate_window,
                            check_interruption=getattr(self._pointer, "check_interruption", None),
                        )
                        if tool_name == "launch_application":
                            result = self._tool_registry.call(
                                "launch_application",
                                {
                                    "application_name": window_id,
                                    **(
                                        {"readiness_question": proposal.readiness_question}
                                        if proposal.readiness_question
                                        else {}
                                    ),
                                },
                                execution_context=window_context,
                            )
                            from desktop_agent.application.window_tool_session import (
                                window_tool_session,
                            )

                            session = window_tool_session.get()
                            if session is None:
                                raise ValueError("window_session_unavailable")
                            current_identity = session.resolve(result.window_id)
                            if tracker is not None:
                                tracker.reset(target=current_identity)
                            completed_steps.append(
                                f"The requested application {result.application_name!r} was "
                                f"{'launched' if result.launched else 'activated'} as {result.window_id}. "
                                "Observe its fresh screen before choosing the next action."
                            )
                            window_id = result.window_id
                        elif tool_name == "capture_window":
                            from desktop_agent.application.window_tool_session import (
                                window_tool_session,
                            )

                            session = window_tool_session.get()
                            if session is None:
                                raise ValueError("window_session_unavailable")
                            selected = session.resolve(window_id)
                            if decision.target_unresolved and not tracker.is_exposed(selected):
                                raise ValueError("interaction_target_not_visible")
                            current_identity = selected
                            if tracker is not None:
                                tracker.reset(target=current_identity)
                            completed_steps.append(f"Requested fresh capture of {window_id}.")
                        else:
                            result = self._tool_registry.call(
                                tool_name,
                                {"window_id": window_id, **(proposal.window_arguments or {})},
                                execution_context=window_context,
                            )
                            if tool_name == "activate_window":
                                from desktop_agent.application.window_tool_session import (
                                    window_tool_session,
                                )

                                session = window_tool_session.get()
                                if session is not None:
                                    current_identity = session.resolve(window_id)
                                    if tracker is not None:
                                        tracker.reset(target=current_identity)
                            completed_steps.append(
                                f"{tool_name} on {window_id} succeeded: {result.window}. "
                                "Observe the fresh screen before choosing another action."
                            )
                        self._diagnostics.record_event(
                            request_id,
                            "visual_window_tool_completed",
                            tool=tool_name,
                            window_id=window_id,
                            step_number=step_number,
                        )
                    except Exception as exc:
                        from desktop_agent.application.request_steering import SteeringPending

                        if isinstance(exc, SteeringPending):
                            raise
                        completed_steps.append(
                            f"{tool_name} on {window_id} failed: {type(exc).__name__}. "
                            "Choose another approach using the fresh screen."
                        )
                        self._diagnostics.record_event(
                            request_id,
                            "visual_window_tool_failed",
                            tool=tool_name,
                            window_id=window_id,
                            step_number=step_number,
                            exception_type=type(exc).__name__,
                        )
                    step_number += 1
                    if step_limit and step_number > step_limit:
                        return (
                            f"Munshi reached the configured guide-step limit of {step_limit}. "
                            "No further action was taken.",
                            None,
                        )
                    continue
                if proposal.additional_screen_window_ids and not decision.target_unresolved:
                    selected_offset = proposal.screen_index - base_screen_count
                    if 0 <= selected_offset < len(proposal.additional_screen_window_ids):
                        selected_window_id = proposal.additional_screen_window_ids[selected_offset]
                        if selected_window_id:
                            from desktop_agent.application.window_tool_session import (
                                window_tool_session,
                            )

                            session = window_tool_session.get()
                            if session is None:
                                return (
                                    "The inspected window is no longer available. No action was taken.",
                                    None,
                                )
                            try:
                                selected_identity = session.resolve(selected_window_id)
                                current_foreground = self._observer.foreground_identity()
                            except Exception as exc:
                                self._diagnostics.record_event(
                                    request_id,
                                    "inspected_window_revalidation_failed",
                                    step_number=step_number,
                                    window_id=selected_window_id,
                                    exception_type=type(exc).__name__,
                                )
                                continue
                            if selected_identity != observed_identity:
                                activated = self._retry_target_foreground(
                                    selected_identity,
                                    current_foreground,
                                    request_id=request_id,
                                    step_number=step_number,
                                    planning_attempt=1,
                                )
                                if activated is None:
                                    completed_steps.append(
                                        f"The inspected window {selected_window_id} could not be activated. "
                                        "Choose another visible route."
                                    )
                                    continue
                                current_identity = selected_identity
                                completed_steps.append(
                                    f"Activated inspected window {selected_window_id}. Its previous image "
                                    "may be stale; assess the fresh foreground capture before acting."
                                )
                                self._diagnostics.record_event(
                                    request_id,
                                    "inspected_window_activated_for_action",
                                    step_number=step_number,
                                    window_id=selected_window_id,
                                )
                                continue
                if decision.target_unresolved and any(
                    value is not None
                    for value in (
                        proposal.keyboard_keys,
                        proposal.text_to_type,
                        proposal.search_query_to_submit,
                    )
                ):
                    if geometry_replans >= self._automation_limit("geometry_replans"):
                        return translate("error.interaction_surface_unconfirmed"), None
                    geometry_replans += 1
                    completed_steps.append(
                        "The monitor images did not establish an input target. Confirm the visible "
                        "window or use a locally verified system control before sending keys or text."
                    )
                    continue
                if proposal.keyboard_keys is not None:
                    if (
                        proposal.keyboard_risk is ActionRisk.MEDIA_PLAYBACK
                        and not plan.allow_media_playback
                    ):
                        self._diagnostics.record_event(
                            request_id,
                            "screenshot_guided_step_policy_denied",
                            step_number=step_number,
                            risk=proposal.keyboard_risk.value,
                            reason="media_playback_not_user_requested",
                        )
                        return "Munshi blocked playback because it was not requested.", None
                    try:
                        current_foreground = self._observer.foreground_identity()
                        if (
                            not self._tracks_surface(observed_identity)
                            and current_foreground != observed_identity
                        ):
                            if (
                                self._retry_target_foreground(
                                    observed_identity,
                                    current_foreground,
                                    request_id=request_id,
                                    step_number=step_number,
                                    planning_attempt=1,
                                )
                                is None
                            ):
                                return translate("error.keyboard_target_focus_failed"), None
                            completed_steps.append(
                                "The target app was activated after the visual plan. Reassess its fresh "
                                "screen before sending the proposed key chord."
                            )
                            continue
                        if not self._keyboard_target_is_current(decision):
                            completed_steps.append(
                                "The target app or its screen changed during planning. Reassess the fresh "
                                "screen before sending the proposed key chord."
                            )
                            continue
                        before_key = self._capture_pre_action_snapshot(
                            observed_identity,
                            decision.target_bounds,
                            request_id,
                            step_number,
                            reference_screen=screens[0] if len(screens) == 1 else None,
                        )
                        if tracker is not None:
                            tracker.expect_transition(source=observed_identity)
                        if not self._keyboard_target_is_current(decision):
                            raise ActionTargetChanged("keyboard_focus_changed_before_dispatch")
                        sent_keys = self._tool_registry.call(
                            "press_keys",
                            {"keys": list(proposal.keyboard_keys)},
                        ).keys_sent
                    except Exception as exc:
                        self._diagnostics.record_event(
                            request_id,
                            "keyboard_action_failed",
                            step_number=step_number,
                            key_count=len(proposal.keyboard_keys),
                            exception_type=type(exc).__name__,
                        )
                        return translate("error.keyboard_action_failed"), None
                    before_last_action = before_key
                    last_action_summary = (
                        f"Pressed {'+'.join(sent_keys)} for {proposal.keyboard_description}; "
                        f"expected {proposal.keyboard_expected_change}."
                    )
                    outcome_comparison_attempted = False
                    previous_action_was_playback = False
                    previous_action_screens = screens
                    previous_action_point = None
                    hovered_target = False
                    require_text_entry = False
                    completed_steps.append(last_action_summary)
                    self._diagnostics.record_event(
                        request_id,
                        "keyboard_action_dispatched",
                        step_number=step_number,
                        keys=sent_keys,
                        target=proposal.keyboard_description,
                        expected_change=proposal.keyboard_expected_change,
                    )
                    interface_settle_pending = True
                    pending_settle_seconds, pending_settle_source = _post_action_settle(proposal)
                    pending_settle_action = "press_keys"
                    step_number += 1
                    if step_limit and step_number > step_limit:
                        return (
                            f"Munshi reached the configured guide-step limit of {step_limit}. "
                            "No further action was taken.",
                            None,
                        )
                    continue
                if (
                    proposal.search_query_to_submit is not None or proposal.text_to_type is not None
                ) and any(
                    screen.capture_backend == "windows_graphics_capture" for screen in screens
                ):
                    try:
                        current_foreground = self._observer.foreground_identity()
                        needs_fresh_view = (
                            decision.capture_foreground_identity != observed_identity
                            or current_foreground != observed_identity
                        )
                        if needs_fresh_view:
                            if (
                                current_foreground != observed_identity
                                and self._retry_target_foreground(
                                    observed_identity,
                                    current_foreground,
                                    request_id=request_id,
                                    step_number=step_number,
                                    planning_attempt=1,
                                )
                                is None
                            ):
                                return (
                                    "Munshi could not bring the target app forward for typing.",
                                    None,
                                )
                            if geometry_replans >= self._automation_limit("geometry_replans"):
                                return (
                                    "Munshi could not confirm the text field after activation.",
                                    None,
                                )
                            geometry_replans += 1
                            completed_steps.append(
                                "The app was activated for text input. Recheck the focused field "
                                "on a fresh screenshot before typing or submitting."
                            )
                            self._diagnostics.record_event(
                                request_id,
                                "wgc_keyboard_replan_after_activation",
                                step_number=step_number,
                                geometry_replan=geometry_replans,
                            )
                            continue
                    except UserInterruptedPointerMove:
                        return (
                            "Munshi stopped because pointer input or Escape interrupted activation.",
                            None,
                        )
                    except Exception as exc:
                        self._diagnostics.record_event(
                            request_id,
                            "wgc_keyboard_activation_failed",
                            step_number=step_number,
                            exception_type=type(exc).__name__,
                        )
                        return "Munshi could not confirm the target app for typing.", None
                if proposal.local_plan is not None:
                    from desktop_agent.application.conditional_plan_executor import (
                        ConditionalPlanExecutor,
                    )
                    from desktop_agent.application.sequence_tools import SequenceContext
                    from desktop_agent.domain.desktop_action import TEACHING_PROHIBITED_LOCAL_TOOLS

                    prohibited_shortcuts = (
                        sorted(
                            {
                                step.tool_name
                                for step in proposal.local_plan.steps
                                if step.tool_name in TEACHING_PROHIBITED_LOCAL_TOOLS
                            }
                        )
                        if plan.teaching_mode
                        else []
                    )
                    if prohibited_shortcuts:
                        self._diagnostics.record_event(
                            request_id,
                            "teaching_visual_sequence_direct_shortcut_rejected",
                            step_number=step_number,
                            tools=prohibited_shortcuts,
                        )
                        return (
                            translate("error.teaching_route_shortcut_blocked"),
                            None,
                        )
                    context = SequenceContext(
                        transcript,
                        plan,
                        request_id,
                        pointer_animation_enabled,
                        use_native_cursor,
                        playback_sent=media_playback_dispatched,
                        check_interruption=getattr(self._pointer, "check_interruption", None),
                        surface_tracker=tracker,
                        resolve_ocr_control=self._resolve_screen_text_control,
                        described_snapshot=decision.described_snapshot,
                        activate_window=(
                            (
                                lambda identity: self._foreground_activator(
                                    identity,
                                    request_id,
                                    retry_count=self._foreground_retry_count.get(),
                                    animate=pointer_animation_enabled,
                                    use_native_cursor=use_native_cursor,
                                )
                            )
                            if self._foreground_activator
                            else None
                        ),
                    )

                    def record_sequence(event, step_id, details, step_number=step_number):
                        self._diagnostics.record_event(
                            request_id,
                            f"visual_sequence_step_{event}",
                            step_number=step_number,
                            sequence_step_id=step_id,
                            **details,
                        )

                    local_remaining = (
                        execution_state.remaining_local_tool_calls
                        if execution_state is not None
                        else max(0, local_tool_call_limit - local_tool_calls_used)
                    )
                    sequence_execution_limit = min(
                        local_remaining,
                        max(0, step_limit - step_number + 1) if step_limit else local_remaining,
                    )
                    try:
                        if sequence_execution_limit <= 0:
                            raise RuntimeError("request_execution_budget_exhausted")
                        result = ConditionalPlanExecutor().execute(
                            proposal.local_plan,
                            self._tool_registry,
                            execution_context=context,
                            on_step=record_sequence,
                            execution_limit=sequence_execution_limit,
                            automation_limits=(
                                self._automation_limits_provider()
                                if self._automation_limits_provider
                                else None
                            ),
                            step_limit=(
                                self._local_plan_step_limit_provider()
                                if self._local_plan_step_limit_provider
                                else 128
                            ),
                        )
                    except UserInterruptedPointerMove:
                        return (
                            "Munshi stopped because pointer input or Escape interrupted the action.",
                            None,
                        )
                    except Exception as exc:
                        from desktop_agent.application.request_steering import SteeringPending

                        if isinstance(exc, SteeringPending):
                            if execution_state is not None and exc.history:
                                execution_state.record_local_graph(
                                    exc.history,
                                    reason="user_steering",
                                    source="visual_continuation",
                                )
                            raise SteeringPending((*completed_steps, *exc.history)) from exc
                        completed_steps.append(
                            f"The local sequence could not execute ({type(exc).__name__}); reassess the screen."
                        )
                        step_number += 1
                        continue
                    if execution_state is not None:
                        execution_state.record_local_graph(
                            result.history,
                            reason=result.reason or result.disposition,
                            source="visual_continuation",
                        )
                        local_tool_calls_used = execution_state.local_tool_calls_used
                        self._diagnostics.record_event(
                            request_id,
                            "hybrid_checkpoint_created",
                            source="visual_continuation",
                            segment=execution_state.graph_segments,
                            step_number=step_number,
                            tool_calls=len(result.history),
                            total_local_tool_calls=execution_state.local_tool_calls_used,
                            remaining_local_tool_calls=execution_state.remaining_local_tool_calls,
                            disposition=result.disposition,
                            reason=result.reason,
                        )
                    else:
                        local_tool_calls_used += len(result.history)
                    if result.last_result and result.last_result.get("input_may_be_partial"):
                        return translate("error.sequence_input_uncertain"), None
                    if result.disposition == "complete":
                        return plan.success_message or "The requested action was completed.", None
                    verified = verify_local_ocr(
                        result,
                        plan,
                        self._planner,
                        self._diagnostics,
                        transcript=transcript,
                        api_key=api_key,
                        request_id=request_id,
                    )
                    if verified:
                        return verified, None
                    if context.identity is not None:
                        current_identity = context.identity
                    if context.typed_sent:
                        typed_text_count += 1
                        require_text_entry = False
                    search_submitted = search_submitted or context.submitted
                    if context.playback_dispatched_in_sequence:
                        media_playback_dispatched = True
                        previous_action_was_playback = context.last_action_playback
                        playback_check_pending = context.last_action_playback
                        previous_action_screens = screens
                        previous_action_point = context.point
                        if (
                            context.last_action_playback
                            and context.point is not None
                            and context.bounds is not None
                            and context.last_element_rectangle is not None
                        ):
                            last_playback_pointer = PreviousPointerAction(
                                context.last_pointer_kind,
                                context.last_description,
                                context.point,
                                context.last_element_rectangle,
                                context.bounds,
                            )
                        interface_settle_pending = True
                        pending_settle_seconds = DEFAULT_SETTLE_WAIT_SECONDS
                        pending_settle_source = "sequence_default"
                        pending_settle_action = "sequence_playback"
                    from desktop_agent.application.plan_history import summarize_plan_history

                    summaries = summarize_plan_history(result.history, limit=6)
                    checkpoint_text = bounded_prompt_csv(summaries, 1800)
                    append_hybrid_checkpoint(
                        completed_steps,
                        f"Hybrid checkpoint after local continuation segment "
                        f"{execution_state.graph_segments if execution_state is not None else local_tool_calls_used}: "
                        f"the graph stopped ({result.reason}); completed steps: {checkpoint_text}. "
                        "The current screen is authoritative. Continue the same goal; do not "
                        "reuse prior snapshot IDs, result references, or coordinates.",
                    )
                    step_number += max(1, len(result.history))
                    ocr_ambiguity = result.ocr_ambiguity
                    ambiguity_step = step_number
                    if step_limit and step_number > step_limit:
                        return (
                            f"Munshi reached the configured guide-step limit of {step_limit}.",
                            None,
                        )
                    continue
                if proposal.search_query_to_submit is not None:
                    query = " ".join(proposal.search_query_to_submit.casefold().split())
                    prepared_query = " ".join((plan.prepared_text or "").casefold().split())
                    if search_submitted or not prepared_query or query != prepared_query:
                        return "Munshi could not safely submit the search. The task stopped.", None
                    try:
                        if not self._keyboard_target_is_current(decision):
                            return (
                                "The search window changed before submission. No key was sent.",
                                None,
                            )
                        if self._tracks_surface(observed_identity):
                            field = self._focused_surface_edit(observed_identity)
                            if (
                                field is None
                                or not self._same_uia_element(decision.surface_focus, field)
                                or " ".join(str(field.get("value") or "").casefold().split())
                                != query
                            ):
                                return translate("error.keyboard_target_focus_failed"), None
                        before_key = self._capture_pre_action_snapshot(
                            observed_identity,
                            decision.target_bounds,
                            request_id,
                            step_number,
                            reference_screen=screens[0] if len(screens) == 1 else None,
                        )
                        from desktop_agent.application.window_tool_session import (
                            window_tool_session,
                        )

                        if window_tool_session.get() is not None:
                            window_tool_session.get().snapshots.clear()
                        if tracker is not None:
                            tracker.expect_transition(source=observed_identity)
                        if not self._keyboard_target_is_current(decision):
                            raise ActionTargetChanged("keyboard_focus_changed_before_dispatch")
                        self._text_input.submit_search()
                    except Exception as exc:
                        self._diagnostics.record_event(
                            request_id,
                            "search_submission_failed",
                            step_number=step_number,
                            exception_type=type(exc).__name__,
                        )
                        return "Munshi could not submit the search safely. The task stopped.", None
                    search_submitted = True
                    before_last_action = before_key
                    last_action_summary = (
                        "Pressed Enter in the search field; expected the requested search results."
                    )
                    outcome_comparison_attempted = False
                    if previous_pointer:
                        previous_pointer = replace(
                            previous_pointer,
                            intervening_actions=(
                                *previous_pointer.intervening_actions,
                                "submitted search",
                            ),
                        )
                    previous_action_was_playback = False
                    previous_action_screens = screens
                    if typed_text_count == 0 and not require_text_entry:
                        previous_action_point = None
                    hovered_target = False
                    require_text_entry = False
                    completed_steps.append(
                        "Pressed Enter to submit the requested search; inspect the result"
                    )
                    self._diagnostics.record_event(
                        request_id,
                        "search_submission_dispatched",
                        step_number=step_number,
                        target_field=proposal.description,
                    )
                    interface_settle_pending = True
                    pending_settle_seconds, pending_settle_source = _post_action_settle(proposal)
                    pending_settle_action = "submit_search"
                    step_number += 1
                    if step_limit and step_number > step_limit:
                        return (
                            f"Munshi reached the configured guide-step limit of {step_limit}. "
                            "No further action was taken.",
                            None,
                        )
                    continue
                if proposal.text_to_type is not None:
                    text = proposal.text_to_type
                    if (
                        typed_text_count >= 1
                        or not text_is_authorized(text, plan.original_request or transcript, plan.prepared_text)
                        or len(text) > MAX_DESKTOP_TEXT_CHARACTERS
                    ):
                        return (
                            "Munshi blocked text that was not a new phrase from your request.",
                            None,
                        )
                    try:
                        if not self._keyboard_target_is_current(decision):
                            return (
                                "The target window changed before typing. No text was entered.",
                                None,
                            )
                        focused_reader = getattr(self._observer, "focused_text_control", None)
                        try:
                            if self._tracks_surface(observed_identity):
                                focused_field = self._focused_surface_edit(observed_identity)
                                if not self._same_uia_element(
                                    decision.surface_focus, focused_field
                                ):
                                    focused_field = None
                            else:
                                focused_field = (
                                    focused_reader(observed_identity)
                                    if callable(focused_reader)
                                    else None
                                )
                        except Exception as exc:
                            focused_field = None
                            self._diagnostics.record_event(
                                request_id,
                                "focused_text_value_check_unavailable",
                                step_number=step_number,
                                exception_type=type(exc).__name__,
                            )
                        if not isinstance(focused_field, dict):
                            completed_steps.append(
                                "The focused text field could not be verified. No text was entered; "
                                "observe the current screen before continuing."
                            )
                            self._diagnostics.record_event(
                                request_id,
                                "focused_text_entry_unconfirmed",
                                step_number=step_number,
                            )
                            step_number += 1
                            continue
                        existing_value = (
                            focused_field.get("value") if isinstance(focused_field, dict) else None
                        )
                        if text_already_present(plan.text_edit_mode.value, existing_value, text):
                            typed_text_count += 1
                            completed_steps.append(
                                "The requested text was already present in the focused field; "
                                "no text was entered. Choose the next action from the current screen."
                            )
                            self._diagnostics.record_event(
                                request_id,
                                "user_text_entry_skipped_existing_value",
                                step_number=step_number,
                                character_count=len(text),
                                edit_mode=plan.text_edit_mode.value,
                            )
                            previous_action_was_playback = False
                            hovered_target = False
                            require_text_entry = False
                            continue
                        before_key = self._capture_pre_action_snapshot(
                            observed_identity,
                            decision.target_bounds,
                            request_id,
                            step_number,
                            reference_screen=screens[0] if len(screens) == 1 else None,
                        )
                        self._diagnostics.record_event(
                            request_id,
                            "user_text_entry_started",
                            step_number=step_number,
                            character_count=len(text),
                            target_field=proposal.description,
                            edit_mode=plan.text_edit_mode.value,
                        )
                        typing_started_at = time.perf_counter()
                        if self._tracks_surface(observed_identity) and not self._same_uia_element(
                            focused_field,
                            self._focused_surface_edit(observed_identity),
                        ):
                            raise ActionTargetChanged("keyboard_focus_changed_before_dispatch")
                        typed_characters = self._tool_registry.call(
                            "type_text",
                            {"text": text, "mode": plan.text_edit_mode.value},
                        ).characters_sent
                        self._diagnostics.record_event(
                            request_id,
                            "user_text_entry_completed",
                            step_number=step_number,
                            duration_ms=round((time.perf_counter() - typing_started_at) * 1000),
                            character_count=typed_characters,
                            target_field=proposal.description,
                            edit_mode=plan.text_edit_mode.value,
                        )
                    except Exception as exc:
                        characters_sent = getattr(exc, "characters_sent", None)
                        self._diagnostics.record_event(
                            request_id,
                            "user_text_entry_failed",
                            step_number=step_number,
                            exception_type=type(exc).__name__,
                            os_error_code=(
                                getattr(exc, "winerror", None) or getattr(exc, "errno", None)
                            ),
                            characters_sent=characters_sent,
                        )
                        if (type(characters_sent) is int and characters_sent == 0
                                and not getattr(exc, "input_may_be_partial", False)):
                            return (
                                "Windows rejected Munshi's keyboard input before it sent a "
                                "complete character. Check the field, then retry.",
                                None,
                            )
                        if type(characters_sent) is int:
                            return (
                                "Windows stopped accepting keyboard input partway through. "
                                "Check the field for partial text. The task stopped.",
                                None,
                            )
                        return "Munshi could not safely type into the selected field.", None
                    typed_text_count += 1
                    before_last_action = before_key
                    last_action_summary = "Entered the requested text into the focused field; expected the field to contain that text."
                    outcome_comparison_attempted = False
                    if previous_pointer:
                        previous_pointer = replace(
                            previous_pointer,
                            intervening_actions=(
                                *previous_pointer.intervening_actions,
                                "entered text",
                            ),
                        )
                    previous_action_was_playback = False
                    previous_action_screens = screens
                    if not require_text_entry:
                        previous_action_point = None
                    hovered_target = False
                    require_text_entry = False
                    completed_steps.append("Typed the requested text into the focused field")
                    interface_settle_pending = True
                    pending_settle_seconds, pending_settle_source = _post_action_settle(proposal)
                    pending_settle_action = "type_text"
                    continue
                if proposal.message and not proposal.complete:
                    if (
                        include_previous_visual_state
                        and before_last_action
                        and not outcome_comparison_attempted
                        and proposal.clarification_reason == "unclear_outcome"
                    ):
                        outcome_comparison_attempted = True
                        compare_previous_next = True
                        completed_steps.append(
                            f"The last action was: {last_action_summary} Its outcome is unclear. "
                            "Compare the labeled pre-action screenshot with the current view, "
                            "describe what changed, and assess the goal and action result separately. "
                            "Decide whether visual evidence justifies retrying that same action, or whether "
                            "a different next action is better; choose one and explain why."
                        )
                        self._diagnostics.record_event(
                            request_id,
                            "outcome_comparison_requested",
                            step_number=step_number,
                            action_summary=last_action_summary,
                            previous_image_max_edge=640,
                        )
                        continue
                    self._diagnostics.record_event(
                        request_id,
                        "screenshot_guided_step_clarification_requested",
                        step_number=step_number,
                    )
                    return proposal.message, None
                if proposal.complete:
                    self._diagnostics.record_event(
                        request_id,
                        "screenshot_guidance_completed",
                        step_count=len(completed_steps),
                    )
                    return proposal.message or "The requested task is complete.", None
                if proposal.risk is ActionRisk.MEDIA_PLAYBACK and not plan.allow_media_playback:
                    self._diagnostics.record_event(
                        request_id,
                        "screenshot_guided_step_policy_denied",
                        step_number=step_number,
                        risk=proposal.risk.value,
                        reason="media_playback_not_user_requested",
                    )
                    return "Munshi blocked playback because it was not requested.", None
                candidate_screen = self._selected_screen(screens, proposal)
                candidate_point = (
                    self._target_point(candidate_screen, proposal) if candidate_screen else None
                )
                # A changed view with a different target can advance the goal even when
                # the previous action had its expected effect (such as opening an album).
                new_playback_target = (
                    media_playback_dispatched
                    and last_playback_pointer is not None
                    and candidate_point is not None
                    and decision.target_bounds == last_playback_pointer.window_bounds
                    and not self._points_are_near(candidate_point, last_playback_pointer.point)
                    and not (
                        last_playback_pointer.rectangle[0]
                        <= candidate_point[0]
                        <= last_playback_pointer.rectangle[2]
                        and last_playback_pointer.rectangle[1]
                        <= candidate_point[1]
                        <= last_playback_pointer.rectangle[3]
                    )
                    and proposal.interface_change == "changed"
                    and proposal.goal_status == "not_achieved"
                    and proposal.target_matches_goal == "yes"
                )
                if (
                    include_previous_visual_state
                    and before_last_action
                    and not new_playback_target
                    and not outcome_comparison_attempted
                    and proposal.box_1000 is not None
                    and proposal.action_result == "unknown"
                ):
                    outcome_comparison_attempted = True
                    compare_previous_next = True
                    completed_steps.append(
                        f"The last action was: {last_action_summary} Its outcome is unclear. "
                        "Compare the labeled pre-action screenshot with the current view, "
                        "describe what changed, and assess the goal and action result separately. "
                        "Decide whether visual evidence justifies retrying that same action, or whether "
                        "a different next action is better; choose one and explain why."
                    )
                    self._diagnostics.record_event(
                        request_id,
                        "outcome_comparison_requested",
                        step_number=step_number,
                        action_summary=last_action_summary,
                        previous_image_max_edge=640,
                    )
                    continue
                if (
                    media_playback_dispatched
                    and previous_action_was_playback
                    and proposal.goal_status == "not_achieved"
                    and proposal.action_result == "unexpected"
                ):
                    playback_failure_observed = True
                playback_retry_allowed = False
                if (
                    proposal.risk is ActionRisk.MEDIA_PLAYBACK
                    and proposal.action_kind in {"click", "double_click"}
                    and media_playback_dispatched
                ):
                    if new_playback_target and playback_recovery_count < self._automation_limit(
                        "playback_recoveries"
                    ):
                        playback_retry_allowed = True
                        self._diagnostics.record_event(
                            request_id,
                            "playback_new_target_allowed",
                            step_number=step_number,
                            evidence=proposal.ui_state,
                        )
                    elif (
                        previous_action_screens
                        and playback_recovery_count < self._automation_limit("playback_recoveries")
                        and not playback_failure_observed
                        and proposal.goal_status != "achieved"
                        and proposal.target_matches_goal == "yes"
                        and playback_outcome_reassessments
                        < self._automation_limit("outcome_reassessments")
                    ):
                        playback_outcome_reassessments += 1
                        self._diagnostics.record_event(
                            request_id,
                            "playback_outcome_reassessment_requested",
                            step_number=step_number,
                            attempt=playback_outcome_reassessments,
                            action_result=proposal.action_result,
                            goal_status=proposal.goal_status,
                            evidence=proposal.ui_state,
                        )
                        completed_steps.append(
                            f"The previous action's result is unresolved. The last screen assessment was "
                            f"{proposal.ui_state!r}. Reassess the fresh screen against the previous "
                            "action's expected result; report whether it happened, did not happen, or "
                            "remains uncertain. Do not claim success or repeat an action without evidence."
                        )
                        time.sleep(1.0)
                        continue
                    elif (
                        previous_action_screens
                        and playback_recovery_count < self._automation_limit("playback_recoveries")
                        and proposal.goal_status == "not_achieved"
                        and playback_failure_observed
                        and proposal.target_matches_goal == "yes"
                    ):
                        self._diagnostics.record_event(
                            request_id,
                            "playback_recovery_allowed",
                            step_number=step_number,
                            interface_change=proposal.interface_change,
                            goal_status=proposal.goal_status,
                            action_result=proposal.action_result,
                            evidence=proposal.ui_state,
                        )
                        completed_steps.append(
                            "The previous action did not achieve the requested result. "
                            "Reassess the current interface and choose a control that advances the goal."
                        )
                        playback_retry_allowed = True
                    else:
                        return (
                            "Munshi sent one playback action but could not confirm the result. "
                            "It stopped without repeating the action.",
                            None,
                        )

                screen = self._selected_screen(screens, proposal)
                point = self._target_point(screen, proposal) if screen is not None else None
                if point is None:
                    self._diagnostics.record_event(
                        request_id,
                        "screenshot_guided_target_rejected",
                        step_number=step_number,
                    )
                    return (
                        "I could not choose a visible control confidently. The task stopped.",
                        None,
                    )
                validation_screen_bounds = screen.screen_bounds
                if decision.target_unresolved or proposal.action_kind in {
                    "click",
                    "double_click",
                    "right_click",
                    "middle_click",
                }:
                    selected_identity = self._window_for_desktop_target(
                        screen,
                        proposal,
                        point,
                        None if decision.target_unresolved else observed_identity,
                    )
                    if selected_identity is not None:
                        current_identity = selected_identity
                        if tracker is not None:
                            tracker.reset(target=selected_identity)
                            if decision.target_unresolved:
                                tracker.observe(selected_identity)
                        completed_steps.append(
                            f"The selected control {proposal.description!r} is in another visible "
                            "window. Capture that window and reassess before acting."
                        )
                        self._diagnostics.record_event(
                            request_id,
                            "visual_target_window_selected",
                            step_number=step_number,
                            previous_identity=observed_identity,
                            selected_identity=selected_identity,
                            point=point,
                        )
                        continue
                if decision.target_unresolved:
                    if geometry_replans >= self._automation_limit("geometry_replans"):
                        return translate("error.interaction_surface_unconfirmed"), None
                    geometry_replans += 1
                    completed_steps.append(
                        "Local inspection could not confirm which visible control owns the proposed "
                        "point. Choose a clearly identified control or use a local observation tool."
                    )
                    continue
                if (
                    focused_click_grounding_enabled
                    and not self._tracks_surface(observed_identity)
                    and not proposal.screen_text_grounded
                    and not proposal.screen_icon_label
                    and proposal.action_kind
                    in {"click", "double_click", "right_click", "middle_click"}
                ):
                    try:
                        screen, proposal = self._refine_click_target(
                            screen=screen,
                            proposal=proposal,
                            transcript=transcript,
                            plan=plan,
                            completed_steps=tuple(completed_steps),
                            api_key=api_key,
                            model_id=model_id,
                            request_id=request_id,
                            step_number=step_number,
                            target_identity=observed_identity,
                            window_bounds=decision.target_bounds,
                            grid_enabled=grid_enabled,
                            previous_pointer=previous_pointer,
                            pointer_context_mode=pointer_context_mode,
                        )
                        point = self._target_point(screen, proposal)
                        if point is None:
                            raise _ScreenshotGeometryChanged(
                                "focused_target_invalid",
                                details={
                                    "confidence": proposal.confidence,
                                    "minimum_confidence": MIN_VISUAL_TARGET_CONFIDENCE,
                                    "box_1000": proposal.box_1000,
                                },
                            )
                        decision = decision._replace(capture_foreground_identity=observed_identity)
                    except _ScreenshotGeometryChanged as exc:
                        self._diagnostics.record_event(
                            request_id,
                            "focused_grounding_replan",
                            step_number=step_number,
                            reason=str(exc),
                            **exc.details,
                        )
                        if geometry_replans >= self._automation_limit("geometry_replans"):
                            return (
                                "Munshi could not locate the control precisely. No click was sent.",
                                None,
                            )
                        geometry_replans += 1
                        completed_steps.append(
                            f"Focused grounding failed: {str(exc)[:120]}; reassess the screen."
                        )
                        continue
                repeated_target = any(
                    self._points_are_near(point, seen) for seen in previous_targets
                )
                changed_interface_retry = (
                    repeated_target
                    and changed_interface_retry_count
                    < self._automation_limit("changed_interface_retries")
                    and proposal.interface_change == "changed"
                    and proposal.goal_status == "not_achieved"
                    and proposal.action_result == "unexpected"
                    and proposal.target_matches_goal == "yes"
                )
                if (
                    repeated_target
                    and not playback_retry_allowed
                    and not changed_interface_retry
                    and proposal.action_kind not in {"hover", "scroll_up", "scroll_down"}
                ):
                    self._diagnostics.record_event(
                        request_id,
                        "screenshot_guided_repeated_target_stopped",
                        step_number=step_number,
                        target_x=point[0],
                        target_y=point[1],
                    )
                    return (
                        "Munshi reached a control it already tried. The screen did not progress, "
                        "so the task stopped safely.",
                        None,
                    )
                hover_answer = (
                    proposal.companion_message
                    if proposal.action_kind == "hover"
                    and proposal.finish_after_hover
                    and proposal.hover_then_keys is None
                    and proposal.hover_then_text is None
                    and not plan.playback_is_complete_goal
                    else None
                )
                try:
                    before_pointer = ()
                    # The grounding image is the before image for a stable drag chain.
                    if proposal.drag_chain:
                        before_pointer = (screen,)
                    elif not hover_answer:
                        before_pointer = self._capture_pre_action_snapshot(
                            observed_identity,
                            decision.target_bounds,
                            request_id,
                            step_number,
                            reference_screen=screens[0] if len(screens) == 1 else None,
                        )
                    chain_surface = None
                    if proposal.drag_chain:
                        hits = self._observer.hit_test_at_point(point)
                        chain_surface = hits[0] if hits else None
                    dispatch = self._dispatch_click(
                        request_id=request_id,
                        step_number=step_number,
                        point=point,
                        description=proposal.description,
                        proposal=proposal,
                        transcript=transcript,
                        plan=plan,
                        api_key=api_key,
                        screen=screen,
                        expected_foreground_identity=observed_identity,
                        expected_window_bounds=decision.target_bounds,
                        capture_foreground_identity=decision.capture_foreground_identity,
                        validation_screen_bounds=validation_screen_bounds,
                        pointer_animation_enabled=pointer_animation_enabled,
                        use_native_cursor=use_native_cursor,
                        cursor_origin=cursor_origin,
                    )
                    origin, point = dispatch
                    if proposal.drag_chain:
                        self._record_click(
                            request_id=request_id,
                            step_number=step_number,
                            proposal=proposal,
                            screen=screen,
                            target_window_bounds=decision.target_bounds,
                            origin=origin,
                            point=self._target_point(screen, proposal) or point,
                            use_native_cursor=use_native_cursor,
                            event="screenshot_guided_pointer_action_dispatched",
                        )
                        completed_steps.append(
                            f"Completed the first drag on {proposal.description!r}."
                        )
                        remaining = (
                            max(0, step_limit - step_number)
                            if step_limit > 0 else len(proposal.drag_chain)
                        )
                        for sx, sy, ex, ey in proposal.drag_chain[:remaining]:
                            check_request_cancelled()
                            check_for_steering(completed_steps)
                            if callable(check_interruption):
                                check_interruption()
                            step_number += 1
                            stroke = replace(
                                proposal,
                                box_1000=(sx - 1, sy - 1, sx + 1, sy + 1),
                                drag_destination_box_1000=(ex - 1, ey - 1, ex + 1, ey + 1),
                                drag_chain=(),
                                screen_text_grounded=False,
                                screen_icon_label=None,
                            )
                            target = self._target_point(screen, stroke)
                            destination = self._target_point(
                                screen, replace(stroke, box_1000=stroke.drag_destination_box_1000)
                            )
                            if target is None or destination is None:
                                raise _ScreenshotGeometryChanged("drag_chain_target_unavailable")
                            for endpoint in (target, destination):
                                hits = self._observer.hit_test_at_point(endpoint)
                                if not hits or not self._same_uia_element(chain_surface, hits[0]):
                                    raise _ScreenshotGeometryChanged("drag_chain_surface_changed")
                            followup = self._dispatch_click(
                                request_id=request_id,
                                step_number=step_number,
                                point=target,
                                description=stroke.description,
                                proposal=stroke,
                                transcript=transcript,
                                plan=plan,
                                api_key=api_key,
                                screen=screen,
                                expected_foreground_identity=observed_identity,
                                expected_window_bounds=decision.target_bounds,
                                capture_foreground_identity=decision.capture_foreground_identity,
                                validation_screen_bounds=validation_screen_bounds,
                                pointer_animation_enabled=pointer_animation_enabled,
                                use_native_cursor=use_native_cursor,
                                cursor_origin=None,
                            )
                            self._record_click(
                                request_id=request_id,
                                step_number=step_number,
                                proposal=stroke,
                                screen=screen,
                                target_window_bounds=decision.target_bounds,
                                origin=followup[0],
                                point=target,
                                use_native_cursor=use_native_cursor,
                                event="screenshot_guided_drag_chain_step_dispatched",
                            )
                            point = followup[1]
                            completed_steps.append(
                                f"Completed a planned drag from {(sx, sy)} to {(ex, ey)}."
                            )
                        completed_steps.append(
                            "Inspect the resulting surface once. Do not repeat completed drags."
                        )
                    if proposal.hover_before_action_seconds is not None:
                        completed_steps.append(
                            f"Completed the proposed hover and {proposal.action_kind} chain."
                        )
                    if proposal.risk is ActionRisk.MEDIA_PLAYBACK and proposal.action_kind in {
                        "click",
                        "double_click",
                    }:
                        media_playback_dispatched = True
                        playback_failure_observed = False
                        playback_outcome_reassessments = 0
                        if playback_retry_allowed:
                            playback_recovery_count += 1
                    previous_action_was_playback = (
                        proposal.risk is ActionRisk.MEDIA_PLAYBACK
                        and proposal.action_kind in {"click", "double_click"}
                    )
                    previous_pointer = PreviousPointerAction(
                        kind=proposal.action_kind,
                        description=proposal.description,
                        point=point,
                        rectangle=screen.map_normalized_rectangle(proposal.box_1000),
                        window_bounds=decision.target_bounds,
                    )
                    if previous_action_was_playback:
                        playback_check_pending = True
                        last_playback_pointer = previous_pointer
                    if changed_interface_retry and proposal.action_kind in {
                        "click",
                        "double_click",
                    }:
                        changed_interface_retry_count += 1
                        self._diagnostics.record_event(
                            request_id,
                            "changed_interface_retry_dispatched",
                            step_number=step_number,
                            retry_count=changed_interface_retry_count,
                            evidence=proposal.ui_state,
                        )
                    previous_action_screens = screens
                    previous_action_point = point
                    before_last_action = before_pointer
                    last_action_summary = (
                        f"{proposal.action_kind.capitalize()} on {proposal.description!r}; "
                        f"expected: {proposal.expected_change or 'observe the result'}."
                    )
                    outcome_comparison_attempted = False
                    break
                except SteeringPending:
                    raise
                except _ScreenshotGeometryChanged as exc:
                    self._remember_text_rejection(
                        rejected_text_targets,
                        observed_identity,
                        proposal,
                        point,
                        exc,
                    )
                    self._diagnostics.record_event(
                        request_id,
                        "screenshot_target_context_changed_before_click",
                        step_number=step_number,
                        geometry_attempt=geometry_replans + 1,
                        max_geometry_replans=self._automation_limit("geometry_replans"),
                        reason=str(exc),
                        **exc.details,
                    )
                    if exc.pointer_route_started:
                        cursor_origin = point
                    if str(exc) == "visual_target_obscured_by_other_process":
                        blocked = (observed_identity, point, exc.details.get("hit_process_id"))
                        if blocked == previous_blocked_target:
                            self._diagnostics.record_event(
                                request_id,
                                "unchanged_blocked_target_stopped",
                                step_number=step_number,
                                point=point,
                            )
                            return translate("error.repeated_blocked_target"), None
                        previous_blocked_target = blocked
                    foreground_changed = str(exc) == "foreground_changed_before_click"
                    if not foreground_changed and geometry_replans >= self._automation_limit("geometry_replans"):
                        message = (
                            "Another window covers the requested app at the selected click "
                            "point. Move the target into view and retry the task."
                            if str(exc) == "target_not_topmost_at_click_point"
                            else "The window, display, or foreground kept changing while Munshi "
                            "prepared the next step. The task stopped without clicking."
                        )
                        return (
                            message,
                            None,
                        )
                    if not foreground_changed:
                        geometry_replans += 1
                    if exc.details.get("hover_completed"):
                        completed_steps.append(
                            f"Hovered {proposal.description!r}; the follow-up action is unconfirmed. "
                            "Reassess the current interface before acting."
                        )
                    completed_steps.append(
                        f"Target {proposal.description!r} at {point} was not clicked: "
                        f"{str(exc)[:120]}. Reassess the current interface."
                    )
                    continue
                except UserInterruptedPointerMove as exc:
                    self._diagnostics.record_event(
                        request_id,
                        "action_cancelled_by_pointer_movement",
                        step_number=step_number,
                        reason=str(exc),
                    )
                    return (
                        "I stopped because pointer movement, mouse input, or Escape interrupted the action.",
                        None,
                    )
                except ActionTargetChanged as exc:
                    self._diagnostics.record_event(
                        request_id,
                        "screenshot_target_context_unavailable_before_click",
                        step_number=step_number,
                        exception_type=type(exc).__name__,
                        exception_message=str(exc)[:300],
                    )
                    return (
                        "Munshi could not confirm that the next target window was safe to click. "
                        "The task stopped.",
                        None,
                    )
                except Exception as exc:
                    self._diagnostics.record_event(
                        request_id,
                        "screenshot_click_failed",
                        step_number=step_number,
                        exception_type=type(exc).__name__,
                        exception_message=str(exc)[:300],
                        failure_stage=getattr(exc, "failure_stage", None),
                        cursor_movement_failed=getattr(exc, "cursor_movement_failed", None),
                        target_position=getattr(exc, "target_position", None),
                        origin_position=getattr(exc, "origin_position", None),
                        native_details=getattr(exc, "native_details", None),
                    )
                    return translate("error.screen_action_stopped"), None

            if proposal.action_kind == "hover" and (
                proposal.hover_then_keys is not None or proposal.hover_then_text is not None
            ):
                delay = proposal.hover_before_action_seconds or 0.0
                completed_steps.append(
                    f"Hovered {proposal.description!r} at {point}; keyboard input is pending."
                )
                self._diagnostics.record_event(
                    request_id,
                    "hover_chain_hover_completed",
                    step_number=step_number,
                    point=point,
                    delay_seconds=delay,
                )
                time.sleep(delay)
                try:
                    self._validate_hover_chain_context(
                        request_id,
                        step_number,
                        observed_identity,
                        decision.target_bounds,
                        screen.screen_bounds,
                        point,
                        decision.capture_foreground_identity,
                    )
                except UserInterruptedPointerMove:
                    return translate("error.hover_chain_interrupted"), None
                except (ActionTargetChanged, OSError) as exc:
                    completed_steps.append(
                        f"Hover follow-up was not sent because its context changed ({type(exc).__name__}). "
                        "Reassess the current screen."
                    )
                    self._diagnostics.record_event(
                        request_id,
                        "hover_chain_context_changed",
                        step_number=step_number,
                        exception_type=type(exc).__name__,
                    )
                    cursor_origin = point
                    hovered_target = True
                    step_number += 1
                    continue
                if proposal.hover_then_text is not None:
                    text = proposal.hover_then_text
                    if (
                        typed_text_count
                        or not text_is_authorized(text, plan.original_request or transcript, plan.prepared_text)
                        or len(text) > MAX_DESKTOP_TEXT_CHARACTERS
                    ):
                        return translate("error.hover_chain_text_invalid"), None
                    try:
                        focus = self._focused_edit_for_point(observed_identity, point)
                    except Exception:
                        focus = None
                    if focus is None:
                        completed_steps.append(
                            "The hovered field could not be verified as focused. No text was entered."
                        )
                        self._diagnostics.record_event(
                            request_id,
                            "hover_chain_focus_unconfirmed",
                            step_number=step_number,
                        )
                        cursor_origin = point
                        hovered_target = True
                        step_number += 1
                        continue
                    try:
                        if not text_already_present(
                            plan.text_edit_mode.value, focus.get("value"), text
                        ):
                            self._dispatch_focused_text(
                                text, plan.text_edit_mode, focus, read_focus,
                                lambda: self._keyboard_target_is_current(decision),
                            )
                            completed_steps.append(
                                "Typed the requested text into the verified hovered field."
                            )
                        else:
                            completed_steps.append(
                                "The requested text was already present in the focused field."
                            )
                    except Exception as exc:
                        self._diagnostics.record_event(
                            request_id,
                            "hover_chain_keyboard_failed",
                            step_number=step_number,
                            exception_type=type(exc).__name__,
                            characters_sent=getattr(exc, "characters_sent", None),
                        )
                        return translate("error.sequence_input_uncertain"), None
                    typed_text_count += 1
                    require_text_entry = False
                    followup = "text"
                else:
                    try:
                        if not self._keyboard_target_is_current(decision):
                            raise ActionTargetChanged("keyboard_focus_changed_before_dispatch")
                        sent = self._tool_registry.call(
                            "press_keys",
                            {"keys": list(proposal.hover_then_keys), "allow_plain_key": True},
                        ).keys_sent
                    except Exception as exc:
                        self._diagnostics.record_event(
                            request_id,
                            "hover_chain_keyboard_failed",
                            step_number=step_number,
                            exception_type=type(exc).__name__,
                        )
                        return translate("error.sequence_input_uncertain"), None
                    completed_steps.append(f"Pressed {'+'.join(sent)} after hovering the target.")
                    followup = "keys"
                    if proposal.risk is ActionRisk.MEDIA_PLAYBACK:
                        media_playback_dispatched = True
                        previous_action_was_playback = True
                        playback_check_pending = True
                previous_action_screens = screens
                previous_action_point = point
                last_action_summary = f"Hovered {proposal.description!r} and sent {followup}."
                before_last_action = before_pointer
                outcome_comparison_attempted = False
                cursor_origin = point
                hovered_target = False
                self._diagnostics.record_event(
                    request_id,
                    "hover_chain_keyboard_completed",
                    step_number=step_number,
                    followup=followup,
                )
                interface_settle_pending = True
                pending_settle_seconds, pending_settle_source = _post_action_settle(proposal)
                pending_settle_action = "hover_then_" + followup
                step_number += 1
                continue
            if proposal.action_kind == "hover":
                hovered_target = True
                cursor_origin = point
                completed_steps.append(
                    f"Hovered {proposal.description!r} at {point}. "
                    f"Expected change: {proposal.expected_change or 'Inspect the interface for changes.'}"
                )
                self._diagnostics.record_event(
                    request_id,
                    "screenshot_guided_hover_dispatched",
                    step_number=step_number,
                    target=proposal.description,
                    target_x=point[0],
                    target_y=point[1],
                )
                if hover_answer:
                    self._diagnostics.record_event(
                        request_id, "screenshot_guidance_completed", step_count=len(completed_steps)
                    )
                    return hover_answer, None
                interface_settle_pending = True
                pending_settle_seconds, pending_settle_source = _post_action_settle(proposal)
                pending_settle_action = proposal.action_kind
                step_number += 1
                continue
            hovered_target = False
            require_text_entry = proposal.target_kind == "text_input"
            previous_targets.append(point)
            cursor_origin = point
            if not proposal.drag_chain:
                self._record_click(
                    request_id=request_id,
                    step_number=step_number,
                    proposal=proposal,
                    screen=screen,
                    target_window_bounds=decision.target_bounds,
                    origin=origin,
                    point=point,
                    use_native_cursor=use_native_cursor,
                    event="screenshot_guided_pointer_action_dispatched",
                )
            try:
                current_identity = (
                    observed_identity
                    if tracker is not None
                    else self._observer.foreground_identity()
                )
            except Exception as exc:
                self._diagnostics.record_event(
                    request_id,
                    "screenshot_next_foreground_unavailable",
                    step_number=step_number,
                    exception_type=type(exc).__name__,
                )
                return (
                    "Munshi completed a pointer action but could not inspect the next screen.",
                    None,
                )
            if proposal.ui_state:
                completed_steps.append(
                    f"Prior screen assessment (model observation): {proposal.ui_state}. "
                    f"Interface change: {proposal.interface_change}; goal: {proposal.goal_status}; "
                    f"previous action result: {proposal.action_result}."
                )
            completed_steps.append(
                f"{proposal.action_kind.replace('_', ' ').capitalize()} on {proposal.description!r}. "
                f"Expected change: {proposal.expected_change or 'Inspect the result.'}"
            )
            if proposal.click_then_type is not None:
                text = proposal.click_then_type
                if (
                    typed_text_count
                    or not text_is_authorized(text, plan.original_request or transcript, plan.prepared_text)
                    or len(text) > MAX_DESKTOP_TEXT_CHARACTERS
                ):
                    return (
                        "Munshi could not safely enter the requested text. The task stopped.",
                        None,
                    )
                try:

                    def read_focus(observed_identity=observed_identity, point=point, step_number=step_number):
                        try:
                            return self._focused_edit_for_point(observed_identity, point)
                        except Exception as exc:
                            self._diagnostics.record_event(
                                request_id,
                                "action_chain_focus_read_failed",
                                step_number=step_number,
                                exception_type=type(exc).__name__,
                            )
                            return None

                    focus = read_focus()
                    if focus is None or not self._keyboard_target_is_current(decision):
                        completed_steps.append(
                            "The field was clicked, but local focus verification was unavailable or failed. "
                            "No text was entered; inspect the current screen and choose the next action."
                        )
                        self._diagnostics.record_event(
                            request_id,
                            "action_chain_focus_unconfirmed",
                            step_number=step_number,
                        )
                    else:
                        typed_text_count += 1
                        already_present = text_already_present(
                            plan.text_edit_mode.value,
                            focus.get("value"),
                            text,
                        )
                        if already_present:
                            completed_steps.append(
                                "The requested text was already present in the focused field; "
                                "no text was entered."
                            )
                            self._diagnostics.record_event(
                                request_id,
                                "action_chain_text_entry_skipped_existing_value",
                                step_number=step_number,
                                character_count=len(text),
                            )
                        else:
                            self._tool_registry.call(
                                "type_text",
                                {"text": text, "mode": plan.text_edit_mode.value},
                            )
                            completed_steps.append(
                                "Typed the requested text into the locally verified field."
                            )
                            self._diagnostics.record_event(
                                request_id,
                                "action_chain_text_entered",
                                step_number=step_number,
                                character_count=len(text),
                            )
                        require_text_entry = False
                        if proposal.submit_after_typing:
                            focus = read_focus()
                            expected = text if plan.text_edit_mode.value == "update" else None
                            if (
                                expected is not None
                                and focus is not None
                                and focus.get("value") == expected
                                and self._keyboard_target_is_current(decision)
                            ):
                                if tracker is not None:
                                    tracker.expect_transition(source=observed_identity)
                                if self._tracks_surface(
                                    observed_identity
                                ) and not self._same_uia_element(
                                    focus,
                                    read_focus(),
                                ):
                                    raise ActionTargetChanged(
                                        "keyboard_focus_changed_before_dispatch"
                                    )
                                self._text_input.submit_search()
                                search_submitted = True
                                completed_steps.append("Submitted the verified search field.")
                                self._diagnostics.record_event(
                                    request_id,
                                    "action_chain_search_submitted",
                                    step_number=step_number,
                                )
                            else:
                                completed_steps.append(
                                    "Text was entered, but the field value or focus could not be verified. "
                                    "Enter was not sent; inspect the current field before submitting."
                                )
                                self._diagnostics.record_event(
                                    request_id,
                                    "action_chain_submission_unconfirmed",
                                    step_number=step_number,
                                )
                except Exception as exc:
                    self._diagnostics.record_event(
                        request_id,
                        "action_chain_failed",
                        step_number=step_number,
                        exception_type=type(exc).__name__,
                        characters_sent=getattr(exc, "characters_sent", None),
                    )
                    return (
                        "Munshi could not complete text entry safely. Check the field before retrying.",
                        None,
                    )
            step_number += 1
            interface_settle_pending = True
            pending_settle_seconds, pending_settle_source = _post_action_settle(proposal)
            pending_settle_action = proposal.action_kind

        return (
            f"Munshi reached the configured guide-step limit of {step_limit}. "
            "No further action was taken.",
            None,
        )

    def _save_diagnostic_images(
        self,
        request_id: str,
        screens: tuple[CapturedScreen, ...],
        *,
        step_number: int,
        planning_attempt: int,
        geometry_replan: int,
    ) -> None:
        """Save captured images even when screenshot preparation stops early."""
        for image_index, screen in enumerate(screens, start=1):
            stem = screen.file_name.rsplit(".", 1)[0]
            extension = ".webp" if screen.mime_type == "image/webp" else ".jpg"
            try:
                self._diagnostics.save_image(
                    request_id,
                    screen.image_bytes,
                    screen.mime_type,
                    (
                        f"action-step-{step_number:02d}-"
                        f"geometry-{geometry_replan:02d}-"
                        f"attempt-{planning_attempt:02d}-{stem}{extension}"
                    ),
                    screen.width,
                    screen.height,
                    local_diagnostic=True,
                )
            except OSError:
                self._diagnostics.record_event(
                    request_id,
                    "screenshot_diagnostics_save_failed",
                    step_number=step_number,
                    planning_attempt=planning_attempt,
                    image_index=image_index,
                )

    def _target_window_visible_on_captured_displays(
        self,
        target_identity: tuple[int, int],
        bounds: tuple[int, int, int, int],
    ) -> bool:
        """Check whether any interior sample of the target is topmost on the desktop."""
        left, top, right, bottom = bounds
        width = right - left
        height = bottom - top
        if width <= 0 or height <= 0:
            return False
        sample_ratios = (
            (0.5, 0.5),
            (0.25, 0.25),
            (0.75, 0.25),
            (0.25, 0.75),
            (0.75, 0.75),
        )
        for x_ratio, y_ratio in sample_ratios:
            point = (
                left + round(width * x_ratio),
                top + round(height * y_ratio),
            )
            try:
                hit_identities = self._observer.window_identities_at_screen_point(point)
            except Exception:
                continue
            if target_identity in hit_identities:
                return True
        return False

    def _retry_target_foreground(
        self,
        target_identity: tuple[int, int],
        initial_foreground_identity: tuple[int, int],
        *,
        request_id: str,
        step_number: int,
        planning_attempt: int,
    ) -> tuple[tuple[int, int], tuple[int, int, int, int]] | None:
        """Bring an unrenderable background target forward within the saved retry limit."""
        retry_count = self._foreground_retry_count.get()
        attempt_count = retry_count + 1
        callback = self._foreground_change_callback.get()
        current_identity = initial_foreground_identity
        if callback is not None and current_identity != target_identity:
            callback(current_identity)

        if self._foreground_activator is not None:
            animate, use_native_cursor = self._activation_pointer_settings.get()
            if not self._foreground_activator(
                target_identity,
                request_id,
                retry_count=retry_count,
                animate=animate,
                use_native_cursor=use_native_cursor,
            ):
                self._diagnostics.record_event(
                    request_id,
                    "screenshot_foreground_retries_exhausted",
                    step_number=step_number,
                    planning_attempt=planning_attempt,
                )
                return None
            try:
                if self._observer.foreground_identity() != target_identity:
                    return None
                return target_identity, self._observer.window_bounds_for_identity(target_identity)
            except Exception:
                return None

        for attempt in range(1, attempt_count + 1):
            self._diagnostics.record_event(
                request_id,
                "screenshot_foreground_retry_started",
                step_number=step_number,
                planning_attempt=planning_attempt,
                attempt=attempt,
                max_attempts=attempt_count,
                target_process_id=target_identity[1],
            )
            activation_error: Exception | None = None
            try:
                self._window_manager.activate_window(target_identity)
            except Exception as exc:
                activation_error = exc

            try:
                current_identity = self._observer.foreground_identity()
                if current_identity != target_identity:
                    raise RuntimeError("Windows did not foreground the target window.")
                target_bounds = self._observer.window_bounds_for_identity(target_identity)
            except Exception as exc:
                if callback is not None:
                    try:
                        latest_identity = self._observer.foreground_identity()
                    except Exception:
                        latest_identity = None
                    if latest_identity is not None and latest_identity != target_identity:
                        callback(latest_identity)
                failure = activation_error or exc
                self._diagnostics.record_event(
                    request_id,
                    "screenshot_foreground_retry_failed",
                    step_number=step_number,
                    planning_attempt=planning_attempt,
                    attempt=attempt,
                    exception_type=type(failure).__name__,
                    failure_code=getattr(failure, "failure_code", "foreground_not_restored"),
                )
                continue

            self._diagnostics.record_event(
                request_id,
                "screenshot_foreground_retry_succeeded",
                step_number=step_number,
                planning_attempt=planning_attempt,
                attempt=attempt,
                target_process_id=target_identity[1],
            )
            return current_identity, target_bounds

        self._diagnostics.record_event(
            request_id,
            "screenshot_foreground_retries_exhausted",
            step_number=step_number,
            planning_attempt=planning_attempt,
            attempt_count=attempt_count,
            retry_count=retry_count,
            target_process_id=target_identity[1],
        )
        return None

    def _capture_app_only(
        self,
        *,
        target_identity: tuple[int, int],
        foreground_identity: tuple[int, int],
        bounds: tuple[int, int, int, int],
        request_id: str,
        step_number: int,
        planning_attempt: int,
        prefer_native: bool,
        window_only: bool = False,
    ) -> CapturedScreen | None:
        """Capture the target window when its geometry supports a reliable crop."""
        try:
            displays = self._screen_capture.display_bounds()
            capture_bounds = _visible_window_bounds(bounds, displays)
            if capture_bounds is None:
                raise ValueError("window_not_visible_on_displays")
            try:
                current_session = window_tool_session.get()
                if (
                    current_session is not None
                    and callable(getattr(type(self._screen_capture), "capture_native_window", None))
                    and self._tool_registry.get_definition("capture_window_snapshot") is not None
                ):
                    try:
                        window_id = current_session.register(target_identity)
                        snapshot = self._tool_registry.call(
                            "capture_window_snapshot", {"window_id": window_id}
                        )
                        snapshot_id = snapshot.snapshot["snapshot_id"]
                        screen = snapshot_screen(
                            current_session.snapshots.get(snapshot_id),
                            self._screen_capture,
                        )
                        if not prefer_native:
                            screen = self._render_navigation_screen(screen)
                    except Exception as exc:
                        self._diagnostics.record_event(
                            request_id,
                            "shared_snapshot_capture_failed",
                            step_number=step_number,
                            exception_type=type(exc).__name__,
                            exception_message=str(exc)[:300],
                        )
                        screen = self._tool_registry.call(
                            "capture_window",
                            {"handle": target_identity[0]},
                        ).screen
                else:
                    screen = self._tool_registry.call(
                        "capture_window",
                        {"handle": target_identity[0]},
                    ).screen
                if not isinstance(screen, CapturedScreen) or screen.screen_bounds is None:
                    raise ValueError("invalid_window_capture")
                left, top, right, bottom = screen.screen_bounds
                if not (
                    bounds[0] <= left < right <= bounds[2]
                    and bounds[1] <= top < bottom <= bounds[3]
                ):
                    raise ValueError("window_capture_bounds_mismatch")
                self._diagnostics.record_event(
                    request_id,
                    "app_window_capture_completed",
                    step_number=step_number,
                    capture_backend=screen.capture_backend,
                    fallback_reason=screen.capture_fallback_reason,
                    screen_bounds=screen.screen_bounds,
                )
                return replace(screen, label="Target app window (window capture)")
            except Exception as exc:
                self._diagnostics.record_event(
                    request_id,
                    "app_window_capture_failed",
                    step_number=step_number,
                    exception_type=type(exc).__name__,
                    exception_message=str(exc)[:300],
                )
            if window_only:
                return None
            if (
                foreground_identity != target_identity
                and not self._target_window_visible_on_captured_displays(
                    target_identity, capture_bounds
                )
            ):
                return None
            return self._capture_navigation_region(
                capture_bounds,
                prefer_native=prefer_native,
                timing_callback=lambda stage, duration: self._diagnostics.record_event(
                    request_id,
                    "screen_capture_stage_timing",
                    step_number=step_number,
                    planning_attempt=planning_attempt,
                    stage=stage,
                    duration_ms=duration,
                ),
            )
        except Exception as exc:
            self._diagnostics.record_event(
                request_id,
                "app_only_capture_failed",
                step_number=step_number,
                planning_attempt=planning_attempt,
                exception_type=type(exc).__name__,
            )
            return None

    def _capture_navigation_region(
        self, bounds, *, prefer_native: bool, timing_callback=None
    ) -> CapturedScreen:
        current = window_tool_session.get()
        native_capture = getattr(type(self._screen_capture), "capture_native_region", None)
        if current is None or not callable(native_capture) or not prefer_native:
            return self._screen_capture.capture_window_region(
                bounds,
                **({"timing_callback": timing_callback} if timing_callback else {}),
            )
        image = self._screen_capture.capture_native_region(bounds, timing_callback=timing_callback)
        snapshot = current.snapshots.add(image, bounds, source="region")
        screen = snapshot_screen(snapshot, self._screen_capture)
        return replace(
            screen,
            label="Visible target app window region",
            file_name="target-app-window-region.webp",
            capture_backend="unknown",
        )

    def _capture_navigation_displays(self, *, prefer_native: bool, timing_callback):
        current = window_tool_session.get()
        if (
            prefer_native
            and current is not None
            and callable(getattr(type(self._screen_capture), "capture_native_displays", None))
        ):
            try:
                result = self._tool_registry.call("capture_display_snapshots", {})
                return tuple(
                    replace(
                        snapshot_screen(
                            current.snapshots.get(snapshot["snapshot_id"]),
                            self._screen_capture,
                        ),
                        label=f"Display {index}",
                        file_name=f"display-{index:02d}.webp",
                        capture_backend="unknown",
                    )
                    for index, snapshot in enumerate(result.snapshots, 1)
                )
            except (OSError, RuntimeError, ValueError, ScreenCaptureError) as exc:
                timing_callback(f"native_display_snapshot_failed_{type(exc).__name__}", 0)
        return tuple(
            self._tool_registry.call(
                "capture_displays",
                {},
                execution_context=timing_callback,
            ).screens
        )

    def _render_navigation_screen(self, screen: CapturedScreen) -> CapturedScreen:
        if screen.image_bytes:
            return screen
        if screen.snapshot_id is None:
            raise ValueError("navigation_image_unavailable")
        rendered = self._tool_registry.call(
            "render_snapshot",
            {"snapshot_id": screen.snapshot_id},
        ).screen
        if not rendered.image_bytes or rendered.screen_bounds != screen.screen_bounds:
            raise ValueError("navigation_image_geometry_changed")
        suffix = ".webp" if rendered.mime_type == "image/webp" else ".jpg"
        return replace(
            rendered,
            label=screen.label,
            capture_backend=screen.capture_backend,
            file_name=screen.file_name.rsplit(".", 1)[0] + suffix,
        )

    @staticmethod
    def _copy_navigation_pixels(screen: CapturedScreen):
        from PIL import Image

        if screen.image_bytes:
            return Image.open(BytesIO(screen.image_bytes))
        current = window_tool_session.get()
        if current is None or screen.snapshot_id is None:
            raise ValueError("navigation_image_unavailable")
        snapshot, image = current.snapshots.copy(screen.snapshot_id)
        if snapshot.bounds != screen.screen_bounds:
            image.close()
            raise ValueError("navigation_image_geometry_changed")
        return closing(image)

    def _screen_text_first_enabled(self) -> bool:
        provider = self._screen_text_first_enabled_provider
        return bool(provider and provider())

    @staticmethod
    def _remember_text_rejection(
        rejected: list[_RejectedTextTarget],
        identity: tuple[int, int],
        proposal: VisualTargetProposal,
        point: tuple[int, int],
        error: _ScreenshotGeometryChanged,
    ) -> None:
        if proposal.screen_text_grounded and str(error) == "screen_text_target_not_verified":
            rejected.append(
                _RejectedTextTarget(
                    identity, point, normalize_text(proposal.description), str(error)
                )
            )

    def _mark_rejected_text_targets(
        self,
        screen_map: ScreenTextMap,
        screens: tuple[CapturedScreen, ...],
        rejected: list[_RejectedTextTarget],
        identity: tuple[int, int],
        request_id: str,
        step_number: int,
    ) -> ScreenTextMap:
        """Keep a rejected label unavailable until a new hit test supports it."""
        window_rejections = [item for item in rejected if item.identity == identity]
        if not window_rejections:
            return screen_map
        elements = []
        for row in screen_map.elements:
            if row.kind == "text":
                point = screens[row.screen_index].map_normalized_center(row.box_1000)
                previous = next(
                    (
                        item
                        for item in reversed(window_rejections)
                        if item.label == normalize_text(row.text)
                        and self._points_are_near(item.point, point)
                    ),
                    None,
                )
                if previous is not None:
                    hit = self._query_uia_element_at_point(
                        point,
                        request_id=request_id,
                        step_number=step_number,
                        phase="rejected_text_target",
                    )
                    if (
                        hit is None
                        or hit.get("process_id") != identity[1]
                        or self._resolve_screen_text_control(point, row.text, hit) is None
                    ):
                        self._diagnostics.record_event(
                            request_id,
                            "unchanged_text_target_excluded",
                            step_number=step_number,
                            point=point,
                            target=row.text,
                            reason=previous.reason,
                        )
                        row = replace(
                            row, click_rejection="no matching actionable control verified"
                        )
            elements.append(row)
        return replace(screen_map, elements=tuple(elements))

    def _observe_screen_text(self, screens, goal, request_id, step_number, *, hover_point=None, prefer_text_label=None):
        started = time.perf_counter()
        text_limit = (
            self._screen_map_text_limit_provider() if self._screen_map_text_limit_provider else 256
        )

        def record(event, **details):
            self._diagnostics.record_event(request_id, event, step_number=step_number, **details)

        def describe(screen):
            return describe_capture(
                screen,
                self._tool_registry,
                self._screen_capture,
                icon_region=self._screen_icon_region(screen, hover_point),
                record=record,
                observer=self._observer,
                prefer_text_label=prefer_text_label,
            )

        if len(screens) > 1:
            with ThreadPoolExecutor(max_workers=min(4, len(screens))) as workers:
                jobs = [workers.submit(copy_context().run, describe, screen) for screen in screens]
                result = build_screen_text_map((job.result() for job in jobs), goal, text_limit)
        else:
            result = build_screen_text_map(map(describe, screens), goal, text_limit)
        self._diagnostics.record_event(
            request_id,
            "screen_text_map_prepared",
            step_number=step_number,
            surface_count=len(result.surfaces),
            element_count=len(result.elements),
            omitted_lines=result.omitted_lines,
            unavailable_surfaces=result.unavailable_surfaces,
            omitted_elements=[
                {
                    "reason": item.reason,
                    "text": item.element.text,
                    "kind": item.element.kind,
                    "screen_index": item.element.screen_index,
                    "box_1000": item.element.box_1000,
                    "similarity": item.element.similarity,
                    "label_source": item.element.label_source,
                }
                for item in result.omitted_elements
            ],
            duration_ms=round((time.perf_counter() - started) * 1000),
        )
        return result

    @staticmethod
    def _screen_icon_region(screen, hover_point):
        if hover_point is None or screen.screen_bounds is None:
            return None
        x, y = hover_point
        left, top, right, bottom = screen.screen_bounds
        if not (left <= x < right and top <= y < bottom):
            return None
        return max(left, x - 320), max(top, y - 320), min(right, x + 320), min(bottom, y + 320)

    def _capture_pre_action_snapshot(
        self,
        identity: tuple[int, int],
        bounds: tuple[int, int, int, int],
        request_id: str,
        step_number: int,
        *,
        reference_screen: CapturedScreen | None = None,
    ) -> tuple[CapturedScreen, ...]:
        """Keep a fresh full-window image locally for a possible later comparison."""
        started = time.perf_counter()
        try:

            def window_is_ready() -> bool:
                tracker = self._surface_tracker.get()
                surface_is_current = (
                    tracker.is_exposed(identity)
                    if tracker is not None and tracker.identity == identity
                    else self._observer.foreground_identity() == identity
                )
                return (
                    surface_is_current
                    and self._observer.window_bounds_for_identity(identity) == bounds
                )

            if not window_is_ready():
                raise ValueError("window_not_ready")
            if reference_screen and reference_screen.capture_backend == "windows_graphics_capture":
                screen = self._screen_capture.capture_window(identity[0])
                capture_bounds = reference_screen.screen_bounds
                if (
                    not isinstance(screen, CapturedScreen)
                    or screen.capture_backend != "windows_graphics_capture"
                ):
                    raise ValueError("window_capture_backend_changed")
            else:
                capture_bounds = _visible_window_bounds(
                    bounds, self._screen_capture.display_bounds()
                )
                if capture_bounds is None:
                    raise ValueError("window_not_visible_on_displays")
                screen = self._screen_capture.capture_window_region(capture_bounds)
            if (
                not isinstance(screen, CapturedScreen)
                or screen.screen_bounds != capture_bounds
                or not window_is_ready()
            ):
                raise ValueError("window_changed_during_capture")
            self._diagnostics.record_event(
                request_id,
                "pre_action_snapshot_captured",
                step_number=step_number,
                duration_ms=round((time.perf_counter() - started) * 1000),
                image_size=[screen.width, screen.height],
                screen_bounds=capture_bounds,
                capture_backend=screen.capture_backend,
            )
            return (screen,)
        except Exception as exc:
            self._diagnostics.record_event(
                request_id,
                "pre_action_snapshot_unavailable",
                step_number=step_number,
                duration_ms=round((time.perf_counter() - started) * 1000),
                exception_type=type(exc).__name__,
            )
            return ()

    def _capture_and_plan(
        self,
        *,
        transcript: str,
        plan: RequestPlan,
        completed_steps: tuple[str, ...],
        api_key: str,
        model_id: str,
        request_id: str,
        step_number: int,
        expected_foreground_identity: tuple[int, int],
        allow_completion: bool,
        allow_text_input: bool,
        require_text_entry: bool,
        planning_attempt: int,
        geometry_replan: int,
        previous_action_screens: tuple[CapturedScreen, ...] = (),
        previous_action_point: tuple[int, int] | None = None,
        force_previous_comparison: bool = False,
        previous_pointer: PreviousPointerAction | None = None,
        pointer_context_mode: str = "off",
        grid_enabled: bool = False,
        hovered_target: bool = False,
        desktop_context: bool = False,
        allow_local_sequences: bool = True,
        ocr_ambiguity: OcrTargetAmbiguity | None = None,
        rejected_text_targets: list[_RejectedTextTarget] | None = None,
    ) -> _VisualDecision | None:
        use_screen_text = bool(
            ocr_ambiguity is not None or rejected_text_targets or self._screen_text_first_enabled()
        )
        capture_started = time.perf_counter()
        try:
            capture_foreground_identity = self._observer.foreground_identity()
        except Exception as exc:
            self._diagnostics.record_event(
                request_id,
                "screenshot_foreground_observation_failed",
                step_number=step_number,
                planning_attempt=planning_attempt,
                exception_type=type(exc).__name__,
            )
            return None

        session = window_tool_session.get()
        selected_window = session.selected_capture_window if session is not None else None
        tracker = self._surface_tracker.get()
        target_unresolved = tracker is not None and tracker.needs_desktop_capture
        if selected_window is not None and (
            expected_foreground_identity != selected_window or target_unresolved or desktop_context
        ):
            self._diagnostics.record_event(
                request_id, "screenshot_selection_scope_unavailable",
                step_number=step_number, planning_attempt=planning_attempt,
            )
            return None
        desktop_context = desktop_context or target_unresolved
        if target_unresolved:
            expected_foreground_identity = capture_foreground_identity
        try:
            desktop_target_result = self._window_manager.is_desktop_window(
                expected_foreground_identity
            )
        except Exception:
            desktop_target_result = False
        # Adapters must make this explicit. Treat an unavailable or malformed
        # response as an ordinary app target instead of changing capture scope.
        is_desktop_target = target_unresolved or desktop_target_result is True
        process_status = getattr(self._window_manager, "process_status", None)
        if not is_desktop_target and callable(process_status):
            process_check_started = time.perf_counter()
            try:
                status = process_status(expected_foreground_identity[1])
            except Exception:
                status = "unknown"
            self._diagnostics.record_event(
                request_id,
                "target_process_status_checked",
                step_number=step_number,
                planning_attempt=planning_attempt,
                process_id=expected_foreground_identity[1],
                status=status,
                duration_ms=round((time.perf_counter() - process_check_started) * 1000),
            )
            if status == "exited":
                raise _ScreenshotGeometryChanged(
                    "target_process_exited",
                    details={"process_id": expected_foreground_identity[1]},
                )
        if is_desktop_target:
            displays = self._screen_capture.display_bounds()
            if not displays:
                return None
            target_bounds = displays[0]
            if not target_unresolved:
                try:
                    target_bounds = (
                        _display_containing_point(displays, self._pointer.position())
                        or target_bounds
                    )
                except (TypeError, OSError, RuntimeError):
                    pass
        else:
            lifecycle_state = self._target_window_lifecycle_state(
                expected_foreground_identity,
                request_id=request_id,
                step_number=step_number,
                phase="before_capture",
            )
            if lifecycle_state in {"hidden", "cloaked"}:
                raise _ScreenshotGeometryChanged(
                    f"target_window_{lifecycle_state}",
                    details={"process_id": expected_foreground_identity[1]},
                )
            try:
                target_bounds = self._observer.window_bounds_for_identity(
                    expected_foreground_identity
                )
            except Exception as exc:
                self._diagnostics.record_event(
                    request_id,
                    "screenshot_target_window_unavailable",
                    step_number=step_number,
                    planning_attempt=planning_attempt,
                    exception_type=type(exc).__name__,
                    exception_message=str(exc)[:500],
                    target_window_handle=expected_foreground_identity[0],
                    target_process_id=expected_foreground_identity[1],
                )
                raise _ScreenshotGeometryChanged(
                    "target_window_unavailable_for_capture",
                    details={"exception_type": type(exc).__name__},
                ) from exc

        app_screen = None
        try:
            displays = self._screen_capture.display_bounds()
            self._diagnostics.record_event(
                request_id,
                "window_visibility_checked",
                step_number=step_number,
                window_bounds=target_bounds,
                display_bounds=displays,
                fully_visible=window_is_fully_visible(target_bounds, displays),
            )
        except Exception as exc:
            self._diagnostics.record_event(
                request_id,
                "window_visibility_check_failed",
                step_number=step_number,
                exception_type=type(exc).__name__,
            )
        observed_surface = not target_unresolved and self._tracks_surface(
            expected_foreground_identity
        )
        if selected_window is not None:
            if not is_desktop_target:
                app_screen = self._capture_app_only(
                    target_identity=selected_window,
                    foreground_identity=capture_foreground_identity,
                    bounds=target_bounds,
                    request_id=request_id,
                    step_number=step_number,
                    planning_attempt=planning_attempt,
                    prefer_native=use_screen_text,
                    window_only=True,
                )
            if app_screen is None:
                self._diagnostics.record_event(
                    request_id, "screenshot_selection_scope_unavailable",
                    step_number=step_number, planning_attempt=planning_attempt,
                )
                return None
        elif observed_surface and not desktop_context and not is_desktop_target:
            try:
                if tracker.is_exposed(expected_foreground_identity):
                    bounds = _visible_window_bounds(
                        target_bounds, self._screen_capture.display_bounds()
                    )
                    if bounds is not None:
                        captured = self._capture_navigation_region(
                            bounds, prefer_native=use_screen_text
                        )
                        if captured.screen_bounds == bounds:
                            app_screen = replace(captured, label="Visible interaction surface")
            except Exception as exc:
                self._diagnostics.record_event(
                    request_id,
                    "interaction_surface_capture_failed",
                    step_number=step_number,
                    exception_type=type(exc).__name__,
                )
        elif plan.application_reference and not desktop_context and not is_desktop_target:
            app_screen = self._capture_app_only(
                target_identity=expected_foreground_identity,
                foreground_identity=capture_foreground_identity,
                bounds=target_bounds,
                request_id=request_id,
                step_number=step_number,
                planning_attempt=planning_attempt,
                prefer_native=use_screen_text,
            )
        display_screens = ()
        if app_screen is not None:
            screens = (app_screen,)
        else:
            try:
                display_screens = self._capture_navigation_displays(
                    prefer_native=use_screen_text,
                    timing_callback=lambda stage, duration: self._diagnostics.record_event(
                        request_id,
                        "screen_capture_stage_timing",
                        step_number=step_number,
                        planning_attempt=planning_attempt,
                        stage=stage,
                        duration_ms=duration,
                    ),
                )
            except Exception as exc:
                self._diagnostics.record_event(
                    request_id,
                    "screenshot_displays_capture_failed",
                    step_number=step_number,
                    planning_attempt=planning_attempt,
                    exception_type=type(exc).__name__,
                )
                return None
            screens = display_screens

        if not screens or any(
            screen.screen_bounds is None or screen.width < 1 or screen.height < 1
            for screen in screens
        ):
            self._diagnostics.record_event(
                request_id,
                "screenshot_displays_capture_unusable",
                step_number=step_number,
                planning_attempt=planning_attempt,
                display_count=len(display_screens),
                image_count=len(screens),
            )
            return None

        hover_observation = ""
        if hovered_target:
            comparison_started = time.perf_counter()
            comparison = compare_hover_region(
                previous_action_screens,
                screens,
                previous_pointer,
                target_bounds,
                open_screen=self._copy_navigation_pixels,
            )
            self._diagnostics.record_event(
                request_id,
                "hover_pixel_comparison_completed",
                step_number=step_number,
                planning_attempt=planning_attempt,
                status=comparison.status,
                reason=comparison.reason,
                changed_fraction=comparison.changed_fraction,
                duration_ms=round((time.perf_counter() - comparison_started) * 1000),
            )
            section = (
                comparison.status
                if comparison.status in {"unchanged", "changed"}
                else "unavailable"
            )
            hover_observation = render_prompt_section("hover_observations.md", section)

        include_previous = False
        if self._include_previous_visual_state_provider and ocr_ambiguity is None:
            try:
                include_previous = bool(self._include_previous_visual_state_provider())
            except (OSError, TypeError, ValueError):
                pass
        previous_source = None
        if not include_previous:
            change_summary = "Use the current screen and action history to assess the result."
            evidence_mode = "previous_image_disabled"
            force_previous_comparison = False
        elif force_previous_comparison or previous_action_screens:
            change_summary = "The pre-action image could not be safely compared."
            evidence_mode = "comparison_unavailable"
            expected_bounds = (
                app_screen.screen_bounds
                if app_screen is not None
                else _visible_window_bounds(target_bounds, self._screen_capture.display_bounds())
            )
            matches = [
                before
                for before in previous_action_screens
                if before.screen_bounds == expected_bounds
                and any(
                    current.screen_bounds == before.screen_bounds
                    and current.capture_backend == before.capture_backend
                    for current in screens
                )
            ]
            if len(matches) == 1:
                previous_source = matches[0]
                change_summary = "A full-window image was captured before the last action."
                evidence_mode = "unclear_outcome_previous_image"
        else:
            _, change_summary, evidence_mode = prepare_visual_change_context(
                previous_action_screens,
                screens,
                previous_action_point,
                include_previous_image=False,
            )

        pointer_context = ""
        if previous_pointer and pointer_context_mode != "off":
            pointer_context = (
                f"Previous pointer action: {previous_pointer.kind} on "
                f"{previous_pointer.description!r}. Later keyboard actions: "
                f"{list(previous_pointer.intervening_actions)}. "
                "Reassess the current screen; the previous action does not prove success."
            )

        prepared_images = None
        rendered_screens = screens

        def prepare_images() -> VisualImageContext:
            nonlocal prepared_images, rendered_screens
            if prepared_images is None:
                started = time.perf_counter()
                rendered_screens = self._render_navigation_screens(screens)
                prepared_images = self._prepare_navigation_images(
                    rendered_screens,
                    previous_source,
                    previous_pointer,
                    pointer_context_mode,
                    target_bounds=target_bounds,
                    grid_enabled=grid_enabled,
                    request_id=request_id,
                    step_number=step_number,
                    planning_attempt=planning_attempt,
                    geometry_replan=geometry_replan,
                    require_previous=force_previous_comparison,
                )
                self._diagnostics.record_event(
                    request_id,
                    "navigation_images_prepared",
                    step_number=step_number,
                    duration_ms=round((time.perf_counter() - started) * 1000),
                    image_count=len(prepared_images.current),
                    image_byte_count=sum(len(s.image_bytes) for s in prepared_images.current),
                )
            return prepared_images

        if not use_screen_text:
            if force_previous_comparison and previous_source is None:
                images = VisualImageContext(screens, instructions=pointer_context)
            else:
                images = prepare_images()
            previous_evidence = images.previous
            planner_screens = images.current
            pointer_context = images.instructions or pointer_context
        else:
            previous_evidence = ()
            planner_screens = screens
        if previous_action_screens:
            self._diagnostics.record_event(
                request_id,
                "visual_change_context_prepared",
                step_number=step_number,
                planning_attempt=planning_attempt,
                mode=evidence_mode,
                summary=change_summary,
                previous_image_available=previous_source is not None,
                image_sizes=[[s.width, s.height] for s in previous_evidence],
                image_bounds=[s.screen_bounds for s in previous_evidence],
            )
        image_byte_count = sum(len(screen.image_bytes) for screen in planner_screens)
        self._diagnostics.record_event(
            request_id,
            "screenshot_displays_capture_completed",
            step_number=step_number,
            planning_attempt=planning_attempt,
            duration_ms=round((time.perf_counter() - capture_started) * 1_000),
            display_count=len(display_screens),
            capture_count=len(screens),
            image_count=sum(bool(screen.image_bytes) for screen in planner_screens),
            image_sizes=[f"{screen.width}x{screen.height}" for screen in screens],
            image_byte_count=image_byte_count,
            encoding_deferred=any(not screen.image_bytes for screen in screens),
            previous_image_count=len(previous_evidence),
            previous_image_byte_count=sum(len(screen.image_bytes) for screen in previous_evidence),
            available_image_count=len(screens) + len(previous_evidence),
            available_image_byte_count=image_byte_count
            + sum(len(screen.image_bytes) for screen in previous_evidence),
            capture_scope=(
                "interaction_surface"
                if observed_surface and app_screen is not None
                else "app_window"
                if app_screen is not None
                else "all_displays"
            ),
            target_bounds=target_bounds,
            capture_foreground_identity=capture_foreground_identity,
            window_capture_included=app_screen is not None,
            target_unresolved=target_unresolved,
            geometry_replan=geometry_replan,
        )
        if not is_desktop_target and not self._revalidate_captured_window(
            target_identity=expected_foreground_identity,
            target_bounds=target_bounds,
            capture_foreground_identity=capture_foreground_identity,
            request_id=request_id,
            step_number=step_number,
            planning_attempt=planning_attempt,
            phase="after_capture",
            background_capture=bool(
                app_screen and app_screen.capture_backend == "windows_graphics_capture"
            ),
        ):
            return None

        if force_previous_comparison and previous_source is None:
            self._diagnostics.record_event(
                request_id,
                "outcome_comparison_unavailable",
                step_number=step_number,
                reason=evidence_mode,
            )
            return _VisualDecision(
                screens,
                expected_foreground_identity,
                target_bounds,
                capture_foreground_identity,
                VisualTargetProposal(
                    message=(
                        "Munshi could not compare the previous window with the current view. "
                        "The task stopped without another action."
                    )
                ),
            )

        surface_focus = (
            self._focused_surface_edit(expected_foreground_identity) if observed_surface else None
        )
        planner_started = time.perf_counter()
        described_snapshot = None
        try:
            self._diagnostics.record_event(
                request_id,
                "visual_only_uia_observation_skipped",
                step_number=step_number,
                planning_attempt=planning_attempt,
            )
            window_session = window_tool_session.get()
            ocr_window_id = (
                window_session.register(expected_foreground_identity)
                if window_session is not None and not is_desktop_target and not observed_surface
                else None
            )
            text_options = {}
            if use_screen_text:
                screen_goal = f"{transcript} {plan.target_description or ''}"
                if ocr_ambiguity is not None:
                    screen_goal += " " + " ".join(ocr_ambiguity.labels)
                    self._diagnostics.record_event(
                        request_id,
                        "ocr_ambiguity_text_handoff",
                        step_number=step_number,
                        candidate_count=ocr_ambiguity.count,
                    )
                screen_map = self._observe_screen_text(
                    screens,
                    screen_goal,
                    request_id,
                    step_number,
                    prefer_text_label=(
                        explicit_click_label(transcript)
                        if plan.intent is RequestIntent.CLICK and not rejected_text_targets
                        else None
                    ),
                    hover_point=(
                        previous_pointer.point
                        if hovered_target
                        and previous_pointer
                        and previous_pointer.window_bounds == target_bounds
                        else None
                    ),
                )
                if rejected_text_targets:
                    screen_map = self._mark_rejected_text_targets(
                        screen_map,
                        screens,
                        rejected_text_targets,
                        expected_foreground_identity,
                        request_id,
                        step_number,
                    )
                text_options = {
                    "screen_text": screen_map,
                    "require_pixel_verification": plan.playback_is_complete_goal,
                    "prepare_images": prepare_images,
                }
                if len(screens) == 1 and screens[0].snapshot_id:
                    described_snapshot = (screens[0].snapshot_id, screen_map.for_model())
                if ocr_ambiguity is not None:
                    text_options["ocr_ambiguity"] = ocr_ambiguity
            proposal = self._planner.propose_visual_target(
                plan.original_request or transcript,
                plan.target_description or transcript,
                completed_steps
                + ((pointer_context,) if pointer_context else ())
                + ((hover_observation,) if hover_observation else ())
                + (
                    (
                        "Current capture covers whole monitors. No interaction target is confirmed yet. "
                        "Use the visible state to identify the current control or system surface.",
                    )
                    if target_unresolved
                    else ()
                ),
                planner_screens,
                api_key,
                model_id,
                plan.environment_context,
                allow_completion=allow_completion,
                allow_text_input=allow_text_input,
                require_text_entry=require_text_entry,
                allow_search_submit=allow_text_input,
                previous_action_screens=previous_evidence,
                hovered_target=hovered_target,
                ocr_window_id=ocr_window_id,
                allow_local_sequences=allow_local_sequences,
                teaching_mode=plan.teaching_mode,
                verification_artifact=plan.verification_artifact,
                **text_options,
            )
        except Exception as exc:
            self._diagnostics.record_event(
                request_id,
                "screenshot_target_planning_failed",
                step_number=step_number,
                planning_attempt=planning_attempt,
                exception_type=type(exc).__name__,
                failure_code=getattr(exc, "failure_code", "unexpected_error"),
                **getattr(exc, "details", {}),
            )
            if isinstance(exc, VisualTargetPlanningError):
                raise
            raise VisualTargetPlanningError("unexpected_planner_error") from exc
        if proposal is None:
            self._diagnostics.record_event(
                request_id,
                "screenshot_target_planning_failed",
                step_number=step_number,
                planning_attempt=planning_attempt,
                exception_type="MissingProposal",
                failure_code="proposal_unavailable",
            )
            raise VisualTargetPlanningError("proposal_unavailable")
        if app_screen is not None:
            app_screen = rendered_screens[0]
        screens = (*rendered_screens, *proposal.additional_screens)
        try:
            if not is_desktop_target and not self._revalidate_captured_window(
                target_identity=expected_foreground_identity,
                target_bounds=target_bounds,
                capture_foreground_identity=capture_foreground_identity,
                request_id=request_id,
                step_number=step_number,
                planning_attempt=planning_attempt,
                phase="after_planning",
                background_capture=bool(
                    app_screen and app_screen.capture_backend == "windows_graphics_capture"
                ),
            ):
                return None
        except _ScreenshotGeometryChanged as exc:
            if str(exc).startswith("target_window_revalidation_failed_"):
                raise
            translated = self._translate_window_proposal(
                screens=screens,
                proposal=proposal,
                app_screen=app_screen,
                target_identity=expected_foreground_identity,
                original_bounds=target_bounds,
                request_id=request_id,
                step_number=step_number,
            )
            if translated is None:
                raise
            screens, target_bounds = translated
            capture_foreground_identity = expected_foreground_identity
        event = (
            "screenshot_guided_step_planning_completed"
            if allow_completion
            else "screenshot_target_planning_completed"
        )
        self._diagnostics.record_event(
            request_id,
            event,
            step_number=step_number,
            planning_attempt=planning_attempt,
            duration_ms=round((time.perf_counter() - planner_started) * 1_000),
            proposal_available=proposal is not None,
            image_count=len(screens),
            completed_step_count=len(completed_steps),
            geometry_replan=geometry_replan,
        )
        return _VisualDecision(
            screens,
            expected_foreground_identity,
            target_bounds,
            capture_foreground_identity,
            proposal,
            surface_focus,
            target_unresolved,
            described_snapshot,
        )

    def _render_navigation_screens(self, screens):
        deferred = [screen for screen in screens if not screen.image_bytes]
        if len(deferred) <= 1:
            return tuple(self._render_navigation_screen(screen) for screen in screens)
        with ThreadPoolExecutor(max_workers=min(4, len(deferred))) as workers:
            jobs = [
                workers.submit(copy_context().run, self._render_navigation_screen, screen)
                for screen in deferred
            ]
            results = iter(job.result() for job in jobs)
            return tuple(screen if screen.image_bytes else next(results) for screen in screens)

    def _prepare_navigation_images(
        self,
        screens,
        previous_source,
        previous_pointer,
        pointer_context_mode,
        *,
        target_bounds,
        grid_enabled,
        request_id,
        step_number,
        planning_attempt,
        geometry_replan,
        require_previous,
    ) -> VisualImageContext:
        save_options = dict(
            step_number=step_number,
            planning_attempt=planning_attempt,
            geometry_replan=geometry_replan,
        )
        previous = ()
        pointer_context = ""
        if previous_source is not None:
            try:
                previous = (resize_previous_screen(previous_source),)
            except Exception as exc:
                self._diagnostics.record_event(
                    request_id,
                    "previous_comparison_image_failed",
                    step_number=step_number,
                    exception_type=type(exc).__name__,
                )
        if require_previous and not previous:
            raise VisualTargetPlanningError("previous_comparison_image_unavailable")
        if previous and previous_pointer and not previous_pointer.intervening_actions:
            previous, pointer_context, status = prepare_pointer_context(
                previous,
                previous_pointer,
                target_bounds,
                pointer_context_mode,
            )
            if pointer_context_mode != "off":
                self._diagnostics.record_event(
                    request_id,
                    "previous_pointer_context_prepared",
                    step_number=step_number,
                    requested_mode=pointer_context_mode,
                    status=status,
                    context=pointer_context,
                )
        if previous:
            evidence = tuple(
                replace(screen, file_name=f"previous-{i}-{screen.file_name}")
                for i, screen in enumerate(previous, 1)
            )
            self._save_diagnostic_images(request_id, evidence, **save_options)
        planner_screens = screens
        if grid_enabled:
            planner_screens, grid_indices = add_coordinate_grid(screens)
            if grid_indices:
                pointer_context += (
                    " A faint yellow coordinate grid overlays current image(s) "
                    f"{list(grid_indices)}. "
                    "Grid lines are 25 image pixels apart; labels every 100 image pixels show "
                    "normalized 0..1000 coordinates. The grid is not application UI."
                )
                marked = tuple(
                    s
                    for s, original in zip(planner_screens, screens, strict=True)
                    if s is not original
                )
                self._save_diagnostic_images(request_id, marked, **save_options)
            self._diagnostics.record_event(
                request_id,
                "coordinate_grid_prepared",
                step_number=step_number,
                image_indices=grid_indices,
                image_count=len(planner_screens),
            )
        self._save_diagnostic_images(request_id, screens, **save_options)
        return VisualImageContext(planner_screens, previous, pointer_context.strip())

    def _translate_window_proposal(
        self,
        *,
        screens: tuple[CapturedScreen, ...],
        proposal: VisualTargetProposal,
        app_screen: CapturedScreen | None,
        target_identity: tuple[int, int],
        original_bounds: tuple[int, int, int, int],
        request_id: str,
        step_number: int,
    ) -> tuple[tuple[CapturedScreen, ...], tuple[int, int, int, int]] | None:
        """Reuse a window-relative proposal only after checking its new pixels."""
        if (
            app_screen is None
            or app_screen.label != "Visible target app window region"
            or app_screen.screen_bounds != original_bounds
            or screens != (app_screen,)
            or proposal.screen_index != 0
            or proposal.box_1000 is None
            or proposal.message
            or proposal.complete
            or proposal.text_to_type is not None
            or proposal.search_query_to_submit is not None
            or proposal.action_kind
            not in {
                "click",
                "double_click",
                "right_click",
                "middle_click",
                "scroll_up",
                "scroll_down",
                "drag",
                "hover",
            }
        ):
            return None
        try:
            if self._observer.foreground_identity() != target_identity:
                return None
            bounds = self._observer.window_bounds_for_identity(target_identity)
            old_width = original_bounds[2] - original_bounds[0]
            old_height = original_bounds[3] - original_bounds[1]
            if bounds == original_bounds or (bounds[2] - bounds[0], bounds[3] - bounds[1]) != (
                old_width,
                old_height,
            ):
                return None
            if not any(
                left <= bounds[0] < bounds[2] <= right and top <= bounds[1] < bounds[3] <= bottom
                for left, top, right, bottom in self._screen_capture.display_bounds()
            ):
                return None
            fresh = self._screen_capture.capture_window_region(bounds)
            if (
                fresh.screen_bounds != bounds
                or self._observer.foreground_identity() != target_identity
                or self._observer.window_bounds_for_identity(target_identity) != bounds
                or not self._target_pixels_match(
                    self._render_navigation_screen(app_screen), fresh, proposal.box_1000
                )
            ):
                return None
            self._diagnostics.record_event(
                request_id,
                "screenshot_window_translation_accepted",
                step_number=step_number,
                old_bounds=original_bounds,
                new_bounds=bounds,
                delta_x=bounds[0] - original_bounds[0],
                delta_y=bounds[1] - original_bounds[1],
            )
            self._save_diagnostic_images(
                request_id, (fresh,), step_number=step_number, planning_attempt=0, geometry_replan=0
            )
            return (fresh,), bounds
        except Exception as exc:
            self._diagnostics.record_event(
                request_id,
                "screenshot_window_translation_failed",
                step_number=step_number,
                exception_type=type(exc).__name__,
            )
            return None

    @staticmethod
    def _target_pixels_match(
        before: CapturedScreen, after: CapturedScreen, box: tuple[int, int, int, int]
    ) -> bool:
        """Conservatively compare the proposed control and a small surrounding area."""
        with (
            ScreenshotActionGrounder._copy_navigation_pixels(before) as first,
            ScreenshotActionGrounder._copy_navigation_pixels(after) as second,
        ):
            return ScreenshotActionGrounder._target_image_region_matches(first, second, box)

    @staticmethod
    def _target_image_region_matches(first, second, box: tuple[int, int, int, int]) -> bool:
        from PIL import ImageChops, ImageStat

        if first.size != second.size:
            return False
        width, height = first.size
        x1, y1, x2, y2 = box
        margin_x = max(4, round((x2 - x1) * width / 5000))
        margin_y = max(4, round((y2 - y1) * height / 5000))
        rect = (
            max(0, round(x1 * width / 1000) - margin_x),
            max(0, round(y1 * height / 1000) - margin_y),
            min(width, round(x2 * width / 1000) + margin_x),
            min(height, round(y2 * height / 1000) + margin_y),
        )
        with first.crop(rect) as a, second.crop(rect) as b:
            with a.convert("RGB") as rgb_a, b.convert("RGB") as rgb_b:
                with ImageChops.difference(rgb_a, rgb_b) as difference:
                    mean_difference = sum(ImageStat.Stat(difference).mean) / 3
                    with difference.convert("L") as luminance:
                        histogram = luminance.histogram()
                        changed_fraction = sum(histogram[36:]) / max(
                            1, luminance.width * luminance.height
                        )
        return mean_difference <= 8 and changed_fraction <= 0.15

    def _recover_target_window(
        self,
        *,
        plan: RequestPlan,
        previous_identity: tuple[int, int],
        request_id: str,
        step_number: int,
        planning_attempt: int,
        allow_relaunch: bool,
    ) -> tuple[tuple[int, int], str] | None:
        """Reacquire the app window, then reopen it through the catalog if needed."""
        application = plan.application_reference
        get_status = getattr(self._window_manager, "process_status", None)
        try:
            process_state = get_status(previous_identity[1]) if callable(get_status) else "unknown"
        except Exception:
            process_state = "unknown"

        candidate = None
        if application:
            try:
                candidate = self._window_manager.find_referenced_window(application)
                if candidate is not None:
                    found_identity = getattr(candidate, "identity", None)
                    if (
                        not isinstance(found_identity, tuple)
                        or len(found_identity) != 2
                        or any(type(value) is not int or value <= 0 for value in found_identity)
                    ):
                        candidate = None
            except UserInterruptedPointerMove:
                raise
            except Exception as exc:
                self._diagnostics.record_event(
                    request_id,
                    "target_window_reacquisition_failed",
                    step_number=step_number,
                    planning_attempt=planning_attempt,
                    exception_type=type(exc).__name__,
                    process_id=previous_identity[1],
                )

        identity = candidate.identity if candidate is not None else previous_identity
        if candidate is not None or process_state != "exited":
            try:
                fallback = self._foreground_activator
                if callable(fallback):
                    animate, use_native_cursor = self._activation_pointer_settings.get()
                    activated = fallback(
                        identity,
                        request_id,
                        retry_count=self._foreground_retry_count.get(),
                        animate=animate,
                        use_native_cursor=use_native_cursor,
                    )
                else:
                    activated = self._window_manager.activate_window(identity)
                bounds = self._observer.window_bounds_for_identity(identity)
                lifecycle_state = self._target_window_lifecycle_state(
                    identity,
                    request_id=request_id,
                    step_number=step_number,
                    phase="after_reactivation",
                )
                if lifecycle_state in {"hidden", "cloaked"}:
                    raise RuntimeError(f"target_window_still_{lifecycle_state}")
                current_identity = self._observer.foreground_identity()
                self._diagnostics.record_event(
                    request_id,
                    "target_window_reacquired",
                    step_number=step_number,
                    planning_attempt=planning_attempt,
                    process_id=identity[1],
                    previous_process_id=previous_identity[1],
                    process_status=process_state,
                    activated=bool(activated),
                    foreground=(current_identity == identity),
                    bounds=bounds,
                )
                self._reset_window_observations(identity)
                return identity, "reactivated the existing window for"
            except UserInterruptedPointerMove:
                raise
            except Exception as exc:
                self._diagnostics.record_event(
                    request_id,
                    "target_window_reacquisition_failed",
                    step_number=step_number,
                    planning_attempt=planning_attempt,
                    exception_type=type(exc).__name__,
                    exception_message=str(exc)[:300],
                    process_id=identity[1],
                    process_status=process_state,
                )

        if not application or not plan.launch_app_if_missing or not allow_relaunch:
            return None

        try:
            activation = self._window_manager.launch_application(application)
            if activation is None:
                raise RuntimeError("trusted_app_launch_unavailable")
            identity = activation.identity
            from desktop_agent.application.snapshot_tools import observe_application_launch

            self._diagnostics.record_event(
                request_id,
                "target_application_reopen_started",
                step_number=step_number,
                planning_attempt=planning_attempt,
                application_reference=application,
                previous_process_id=previous_identity[1],
                new_process_id=identity[1],
                previous_process_status=process_state,
            )
            observation = observe_application_launch(
                self._tool_registry,
                self._screen_capture,
                identity,
                plan.readiness_question,
                application_name=application,
                check_interruption=getattr(self._pointer, "check_interruption", None),
                diagnostics=self._diagnostics,
                request_id=request_id,
                limits=self._automation_limits_provider()
                if self._automation_limits_provider
                else None,
            )
            if observation is not None:
                self._diagnostics.record_event(
                    request_id, "application_launch_ui_probe", **observation
                )
            else:
                time.sleep(DEFAULT_SETTLE_WAIT_SECONDS)
            bounds = self._observer.window_bounds_for_identity(identity)
            self._reset_window_observations(identity)
            self._diagnostics.record_event(
                request_id,
                "target_application_reopened",
                step_number=step_number,
                planning_attempt=planning_attempt,
                application_reference=application,
                previous_process_id=previous_identity[1],
                process_id=identity[1],
                previous_process_status=process_state,
                bounds=bounds,
            )
            return identity, "reopened"
        except UserInterruptedPointerMove:
            raise
        except Exception as exc:
            self._diagnostics.record_event(
                request_id,
                "target_application_reopen_failed",
                step_number=step_number,
                planning_attempt=planning_attempt,
                application_reference=application,
                previous_process_id=previous_identity[1],
                exception_type=type(exc).__name__,
                failure_code=getattr(exc, "failure_code", "unexpected_error"),
            )
            return None

    @staticmethod
    def _reset_window_observations(identity: tuple[int, int]) -> None:
        """Discard stale images when an app window is reacquired or recreated."""
        try:
            from desktop_agent.application.window_tool_session import window_tool_session

            session = window_tool_session.get()
            if session is not None:
                session.snapshots.clear()
                session.register(identity)
        except Exception:
            return

    def _target_window_lifecycle_state(
        self,
        identity: tuple[int, int],
        *,
        request_id: str,
        step_number: int,
        phase: str,
    ) -> str:
        """Read a target's OS visibility state without traversing its UI tree."""
        read_info = getattr(self._window_manager, "agent_window_info", None)
        if not callable(read_info):
            return "unknown"
        started = time.perf_counter()
        try:
            info = read_info(identity)
            state = str(info.get("state", "unknown"))
        except Exception as exc:
            self._diagnostics.record_event(
                request_id,
                "target_window_lifecycle_check_failed",
                step_number=step_number,
                phase=phase,
                process_id=identity[1],
                window_handle=identity[0],
                exception_type=type(exc).__name__,
                exception_message=str(exc)[:240],
            )
            return "unknown"
        self._diagnostics.record_event(
            request_id,
            "target_window_lifecycle_checked",
            step_number=step_number,
            phase=phase,
            process_id=identity[1],
            window_handle=identity[0],
            state=state,
            duration_ms=round((time.perf_counter() - started) * 1000, 2),
        )
        return state

    def _capture_and_plan_with_retries(
        self,
        *,
        transcript: str,
        plan: RequestPlan,
        completed_steps: tuple[str, ...],
        api_key: str,
        model_id: str,
        request_id: str,
        step_number: int,
        expected_foreground_identity: tuple[int, int],
        allow_completion: bool,
        allow_text_input: bool = False,
        require_text_entry: bool = False,
        geometry_replan: int = 0,
        previous_action_screens: tuple[CapturedScreen, ...] = (),
        previous_action_point: tuple[int, int] | None = None,
        force_previous_comparison: bool = False,
        previous_pointer: PreviousPointerAction | None = None,
        pointer_context_mode: str = "off",
        grid_enabled: bool = False,
        hovered_target: bool = False,
        allow_local_sequences: bool = True,
        ocr_ambiguity: OcrTargetAmbiguity | None = None,
        rejected_text_targets: list[_RejectedTextTarget] | None = None,
    ) -> _VisualDecision | None:
        """Retry fresh capture and planning after a failed visual proposal."""
        max_attempts = self._automation_limit("visual_planning_retries") + 1
        last_failure_code = "unknown_planning_failure"
        retry_feedback: list[str] = []
        recovery_attempted: dict[tuple[int, int], int] = {}
        relaunched_applications: set[str] = set()
        desktop_context = False
        interface_wait_started = None
        planning_attempt = 0
        while planning_attempt < max_attempts:
            planning_attempt += 1
            self._diagnostics.record_event(
                request_id,
                "screenshot_planning_attempt_started",
                step_number=step_number,
                planning_attempt=planning_attempt,
                max_attempts=max_attempts,
                max_retries=self._automation_limit("visual_planning_retries"),
                geometry_replan=geometry_replan,
                local_sequences_available=allow_local_sequences,
            )
            try:
                decision = self._capture_and_plan(
                    transcript=transcript,
                    plan=plan,
                    completed_steps=completed_steps + tuple(retry_feedback[-4:]),
                    api_key=api_key,
                    model_id=model_id,
                    request_id=request_id,
                    step_number=step_number,
                    expected_foreground_identity=expected_foreground_identity,
                    allow_completion=allow_completion,
                    allow_text_input=allow_text_input,
                    require_text_entry=require_text_entry,
                    planning_attempt=planning_attempt,
                    geometry_replan=geometry_replan,
                    previous_action_screens=previous_action_screens,
                    previous_action_point=previous_action_point,
                    force_previous_comparison=force_previous_comparison,
                    previous_pointer=previous_pointer,
                    pointer_context_mode=pointer_context_mode,
                    grid_enabled=grid_enabled,
                    hovered_target=hovered_target,
                    desktop_context=desktop_context,
                    allow_local_sequences=allow_local_sequences,
                    ocr_ambiguity=ocr_ambiguity,
                    rejected_text_targets=rejected_text_targets,
                )
            except (VisualTargetPlanningError, _ScreenshotGeometryChanged) as exc:
                last_failure_code = getattr(exc, "failure_code", str(exc))
                if last_failure_code == "screen_text_rejected_target_reselected":
                    return None
                tracker = self._surface_tracker.get()
                if (
                    tracker is not None
                    and tracker.identity == expected_foreground_identity
                    and last_failure_code
                    in {
                        "interaction_surface_no_longer_exposed",
                        "target_window_unavailable_for_capture",
                    }
                ):
                    restored = tracker.resolve()
                    if (
                        restored is not None
                        and restored != expected_foreground_identity
                        and tracker.is_exposed(restored)
                    ):
                        self._diagnostics.record_event(
                            request_id,
                            "interaction_surface_parent_restored",
                            step_number=step_number,
                            previous_identity=expected_foreground_identity,
                            restored_identity=restored,
                        )
                        expected_foreground_identity = restored
                        retry_feedback.append(
                            "The temporary surface disappeared. Reassess the visible parent window; "
                            "the previous action outcome is unconfirmed."
                        )
                        continue
                if not self._tracks_surface(expected_foreground_identity) and (
                    last_failure_code.startswith("target_process_exited")
                    or last_failure_code.startswith("target_window_hidden")
                    or last_failure_code.startswith("target_window_cloaked")
                    or last_failure_code == "target_window_unavailable_for_capture"
                    or last_failure_code.startswith("target_window_revalidation_failed_")
                ):
                    recovery_limit = self._automation_limit("window_recovery_attempts")
                    recovery_count = recovery_attempted.get(expected_foreground_identity, 0)
                    if recovery_count < recovery_limit:
                        recovery_attempted[expected_foreground_identity] = recovery_count + 1
                        self._diagnostics.record_event(
                            request_id,
                            "target_window_recovery_attempt",
                            step_number=step_number,
                            attempt=recovery_count + 1,
                            max_attempts=recovery_limit,
                        )
                        recovered = self._recover_target_window(
                            plan=plan,
                            previous_identity=expected_foreground_identity,
                            request_id=request_id,
                            step_number=step_number,
                            planning_attempt=planning_attempt,
                            allow_relaunch=(
                                bool(plan.application_reference)
                                and plan.application_reference.casefold()
                                not in relaunched_applications
                            ),
                        )
                        if recovered is not None:
                            expected_foreground_identity, recovery_kind = recovered
                            if recovery_kind == "reopened" and plan.application_reference:
                                relaunched_applications.add(plan.application_reference.casefold())
                            retry_feedback.append(
                                f"The target app window became unavailable. {PRODUCT_NAME} {recovery_kind} "
                                "the requested app. The previous action outcome is unconfirmed; "
                                "inspect the fresh interface before choosing the next action."
                            )
                            continue
                        get_status = getattr(self._window_manager, "process_status", None)
                        try:
                            process_state = (
                                get_status(expected_foreground_identity[1])
                                if callable(get_status)
                                else "unknown"
                            )
                        except Exception:
                            process_state = "unknown"
                        if process_state == "exited":
                            self._diagnostics.record_event(
                                request_id,
                                "target_application_recovery_unavailable",
                                step_number=step_number,
                                planning_attempt=planning_attempt,
                                process_id=expected_foreground_identity[1],
                                application_reference=plan.application_reference,
                            )
                            return None
                retry_feedback.append(
                    f"Previous planning attempt failed: {last_failure_code[:120]}. "
                    "Use the fresh capture and return a valid safe proposal."
                )
                if last_failure_code in {
                    "strict_schema_endpoint_unavailable",
                    "strict_tool_schema_invalid",
                }:
                    self._record_retries_exhausted(
                        request_id,
                        step_number,
                        planning_attempt,
                        last_failure_code,
                    )
                    raise VisualTargetPlanningError(
                        last_failure_code,
                        details={"model_id": model_id},
                    ) from exc
                if planning_attempt == max_attempts:
                    self._record_retries_exhausted(
                        request_id,
                        step_number,
                        planning_attempt,
                        last_failure_code,
                    )
                    return None
                self._schedule_planning_retry(
                    request_id,
                    step_number,
                    planning_attempt,
                    max_attempts,
                    last_failure_code,
                )
                time.sleep(self._automation_limit("visual_planning_retry_delay_seconds"))
                continue

            if decision is None:
                return None
            screens = decision.screens
            proposal = decision.proposal
            if proposal.window_action:
                return decision
            if proposal.needs_desktop_context:
                session = window_tool_session.get()
                if (
                    desktop_context
                    or planning_attempt == max_attempts
                    or (session is not None and session.selected_capture_window is not None)
                ):
                    self._diagnostics.record_event(
                        request_id,
                        "screenshot_desktop_context_unavailable",
                        step_number=step_number,
                        planning_attempt=planning_attempt,
                    )
                    return None
                desktop_context = True
                retry_feedback.append(
                    "The previous app-window view lacked context. Use the fresh desktop observation."
                )
                self._diagnostics.record_event(
                    request_id,
                    "screenshot_desktop_context_requested",
                    step_number=step_number,
                    planning_attempt=planning_attempt,
                )
                continue
            if proposal.wait_for_interface:
                if interface_wait_started is None:
                    interface_wait_started = time.monotonic()
                elapsed = time.monotonic() - interface_wait_started
                self._diagnostics.record_event(
                    request_id,
                    "screenshot_interface_not_ready",
                    step_number=step_number,
                    planning_attempt=planning_attempt,
                    elapsed_ms=round(elapsed * 1000),
                    suggested_wait_seconds=proposal.post_action_wait_seconds,
                )
                if elapsed >= self._automation_limit("interface_loading_timeout_seconds"):
                    self._diagnostics.record_event(
                        request_id,
                        "screenshot_interface_wait_exhausted",
                        step_number=step_number,
                        elapsed_ms=round(elapsed * 1000),
                    )
                    return decision._replace(
                        proposal=replace(
                            proposal,
                            wait_for_interface=False,
                            message="The app still appears to be loading. The task stopped without another action.",
                        )
                    )
                wait_seconds = min(
                    proposal.post_action_wait_seconds or DEFAULT_SETTLE_WAIT_SECONDS,
                    self._automation_limit("interface_loading_timeout_seconds") - elapsed,
                )
                from desktop_agent.application.window_tool_session import window_tool_session

                session = window_tool_session.get()
                window_id = (
                    session.id_for_identity(expected_foreground_identity)
                    if session is not None
                    else None
                )
                changed = False
                if window_id and self._tool_registry.is_available("wait_for_change"):
                    try:
                        remaining = (
                            self._automation_limit("interface_loading_timeout_seconds") - elapsed
                        )
                        observed = self._tool_registry.call(
                            "wait_for_change",
                            {
                                "scope": "window",
                                "window_id": window_id,
                                "timeout_seconds": min(60.0, remaining, max(1.0, wait_seconds)),
                            },
                            execution_context=self._pointer,
                        )
                        changed = observed.changed
                        self._diagnostics.record_event(
                            request_id,
                            "interface_local_change_checked",
                            step_number=step_number,
                            changed=observed.changed,
                            duration_seconds=observed.elapsed_seconds,
                        )
                    except UserInterruptedPointerMove:
                        raise
                    except Exception as exc:
                        self._diagnostics.record_event(
                            request_id,
                            "interface_local_change_unavailable",
                            step_number=step_number,
                            exception_type=type(exc).__name__,
                        )
                        time.sleep(wait_seconds)
                else:
                    time.sleep(wait_seconds)
                retry_feedback.append(
                    "The interface appeared to be loading. "
                    + ("A local pixel change was observed; " if changed else "")
                    + "assess the fresh screenshot; a pixel change does not prove readiness."
                )
                planning_attempt -= 1
                continue
            if (
                proposal.message
                or proposal.search_query_to_submit is not None
                or proposal.complete
                or proposal.risk is not ActionRisk.NAVIGATION
            ):
                return decision

            screen = self._selected_screen(screens, proposal)
            point = self._target_point(screen, proposal) if screen is not None else None
            if point is not None:
                return decision

            last_failure_code = "target_validation_failed"
            retry_feedback.append(
                f"Previous visual target {proposal.description!r} was rejected locally "
                f"(confidence {proposal.confidence:.2f}, image {proposal.screen_index}, "
                f"box {proposal.box_1000}); choose a valid visible target."
            )
            self._diagnostics.record_event(
                request_id,
                "screenshot_target_validation_failed",
                step_number=step_number,
                planning_attempt=planning_attempt,
                confidence=proposal.confidence,
                geometry_replan=geometry_replan,
                display_index=(
                    proposal.screen_index + 1 if type(proposal.screen_index) is int else None
                ),
            )
            if planning_attempt == max_attempts:
                self._record_retries_exhausted(
                    request_id,
                    step_number,
                    planning_attempt,
                    last_failure_code,
                )
                return None
            self._schedule_planning_retry(
                request_id,
                step_number,
                planning_attempt,
                max_attempts,
                last_failure_code,
            )
            time.sleep(self._automation_limit("visual_planning_retry_delay_seconds"))
        return None

    def _schedule_planning_retry(
        self,
        request_id: str,
        step_number: int,
        planning_attempt: int,
        max_attempts: int,
        failure_code: str,
    ) -> None:
        self._diagnostics.record_event(
            request_id,
            "screenshot_planning_retry_scheduled",
            step_number=step_number,
            failed_attempt=planning_attempt,
            next_attempt=planning_attempt + 1,
            max_attempts=max_attempts,
            failure_code=failure_code,
            retry_delay_ms=round(
                self._automation_limit("visual_planning_retry_delay_seconds") * 1_000
            ),
        )

    def _record_retries_exhausted(
        self,
        request_id: str,
        step_number: int,
        planning_attempt: int,
        failure_code: str,
    ) -> None:
        self._diagnostics.record_event(
            request_id,
            "screenshot_planning_retries_exhausted",
            step_number=step_number,
            attempt_count=planning_attempt,
            max_retries=self._automation_limit("visual_planning_retries"),
            failure_code=failure_code,
        )

    @staticmethod
    def _selected_screen(
        screens: tuple[CapturedScreen, ...],
        proposal: VisualTargetProposal,
    ) -> CapturedScreen | None:
        """Resolve the model's validated zero-based display selection locally."""
        if type(proposal.screen_index) is not int:
            return None
        if not 0 <= proposal.screen_index < len(screens):
            return None
        return screens[proposal.screen_index]

    def _refine_click_target(
        self,
        *,
        screen: CapturedScreen,
        proposal: VisualTargetProposal,
        transcript: str,
        plan: RequestPlan,
        completed_steps: tuple[str, ...],
        api_key: str,
        model_id: str,
        request_id: str,
        step_number: int,
        target_identity: tuple[int, int],
        window_bounds: tuple[int, int, int, int],
        grid_enabled: bool = False,
        previous_pointer: PreviousPointerAction | None = None,
        pointer_context_mode: str = "off",
    ) -> tuple[CapturedScreen, VisualTargetProposal]:
        """Ground the chosen control again on a freshly captured, contextual crop."""
        from desktop_agent.application.window_tool_session import window_tool_session

        try:
            if self._observer.foreground_identity() != target_identity:
                recovered = self._retry_target_foreground(
                    target_identity,
                    self._observer.foreground_identity(),
                    request_id=request_id,
                    step_number=step_number,
                    planning_attempt=1,
                )
                if recovered is None or recovered[1] != window_bounds:
                    raise _ScreenshotGeometryChanged("focused_window_activation_failed")
            if self._observer.window_bounds_for_identity(target_identity) != window_bounds:
                raise _ScreenshotGeometryChanged("focused_window_geometry_changed")
            left, top, right, bottom = screen.map_normalized_rectangle(proposal.box_1000)
            wl, wt, wr, wb = window_bounds
            sl, st, sr, sb = screen.screen_bounds
            padding_x = max(240, (right - left) // 2)
            padding_y = max(240, (bottom - top) // 2)
            bounds = (
                max(wl, sl, left - padding_x),
                max(wt, st, top - padding_y),
                min(wr, sr, right + padding_x),
                min(wb, sb, bottom + padding_y),
            )
            if bounds[0] >= bounds[2] or bounds[1] >= bounds[3]:
                raise _ScreenshotGeometryChanged("focused_crop_outside_target")
            crop = self._screen_capture.capture_window_region(bounds)
            if (
                crop.screen_bounds != bounds
                or self._observer.foreground_identity() != target_identity
                or self._observer.window_bounds_for_identity(target_identity) != window_bounds
            ):
                raise _ScreenshotGeometryChanged("focused_capture_context_changed")
            crop = replace(
                crop,
                label="Focused current target region",
                file_name=f"focused-step-{step_number:02d}.webp",
            )
            self._save_diagnostic_images(
                request_id, (crop,), step_number=step_number, planning_attempt=0, geometry_replan=0
            )
            self._diagnostics.record_event(
                request_id,
                "focused_grounding_started",
                step_number=step_number,
                crop_bounds=bounds,
                image_size=[crop.width, crop.height],
                approximate_target=proposal.description,
            )
            model_crop = crop
            previous_note = ""
            pointer_status = "text_only"
            if previous_pointer and pointer_context_mode != "off":
                previous_note = (
                    f"Previous pointer action: {previous_pointer.kind} on "
                    f"{previous_pointer.description!r}. UI content can change; reassess the current target."
                )
                self._diagnostics.record_event(
                    request_id,
                    "focused_previous_pointer_context_prepared",
                    step_number=step_number,
                    status=pointer_status,
                    context=previous_note,
                )
            grid_note = ""
            if grid_enabled:
                marked_crops, grid_indices = add_coordinate_grid((model_crop,))
                if grid_indices:
                    model_crop = marked_crops[0]
                    grid_note = (
                        " A faint yellow coordinate grid overlays the image at 25-pixel spacing; "
                        "labels every 100 image pixels show normalized 0..1000 coordinates. "
                        "The grid is not application UI."
                    )
                self._diagnostics.record_event(
                    request_id,
                    "focused_coordinate_grid_prepared",
                    step_number=step_number,
                    applied=bool(grid_indices),
                )
            if model_crop is not crop:
                self._save_diagnostic_images(
                    request_id,
                    (model_crop,),
                    step_number=step_number,
                    planning_attempt=0,
                    geometry_replan=0,
                )
            refined = self._planner.propose_visual_target(
                plan.original_request or transcript,
                plan.target_description or transcript,
                completed_steps
                + (
                    f"The next intended control is {proposal.description!r}; the previous location "
                    "was approximate. Use the fresh focused image to locate that exact control. "
                    "Return its own tight bounds, with the click center on the intended control. "
                    "If it is not visible or is ambiguous, ask for clarification. "
                    + previous_note
                    + grid_note,
                ),
                (model_crop,),
                api_key,
                model_id,
                plan.environment_context,
                allow_completion=False,
                allow_text_input=False,
                teaching_mode=plan.teaching_mode,
                ocr_window_id=(
                    window_tool_session.get().register(target_identity)
                    if window_tool_session.get() is not None
                    else None
                ),
            )
            if (
                refined is None
                or refined.message
                or refined.box_1000 is None
                or refined.screen_index != 0
                or refined.action_kind != proposal.action_kind
                or refined.risk is not proposal.risk
            ):
                raise _ScreenshotGeometryChanged("focused_proposal_unusable")
            if (
                self._observer.foreground_identity() != target_identity
                or self._observer.window_bounds_for_identity(target_identity) != window_bounds
            ):
                raise _ScreenshotGeometryChanged("focused_context_changed_after_planning")
            fresh = self._screen_capture.capture_window_region(bounds)
            if (
                fresh.screen_bounds != bounds
                or self._observer.foreground_identity() != target_identity
                or self._observer.window_bounds_for_identity(target_identity) != window_bounds
                or not self._target_pixels_match(crop, fresh, refined.box_1000)
            ):
                raise _ScreenshotGeometryChanged("focused_target_changed_after_planning")
            self._diagnostics.record_event(
                request_id,
                "focused_grounding_completed",
                step_number=step_number,
                crop_bounds=bounds,
                box_1000=refined.box_1000,
                confidence=refined.confidence,
                target=refined.description,
            )
            return crop, replace(
                refined,
                hover_before_action_seconds=proposal.hover_before_action_seconds,
                hover_then_keys=proposal.hover_then_keys,
                hover_then_text=proposal.hover_then_text,
                click_then_type=proposal.click_then_type,
                submit_after_typing=proposal.submit_after_typing,
            )
        except _ScreenshotGeometryChanged:
            raise
        except Exception as exc:
            self._diagnostics.record_event(
                request_id,
                "focused_grounding_failed",
                step_number=step_number,
                exception_type=type(exc).__name__,
            )
            raise _ScreenshotGeometryChanged("focused_grounding_unavailable") from exc

    def _dispatch_click(
        self,
        *,
        request_id: str,
        step_number: int,
        point: tuple[int, int],
        description: str,
        proposal: VisualTargetProposal,
        transcript: str,
        plan: RequestPlan,
        api_key: str,
        screen: CapturedScreen,
        expected_foreground_identity: tuple[int, int],
        expected_window_bounds: tuple[int, int, int, int],
        capture_foreground_identity: tuple[int, int],
        pointer_animation_enabled: bool,
        use_native_cursor: bool,
        cursor_origin: tuple[int, int] | None,
        validation_screen_bounds: tuple[int, int, int, int] | None = None,
        expected_uia_element: dict[str, object] | None = None,
    ) -> _PointerDispatchResult:
        """Animate to a validated target and dispatch one safe pointer action."""
        from desktop_agent.application.window_tool_session import window_tool_session

        original_icon = None
        if proposal.screen_icon_label and proposal.box_1000 and screen.screen_bounds:
            try:
                left, top, right, bottom = screen.map_normalized_rectangle(proposal.box_1000)
                x1, y1, x2, y2 = screen.screen_bounds
                padding = (
                    0
                    if (
                        proposal.screen_icon_label_source
                        and proposal.screen_icon_label_source != "glyph_templates"
                    )
                    else 8
                )
                region = (
                    max(x1, left - padding),
                    max(y1, top - padding),
                    min(x2, right + padding),
                    min(y2, bottom + padding),
                )
                with self._copy_navigation_pixels(screen) as original:
                    with original.crop(
                        (region[0] - x1, region[1] - y1, region[2] - x1, region[3] - y1)
                    ) as crop:
                        encoded = BytesIO()
                        crop.save(encoded, format="PNG")
                        original_icon = encoded.getvalue()
            except (OSError, RuntimeError, ValueError, AttributeError):
                pass
        snapshot_session = window_tool_session.get()
        if snapshot_session is not None:
            snapshot_session.snapshots.clear()
        if proposal.hover_before_action_seconds is not None and proposal.action_kind != "hover":
            hover_proposal = replace(
                proposal,
                action_kind="hover",
                risk=ActionRisk.NAVIGATION,
                hover_before_action_seconds=None,
                click_then_type=None,
                submit_after_typing=False,
            )
            hover = self._dispatch_click(
                request_id=request_id,
                step_number=step_number,
                point=point,
                description=description,
                proposal=hover_proposal,
                transcript=transcript,
                plan=plan,
                api_key=api_key,
                screen=screen,
                expected_foreground_identity=expected_foreground_identity,
                expected_window_bounds=expected_window_bounds,
                capture_foreground_identity=capture_foreground_identity,
                pointer_animation_enabled=pointer_animation_enabled,
                use_native_cursor=use_native_cursor,
                cursor_origin=cursor_origin,
                validation_screen_bounds=validation_screen_bounds,
            )
            self._diagnostics.record_event(
                request_id,
                "hover_chain_hover_completed",
                step_number=step_number,
                point=hover.target,
                delay_seconds=proposal.hover_before_action_seconds,
            )
            time.sleep(proposal.hover_before_action_seconds)
            try:
                self._validate_hover_chain_context(
                    request_id,
                    step_number,
                    expected_foreground_identity,
                    expected_window_bounds,
                    validation_screen_bounds or screen.screen_bounds,
                    hover.target,
                    capture_foreground_identity,
                )
                action = self._dispatch_click(
                    request_id=request_id,
                    step_number=step_number,
                    point=hover.target,
                    description=description,
                    proposal=replace(proposal, hover_before_action_seconds=None),
                    transcript=transcript,
                    plan=plan,
                    api_key=api_key,
                    screen=screen,
                    expected_foreground_identity=expected_foreground_identity,
                    expected_window_bounds=expected_window_bounds,
                    capture_foreground_identity=capture_foreground_identity,
                    pointer_animation_enabled=pointer_animation_enabled,
                    use_native_cursor=use_native_cursor,
                    cursor_origin=hover.target,
                    validation_screen_bounds=validation_screen_bounds,
                    expected_uia_element=expected_uia_element,
                )
            except _ScreenshotGeometryChanged as exc:
                exc.details["hover_completed"] = True
                raise
            self._diagnostics.record_event(
                request_id,
                "hover_chain_pointer_completed",
                step_number=step_number,
                action=proposal.action_kind,
                point=action.target,
            )
            return _PointerDispatchResult(hover.origin, action.target)
        if screen.screen_bounds is None:
            raise ActionTargetChanged("screenshot_bounds_missing")
        if proposal.box_1000 is None:
            raise ActionTargetChanged("screenshot_target_bounds_missing")
        observed_surface = self._tracks_surface(expected_foreground_identity)
        old_dpi = None
        if not target_is_on_display(point, self._screen_capture.display_bounds()):
            if observed_surface:
                raise _ScreenshotGeometryChanged("interaction_surface_point_offscreen")
            try:
                old_dpi = self._window_manager.window_dpi(expected_foreground_identity)
            except Exception:
                pass
        moved_bounds = self._expose_offscreen_target(
            expected_foreground_identity,
            expected_window_bounds,
            point,
            request_id,
            step_number,
        )
        translated_after_move = moved_bounds is not None
        if moved_bounds is not None:
            old_bounds = expected_window_bounds
            dx, dy = moved_bounds[0] - old_bounds[0], moved_bounds[1] - old_bounds[1]
            translated_point = (point[0] + dx, point[1] + dy)
            try:
                same_size = (old_bounds[2] - old_bounds[0], old_bounds[3] - old_bounds[1]) == (
                    moved_bounds[2] - moved_bounds[0],
                    moved_bounds[3] - moved_bounds[1],
                )
                new_dpi = self._window_manager.window_dpi(expected_foreground_identity)
                if (
                    not same_size
                    or old_dpi is None
                    or new_dpi != old_dpi
                    or not target_is_on_display(
                        translated_point, self._screen_capture.display_bounds()
                    )
                    or screen.capture_backend != "windows_graphics_capture"
                ):
                    raise ValueError("translation_geometry_or_dpi_unconfirmed")
                current = self._observer.foreground_identity()
                if current != expected_foreground_identity:
                    recovered = self._retry_target_foreground(
                        expected_foreground_identity,
                        current,
                        request_id=request_id,
                        step_number=step_number,
                        planning_attempt=1,
                    )
                    if recovered is None or recovered[1] != moved_bounds:
                        raise ValueError("translated_window_activation_failed")
                fresh = self._screen_capture.capture_window(expected_foreground_identity[0])
                expected_capture_bounds = tuple(
                    coordinate + (dx if index % 2 == 0 else dy)
                    for index, coordinate in enumerate(screen.screen_bounds)
                )
                if (
                    fresh.capture_backend != "windows_graphics_capture"
                    or fresh.screen_bounds != expected_capture_bounds
                    or not self._target_pixels_match(screen, fresh, proposal.box_1000)
                ):
                    raise ValueError("translated_target_visual_evidence_changed")
                screen = fresh
                point = translated_point
                expected_window_bounds = moved_bounds
                capture_foreground_identity = expected_foreground_identity
                validation_screen_bounds = fresh.screen_bounds
                self._diagnostics.record_event(
                    request_id,
                    "offscreen_target_translated",
                    step_number=step_number,
                    delta=(dx, dy),
                    point=point,
                    dpi=new_dpi,
                )
            except Exception as exc:
                self._diagnostics.record_event(
                    request_id,
                    "offscreen_target_translation_replan",
                    step_number=step_number,
                    exception_type=type(exc).__name__,
                    reason=str(exc)[:300],
                )
                raise _ScreenshotGeometryChanged("offscreen_window_adjusted_replan") from exc
        try:
            rectangle = screen.map_normalized_rectangle(proposal.box_1000)
            drag_destination_rectangle = (
                screen.map_normalized_rectangle(proposal.drag_destination_box_1000)
                if proposal.action_kind == "drag" and proposal.drag_destination_box_1000 is not None
                else None
            )
            if proposal.action_kind == "drag" and drag_destination_rectangle is None:
                raise ActionTargetChanged("drag_destination_missing")
            click_capture_identity = capture_foreground_identity
            current_identity = self._observer.foreground_identity()
            activated = not observed_surface and current_identity != expected_foreground_identity
            if activated:
                wait_for_idle = getattr(type(self._pointer), "wait_for_pointer_idle", None)
                if callable(wait_for_idle):
                    self._pointer.wait_for_pointer_idle()
                    current_identity = self._observer.foreground_identity()
                recovered = self._retry_target_foreground(
                    expected_foreground_identity,
                    current_identity,
                    request_id=request_id,
                    step_number=step_number,
                    planning_attempt=1,
                )
                if recovered is None:
                    raise ActionTargetChanged("target_foreground_activation_failed_before_click")
                _, activated_bounds = recovered
                if activated_bounds != expected_window_bounds:
                    raise _ScreenshotGeometryChanged(
                        "target_window_geometry_changed_after_activation",
                        details={
                            "captured_window_bounds": expected_window_bounds,
                            "current_window_bounds": activated_bounds,
                        },
                    )
                self._diagnostics.record_event(
                    request_id,
                    "screenshot_target_activated_before_click",
                    step_number=step_number,
                    target_process_id=expected_foreground_identity[1],
                )
            if not observed_surface and (
                activated or capture_foreground_identity != expected_foreground_identity
            ):
                click_capture_identity = expected_foreground_identity
                if screen.capture_backend != "windows_graphics_capture":
                    raise _ScreenshotGeometryChanged("target_activated_after_desktop_capture")
                try:
                    if screen.snapshot_id is not None and not screen.image_bytes:
                        image, bounds = self._screen_capture.capture_native_window(
                            expected_foreground_identity[0]
                        )
                        with closing(image), self._copy_navigation_pixels(screen) as before:
                            unchanged = (
                                bounds == screen.screen_bounds
                                and self._target_image_region_matches(before, image, proposal.box_1000)
                            )
                    else:
                        fresh = self._screen_capture.capture_window(expected_foreground_identity[0])
                        unchanged = (
                            fresh.capture_backend == "windows_graphics_capture"
                            and fresh.screen_bounds == screen.screen_bounds
                            and self._target_pixels_match(screen, fresh, proposal.box_1000)
                        )
                except Exception:
                    unchanged = False
                self._diagnostics.record_event(
                    request_id,
                    "wgc_target_checked_after_activation",
                    step_number=step_number,
                    unchanged=unchanged,
                )
                if not unchanged:
                    raise _ScreenshotGeometryChanged("wgc_target_changed_after_activation")
            uia_target: dict[str, object] | None = None
            hit_chain: tuple[dict[str, object], ...] = ()
            if proposal.action_kind in {
                "click",
                "double_click",
                "right_click",
                "middle_click",
                "drag",
            }:
                point, uia_target = self._ground_visual_click_point(
                    point=point,
                    proposal_rectangle=rectangle,
                    proposal=proposal,
                    expected_identity=expected_foreground_identity,
                    request_id=request_id,
                    step_number=step_number,
                    expected_uia_element=expected_uia_element,
                )
                if translated_after_move and uia_target is None:
                    raise _ScreenshotGeometryChanged("translated_target_uia_unconfirmed")
            elif translated_after_move:
                raise _ScreenshotGeometryChanged("translated_nonclick_requires_replan")
            if drag_destination_rectangle is not None and not target_is_on_display(
                (
                    (drag_destination_rectangle[0] + drag_destination_rectangle[2]) // 2,
                    (drag_destination_rectangle[1] + drag_destination_rectangle[3]) // 2,
                ),
                self._screen_capture.display_bounds(),
            ):
                raise _ScreenshotGeometryChanged("drag_destination_offscreen")
            confirmed = self._local_click_point_is_safe(
                point,
                rectangle,
                expected_foreground_identity,
                hit_chain,
                grounded_bounds=(
                    self._rect_tuple(uia_target.get("rectangle"))
                    if uia_target is not None
                    else None
                ),
            )
            verified_risk = proposal.risk if confirmed else ActionRisk.UNKNOWN
        except _ScreenshotGeometryChanged:
            raise
        except ActionTargetChanged:
            raise
        except Exception as exc:
            raise _ScreenshotGeometryChanged("visual_click_point_verification_failed") from exc
        self._diagnostics.record_event(
            request_id,
            "visual_click_point_checked",
            step_number=step_number,
            target_x=point[0],
            target_y=point[1],
            confirmed=confirmed,
            proposed_risk=proposal.risk.value,
            verified_risk="not_independently_verified",
            hit_chain=hit_chain[:5],
        )
        if not confirmed or verified_risk is not proposal.risk:
            raise _ScreenshotGeometryChanged("visual_click_point_unconfirmed")
        left, top, right, bottom = screen.screen_bounds
        target = ControlTarget(
            target_id="visual-target",
            name=description,
            companion_message=proposal.companion_message,
            control_type="Button",
            automation_id="",
            enabled=True,
            rectangle=(
                max(left, point[0] - 1),
                max(top, point[1] - 1),
                min(right, point[0] + 2),
                min(bottom, point[1] + 2),
            ),
        )
        drag_destination = (
            ControlTarget(
                target_id="visual-drag-destination",
                name=f"destination for {description}",
                control_type="Button",
                automation_id="",
                enabled=True,
                rectangle=drag_destination_rectangle,
            )
            if drag_destination_rectangle is not None
            else None
        )
        drag_destination_point = (
            (
                (drag_destination_rectangle[0] + drag_destination_rectangle[2]) // 2,
                (drag_destination_rectangle[1] + drag_destination_rectangle[3]) // 2,
            )
            if drag_destination_rectangle is not None
            else None
        )

        def validate_before_click() -> None:
            self._validate_click_context(
                request_id,
                step_number,
                expected_foreground_identity,
                expected_window_bounds,
                validation_screen_bounds or screen.screen_bounds,
                point,
                click_capture_identity,
            )
            if uia_target is not None:
                current_uia_target = self._query_uia_element_at_point(
                    point,
                    request_id=request_id,
                    step_number=step_number,
                    phase="before_click",
                )
                if proposal.screen_text_grounded:
                    current_uia_target = self._resolve_screen_text_control(
                        point,
                        proposal.description,
                        current_uia_target,
                    )
                if (
                    not self._same_uia_element(uia_target, current_uia_target)
                    or current_uia_target.get("enabled") is False
                ):
                    reason = (
                        "screen_text_target_not_verified"
                        if proposal.screen_text_grounded
                        else "uia_target_changed_before_click"
                    )
                    raise _ScreenshotGeometryChanged(reason, details={"point": point})
            elif hit_chain:
                current_chain = self._observer.hit_test_at_point(point)
                if not current_chain or any(
                    current_chain[0].get(key) != hit_chain[0].get(key)
                    for key in ("name", "role", "automation_id", "rectangle", "process_id")
                ):
                    raise _ScreenshotGeometryChanged("visual_click_point_hit_changed")
            if not self._local_click_point_is_safe(
                point,
                rectangle,
                expected_foreground_identity,
                (),
                grounded_bounds=(
                    self._rect_tuple(uia_target.get("rectangle"))
                    if uia_target is not None
                    else None
                ),
            ):
                raise _ScreenshotGeometryChanged("visual_click_point_hit_changed")

        def observe_hover():
            return self._capture_hover_diagnostics(
                request_id=request_id,
                step_number=step_number,
                point=point,
                target_identity=expected_foreground_identity,
            )
        validate_before_click()
        if cursor_origin is None:
            try:
                cursor_origin = self._pointer.position()
            except OSError:
                cursor_origin = point
        self._visual_cursor_presenter((cursor_origin, point), pointer_animation_enabled)
        pointer_started_at = time.perf_counter()
        tracker = self._surface_tracker.get()
        transition_recorded = False
        input_dispatched = False
        try:
            action = proposal.action_kind
            wheel_delta = 0
            if action == "hover":
                tool_name, wheel_delta = "move_pointer", 0
            elif action in {"scroll_up", "scroll_down"}:
                wheel_units = {"fine": 1, "medium": 3, "coarse": 6}.get(
                    proposal.scroll_amount or "", 0
                )
                if not wheel_units:
                    raise ActionTargetChanged("scroll_amount_missing")
                wheel_delta = wheel_units * 120
                if action == "scroll_down":
                    wheel_delta = -wheel_delta
                tool_name = "scroll"
            elif action == "drag":
                if drag_destination is None or drag_destination_point is None:
                    raise ActionTargetChanged("drag_destination_missing")
                tool_name = "drag"
            else:
                tool_name = action
            from desktop_agent.application.tool_registry import PointerExecutionContext

            def validate_dispatch() -> None:
                nonlocal transition_recorded
                validate_before_click()
                if tracker is not None and action != "hover" and not transition_recorded:
                    tracker.expect_transition(point, source=expected_foreground_identity)
                    transition_recorded = True
                    validate_before_click()

            def validate_drag_destination() -> None:
                if drag_destination_point is not None:
                    self._validate_click_context(
                        request_id,
                        step_number,
                        expected_foreground_identity,
                        expected_window_bounds,
                        validation_screen_bounds or screen.screen_bounds,
                        drag_destination_point,
                        click_capture_identity,
                    )

            def timing_callback(stage, duration_ms, succeeded):
                return self._diagnostics.record_event(
                            request_id,
                            "pointer_stage_timing",
                            step_number=step_number,
                            stage=stage,
                            duration_ms=duration_ms,
                            succeeded=succeeded,
                        )

            def dispatch_snapshot_callback(phase, cursor, inserted):
                nonlocal input_dispatched
                if phase == "after" and inserted:
                    input_dispatched = True
                self._record_dispatch_snapshot(
                    request_id=request_id,
                    step_number=step_number,
                    phase=phase,
                    cursor=cursor,
                    inserted_input_count=inserted,
                    requested_input_count=2 * (2 if proposal.action_kind == "double_click" else 1),
                    button={"right_click": "right", "middle_click": "middle"}.get(
                        proposal.action_kind, "left"
                    ),
                    expected_identity=expected_foreground_identity,
                    target=point,
                )

            highlight_bounds = (
                self._rect_tuple(uia_target.get("rectangle"))
                if uia_target is not None
                else rectangle
            )
            if not highlight_bounds or not (
                highlight_bounds[0] <= point[0] < highlight_bounds[2]
                and highlight_bounds[1] <= point[1] < highlight_bounds[3]
                and 8 <= highlight_bounds[2] - highlight_bounds[0] <= 600
                and 8 <= highlight_bounds[3] - highlight_bounds[1] <= 600
            ):
                highlight_bounds = None
            pointer_result = self._tool_registry.call(
                tool_name,
                {
                    "action": tool_name,
                    "rectangle": target.rectangle,
                    "point": point,
                    "animate": pointer_animation_enabled,
                    "restore_after_action": not use_native_cursor,
                    "wheel_delta": wheel_delta,
                    "drag_rectangle": drag_destination_rectangle,
                    "drag_point": drag_destination_point,
                },
                execution_context=PointerExecutionContext(
                    description=description,
                    validate=self._mark_route_started(validate_dispatch),
                    validate_destination=self._mark_route_started(validate_drag_destination),
                    fast_drag=proposal.drag_pacing == "fast",
                    timing_callback=timing_callback,
                    dispatch_snapshot_callback=dispatch_snapshot_callback,
                    highlight_rectangle=(highlight_bounds or target.rectangle)
                    if tool_name
                    in {"move_pointer", "click", "double_click", "right_click", "middle_click"}
                    else None,
                    validate_hovered_target=(
                        lambda: self._confirm_screen_icon(
                            proposal.screen_icon_label,
                            rectangle,
                            point,
                            screen.screen_bounds,
                            request_id=request_id,
                            step_number=step_number,
                            label_source=proposal.screen_icon_label_source,
                            original_icon=original_icon,
                        )
                    )
                    if proposal.screen_icon_label
                    else None,
                ),
            )
            origin = pointer_result.origin
            if tool_name == "move_pointer":
                self._diagnostics.record_event(
                    request_id,
                    "pointer_route_timing",
                    duration_ms=round((time.perf_counter() - pointer_started_at) * 1000),
                    step_number=step_number,
                    origin_x=cursor_origin[0],
                    origin_y=cursor_origin[1],
                    target_x=point[0],
                    target_y=point[1],
                    includes_click=False,
                )
                try:
                    observe_hover()
                except Exception as exc:
                    logging.getLogger(__name__).warning(
                        "Could not record hover diagnostics: %s", type(exc).__name__
                    )
                return _PointerDispatchResult(origin, point)
            if tool_name in {"scroll", "drag"}:
                self._diagnostics.record_event(
                    request_id,
                    "pointer_route_timing",
                    duration_ms=round((time.perf_counter() - pointer_started_at) * 1000),
                    step_number=step_number,
                    action_kind=action,
                    origin_x=cursor_origin[0],
                    origin_y=cursor_origin[1],
                    target_x=point[0],
                    target_y=point[1],
                    wheel_delta=wheel_delta if tool_name == "scroll" else None,
                )
                return _PointerDispatchResult(origin, pointer_result.final_position)
            self._save_post_dispatch_captures(
                request_id=request_id,
                step_number=step_number,
                target_identity=expected_foreground_identity,
            )
            self._diagnostics.record_event(
                request_id,
                "pointer_route_timing",
                duration_ms=round((time.perf_counter() - pointer_started_at) * 1000),
                step_number=step_number,
                origin_x=cursor_origin[0],
                origin_y=cursor_origin[1],
                target_x=point[0],
                target_y=point[1],
                includes_click=True,
                click_count=2 if proposal.action_kind == "double_click" else 1,
                button={"right_click": "right", "middle_click": "middle"}.get(
                    proposal.action_kind, "left"
                ),
            )
            return _PointerDispatchResult(origin, point)
        except Exception as exc:
            if (
                tracker is not None
                and transition_recorded
                and not input_dispatched
                and proposal.action_kind in {"click", "double_click", "right_click", "middle_click"}
            ):
                tracker.cancel_transition()
                self._diagnostics.record_event(
                    request_id,
                    "interaction_surface_transition_cancelled",
                    step_number=step_number,
                    reason="pointer_input_not_dispatched",
                )
            if isinstance(exc, _ScreenshotGeometryChanged):
                exc.pointer_route_started = True
            raise

    def _confirm_screen_icon(
        self,
        label,
        rectangle,
        point,
        screen_bounds,
        *,
        request_id,
        step_number,
        label_source=None,
        original_icon=None,
    ):
        """Confirm the same glyph from a fresh visible crop after pointer dwell."""
        current = window_tool_session.get()
        try:
            if current is None:
                raise ValueError("window_session_unavailable")
            left, top, right, bottom = rectangle
            x1, y1, x2, y2 = screen_bounds
            # Compare embeddings from the same crop geometry.
            padding = 0 if label_source and label_source != "glyph_templates" else 8
            region = (
                max(x1, left - padding),
                max(y1, top - padding),
                min(x2, right + padding),
                min(y2, bottom + padding),
            )
            image = self._screen_capture.capture_native_region(region)
            similarity = None
            if original_icon is not None:
                try:
                    from PIL import Image

                    with Image.open(BytesIO(original_icon)) as original_crop:
                        similarity = _icon_edge_similarity(original_crop, image)
                except (OSError, RuntimeError, ValueError, AttributeError):
                    pass
            crop_filename = None
            original_filename = None
            try:
                encoded = BytesIO()
                image.save(encoded, format="PNG")
                prefix = f"icon-check-step-{step_number:02d}-{uuid4().hex[:12]}"
                hover_name = f"{prefix}-hover.png"
                self._diagnostics.save_image(
                    request_id,
                    encoded.getvalue(),
                    "image/png",
                    hover_name,
                    image.width,
                    image.height,
                    local_diagnostic=True,
                )
                crop_filename = hover_name
                if original_icon:
                    from PIL import Image

                    with Image.open(BytesIO(original_icon)) as original_image:
                        original_name = f"{prefix}-original.png"
                        self._diagnostics.save_image(
                            request_id,
                            original_icon,
                            "image/png",
                            original_name,
                            original_image.width,
                            original_image.height,
                            local_diagnostic=True,
                        )
                        original_filename = original_name
            except Exception:
                pass
            snapshot = current.snapshots.add(image, region, source="region")
            result = self._tool_registry.call(
                "recognize_snapshot_icons",
                {"snapshot_id": snapshot.snapshot_id, "region": region, "tight_crop": True},
            )
        except Exception as exc:
            raise _ScreenshotGeometryChanged("screen_icon_confirmation_unavailable") from exc
        x, y = point
        ranked_match = any(
            label.casefold()
            in {
                str(candidate).casefold()
                for candidate in (item.label, *(name for name, _ in item.alternatives))
                if candidate
            }
            and item.desktop_bounds[0] <= x < item.desktop_bounds[2]
            and item.desktop_bounds[1] <= y < item.desktop_bounds[3]
            for item in result.icons
        )
        visual_match = (
            similarity is not None
            and similarity >= 0.92
            and (region[0] <= x < region[2] and region[1] <= y < region[3])
        )
        confirmed = ranked_match or visual_match
        self._diagnostics.record_event(
            request_id,
            "screen_icon_checked_before_click",
            step_number=step_number,
            label=label,
            label_source=label_source,
            confirmed=confirmed,
            duration_ms=result.elapsed_ms,
            region=region,
            point=point,
            visual_similarity=round(similarity, 4) if similarity is not None else None,
            confirmation_method="ranked_label"
            if ranked_match
            else "edge_similarity"
            if visual_match
            else None,
            crop_file=(f"local-diagnostics/{crop_filename}" if crop_filename else None),
            original_crop_file=(
                f"local-diagnostics/{original_filename}" if original_filename else None
            ),
            observed=[
                {
                    "label": item.label,
                    "similarity": item.similarity,
                    "alternatives": list(item.alternatives),
                    "bounds": item.desktop_bounds,
                }
                for item in result.icons
            ],
        )
        if not confirmed:
            raise _ScreenshotGeometryChanged("screen_icon_changed_before_click")

    def _record_dispatch_snapshot(
        self,
        *,
        request_id: str,
        step_number: int,
        phase: str,
        cursor: tuple[int, int],
        inserted_input_count: int | None,
        requested_input_count: int,
        button: str,
        expected_identity: tuple[int, int],
        target: tuple[int, int],
    ) -> None:
        """Record native window hit-testing at the SendInput boundary."""
        try:
            foreground = self._observer.foreground_identity()
        except Exception as exc:
            foreground = None
            foreground_error = type(exc).__name__
        else:
            foreground_error = None
        try:
            hit_identities = self._observer.window_identities_at_screen_point(cursor)
            hit_windows = [
                {
                    "handle": handle,
                    "process_id": process_id,
                    "title": self._safe_window_title((handle, process_id)),
                }
                for handle, process_id in hit_identities[:8]
            ]
            hit_error = None
        except Exception as exc:
            hit_windows = []
            hit_error = type(exc).__name__
        details: dict[str, object] = {
            "step_number": step_number,
            "phase": phase,
            "cursor_x": cursor[0],
            "cursor_y": cursor[1],
            "target_x": target[0],
            "target_y": target[1],
            "button": button,
            "expected_window_handle": expected_identity[0],
            "expected_process_id": expected_identity[1],
            "expected_window_title": self._safe_window_title(expected_identity),
            "foreground_window_handle": foreground[0] if foreground else None,
            "foreground_process_id": foreground[1] if foreground else None,
            "foreground_title": self._safe_window_title(foreground) if foreground else "",
            "windows_under_pointer": hit_windows,
            "requested_input_count": requested_input_count,
            "inserted_input_count": inserted_input_count,
        }
        if foreground_error:
            details["foreground_error"] = foreground_error
        if hit_error:
            details["hit_test_error"] = hit_error
        self._diagnostics.record_event(request_id, "pointer_dispatch_snapshot", **details)

    def _safe_window_title(self, identity: tuple[int, int]) -> str:
        """Read a native window caption without letting diagnostics affect input."""
        try:
            return self._observer.window_title_for_identity(identity)
        except Exception:
            return ""

    def _save_post_dispatch_captures(
        self,
        *,
        request_id: str,
        step_number: int,
        target_identity: tuple[int, int],
    ) -> None:
        """Start local captures immediately and let the request writer save them."""
        scheduled_at = time.perf_counter()
        capture_id = uuid4().hex[:12]
        details = {"step_number": step_number, "capture_id": capture_id}
        captures_ready: Future[list[tuple[str, Future[tuple[CapturedScreen, ...]]]]] = Future()

        def capture_desktop() -> tuple[CapturedScreen, ...]:
            result = self._tool_registry.call(
                "capture_displays",
                {},
                execution_context=lambda stage, duration: self._record_dispatch_capture_event(
                    request_id,
                    "dispatch_capture_stage_timing",
                    **details,
                    view="desktop",
                    stage=stage,
                    duration_ms=duration,
                ),
            )
            return tuple(result.screens)

        def capture_app() -> tuple[CapturedScreen, ...]:
            self._observer.window_bounds_for_identity(target_identity)
            screen = self._screen_capture.capture_window(target_identity[0])
            self._observer.window_bounds_for_identity(target_identity)
            return (screen,)

        def capture_view(view, capture):
            started = time.perf_counter()
            succeeded = False
            try:
                screenshots = capture()
                succeeded = True
                return screenshots
            finally:
                self._record_dispatch_capture_event(
                    request_id,
                    "dispatch_capture_view_completed",
                    **details,
                    view=view,
                    queue_delay_ms=round((started - scheduled_at) * 1000),
                    duration_ms=round((time.perf_counter() - started) * 1000),
                    succeeded=succeeded,
                )

        capture_jobs: list[tuple[str, Future[tuple[CapturedScreen, ...]]]] = []

        def prepare_captures() -> None:
            capture_jobs.extend(captures_ready.result(timeout=_DISPATCH_CAPTURE_TIMEOUT_SECONDS))
            wait([job for _, job in capture_jobs], timeout=_DISPATCH_CAPTURE_TIMEOUT_SECONDS)

        def write_captures() -> None:
            saved = []
            for view, job in capture_jobs:
                if not job.done():
                    job.cancel()
                    self._record_dispatch_capture_event(
                        request_id, "dispatch_capture_timed_out", **details, view=view,
                    )
                    continue
                try:
                    screens = job.result()
                except Exception as exc:
                    self._record_dispatch_capture_event(
                        request_id,
                        f"dispatch_{view}_capture_failed",
                        **details,
                        exception_type=type(exc).__name__,
                        message=str(exc)[:300],
                    )
                    continue
                for screen in screens:
                    stem = (
                        screen.file_name.rsplit(".", 1)[0]
                        if view == "desktop"
                        else "target-app-window"
                    )
                    extension = {"image/webp": ".webp", "image/png": ".png"}.get(
                        screen.mime_type,
                        ".jpg",
                    )
                    name = f"action-step-{step_number:02d}-dispatch-after-{capture_id}-{stem}{extension}"
                    try:
                        self._diagnostics.save_image(
                            request_id,
                            screen.image_bytes,
                            screen.mime_type,
                            name,
                            screen.width,
                            screen.height,
                            local_diagnostic=True,
                        )
                        saved.append(f"local-diagnostics/{name}")
                    except Exception as exc:
                        self._record_dispatch_capture_event(
                            request_id,
                            "dispatch_capture_save_failed",
                            **details,
                            view=view,
                            exception_type=type(exc).__name__,
                            message=str(exc)[:300],
                        )
            self._record_dispatch_capture_event(
                request_id,
                "dispatch_diagnostic_captures_completed",
                **details,
                duration_ms=round((time.perf_counter() - scheduled_at) * 1000),
                files=saved,
                sent_to_model=False,
            )

        queue = getattr(type(self._diagnostics), "queue_artifact", None)
        queued = callable(queue)
        if queued:
            try:
                accepted = self._diagnostics.queue_artifact(
                    request_id,
                    write_captures,
                    optional_image=True,
                    prepare=prepare_captures,
                )
            except Exception:
                accepted = False
            if not accepted:
                self._record_dispatch_capture_event(
                    request_id,
                    "dispatch_diagnostic_captures_skipped",
                    **details,
                    reason="diagnostic_queue_unavailable",
                )
                return

        session = window_tool_session.get()
        selected_window = session.selected_capture_window if session is not None else None
        views = []
        if selected_window is None and self._is_desktop_diagnostic_target(target_identity):
            views.append(("desktop", capture_desktop))
        elif selected_window is None or selected_window == target_identity:
            views.append(("app", capture_app))
        jobs = []
        try:
            for view, capture in views:
                try:
                    jobs.append(
                        (view, _dispatch_capture_workers.submit(capture_view, view, capture))
                    )
                except Exception as exc:
                    self._record_dispatch_capture_event(
                        request_id,
                        f"dispatch_{view}_capture_failed",
                        **details,
                        exception_type=type(exc).__name__,
                        message=str(exc)[:300],
                    )
        finally:
            captures_ready.set_result(jobs)
        if not queued:
            prepare_captures()
            write_captures()

    def _record_dispatch_capture_event(self, request_id: str, event: str, **details) -> None:
        try:
            self._diagnostics.record_event(request_id, event, **details)
        except Exception:
            logging.getLogger(__name__).warning("Could not record a post-click capture event")

    def _uia_process_matches_window(
        self,
        point: tuple[int, int],
        identity: tuple[int, int],
        process_id: int,
    ) -> bool:
        if process_id == identity[1]:
            return True
        try:
            check = getattr(self._observer, "uia_element_belongs_to_window_at_point", None)
            return bool(
                process_id and callable(check) and check(point, identity, process_id) is True
            )
        except Exception:
            return False

    def _local_click_point_is_safe(
        self,
        point: tuple[int, int],
        rectangle: tuple[int, int, int, int],
        expected_identity: tuple[int, int],
        hit_chain: tuple[dict[str, object], ...],
        *,
        grounded_bounds: tuple[int, int, int, int] | None = None,
    ) -> bool:
        """Require the current click point to land in the target window and proposed box."""
        left, top, right, bottom = rectangle
        in_proposal = left <= point[0] < right and top <= point[1] < bottom
        in_grounded_bounds = bool(
            grounded_bounds
            and grounded_bounds[0] <= point[0] < grounded_bounds[2]
            and grounded_bounds[1] <= point[1] < grounded_bounds[3]
        )
        if not (in_proposal or in_grounded_bounds):
            return False
        try:
            if self._tracks_surface(expected_identity):
                return self._observer.surface_owns_point(expected_identity, point) is True
            if self._observer.foreground_identity() != expected_identity:
                return False
            hit_windows = self._observer.window_identities_at_screen_point(point)
            if not hit_windows or expected_identity not in hit_windows:
                return False
            if hit_windows[0][1] != expected_identity[1] and not self._uia_process_matches_window(
                point,
                expected_identity,
                int(hit_chain[0].get("process_id") or 0) if hit_chain else hit_windows[0][1],
            ):
                return False
            if hit_chain and not self._uia_process_matches_window(
                point,
                expected_identity,
                int(hit_chain[0].get("process_id") or 0),
            ):
                return False
            return True
        except Exception:
            return False

    def _ground_visual_click_point(
        self,
        *,
        point: tuple[int, int],
        proposal_rectangle: tuple[int, int, int, int],
        proposal: VisualTargetProposal,
        expected_identity: tuple[int, int],
        request_id: str,
        step_number: int,
        expected_uia_element: dict[str, object] | None = None,
    ) -> tuple[tuple[int, int], dict[str, object] | None]:
        """Reject covered points and snap only to a compact, matching UIA control."""
        # A screenshot/planning round trip can outlive the target window. Check
        # the cheap OS process signal and HWND before interpreting a point hit
        # as an overlay. Otherwise a dead app can be misreported as obscured.
        process_status = getattr(self._window_manager, "process_status", None)
        if callable(process_status):
            started = time.perf_counter()
            try:
                status = process_status(expected_identity[1])
            except Exception as exc:
                status = "unknown"
                self._diagnostics.record_event(
                    request_id,
                    "target_process_status_check_failed",
                    step_number=step_number,
                    phase="before_point_hit_test",
                    process_id=expected_identity[1],
                    exception_type=type(exc).__name__,
                )
            self._diagnostics.record_event(
                request_id,
                "target_process_status_checked",
                step_number=step_number,
                phase="before_point_hit_test",
                process_id=expected_identity[1],
                status=status,
                duration_ms=round((time.perf_counter() - started) * 1000, 2),
            )
            if status == "exited":
                raise _ScreenshotGeometryChanged(
                    "target_process_exited_before_hit_test",
                    details={"process_id": expected_identity[1]},
                )
        lifecycle_state = self._target_window_lifecycle_state(
            expected_identity,
            request_id=request_id,
            step_number=step_number,
            phase="before_point_hit_test",
        )
        if lifecycle_state in {"hidden", "cloaked"}:
            raise _ScreenshotGeometryChanged(
                f"target_window_{lifecycle_state}_before_hit_test",
                details={"process_id": expected_identity[1]},
            )
        try:
            self._observer.window_bounds_for_identity(expected_identity)
        except Exception as exc:
            self._diagnostics.record_event(
                request_id,
                "target_window_unavailable_before_point_hit_test",
                step_number=step_number,
                process_id=expected_identity[1],
                window_handle=expected_identity[0],
                exception_type=type(exc).__name__,
                exception_message=str(exc)[:300],
            )
            raise _ScreenshotGeometryChanged(
                "target_window_revalidation_failed_before_hit_test",
                details={"exception_type": type(exc).__name__},
            ) from exc
        hit = self._query_uia_element_at_point(
            point,
            request_id=request_id,
            step_number=step_number,
            phase="proposal",
        )
        if expected_uia_element is not None and not self._same_uia_element(
            expected_uia_element, hit
        ):
            raise _ScreenshotGeometryChanged(
                "uia_target_mismatch_before_click",
                details={
                    "point": point,
                    "expected_name": expected_uia_element.get("name"),
                    "hit_name": hit.get("name") if hit else None,
                },
            )
        if hit is None:
            if proposal.screen_text_grounded:
                raise _ScreenshotGeometryChanged("screen_text_target_not_verified")
            return point, None
        hit_process_id = int(hit.get("process_id") or 0)
        if hit_process_id and hit_process_id != expected_identity[1]:
            belongs = (
                self._observer.surface_owns_point(expected_identity, point)
                if self._tracks_surface(expected_identity)
                else self._uia_process_matches_window(point, expected_identity, hit_process_id)
            )
            self._diagnostics.record_event(
                request_id,
                "uia_hosted_target_relationship_checked",
                step_number=step_number,
                point=point,
                target_process_id=expected_identity[1],
                hit_process_id=hit_process_id,
                belongs=belongs,
            )
            if not belongs:
                self._diagnostics.record_event(
                    request_id,
                    "uia_visual_target_obscured",
                    step_number=step_number,
                    point=point,
                    target_process_id=expected_identity[1],
                    hit_process_id=hit_process_id,
                    hit_name=hit.get("name"),
                    hit_role=hit.get("role"),
                    hit_rectangle=hit.get("rectangle"),
                )
                raise _ScreenshotGeometryChanged(
                    "visual_target_obscured_by_other_process",
                    details={
                        "point": point,
                        "target_process_id": expected_identity[1],
                        "hit_process_id": hit_process_id,
                    },
                )
        if expected_uia_element is not None:
            return point, hit
        if proposal.screen_text_grounded:
            role = str(hit.get("role") or "").casefold()
            control = self._resolve_screen_text_control(point, proposal.description, hit)
            if control is None:
                raise _ScreenshotGeometryChanged(
                    "screen_text_target_not_verified",
                    details={"point": point, "hit_role": role},
                )
            if control is not hit:
                self._diagnostics.record_event(
                    request_id,
                    "screen_text_target_resolved_to_parent",
                    step_number=step_number,
                    point=point,
                    target=proposal.description,
                    parent_role=control.get("role"),
                    parent_rectangle=control.get("rectangle"),
                )
            return point, control
        if proposal.screen_icon_label:
            # A visual label describes pixels; a UIA name often describes the action.
            # Keep the original glyph point so fresh icon confirmation uses the same crop.
            bounds = self._rect_tuple(hit.get("rectangle"))
            role = str(hit.get("role") or "").casefold()
            if hit.get("enabled") is False:
                raise _ScreenshotGeometryChanged(
                    "uia_icon_target_disabled", details={"point": point}
                )
            width = bounds[2] - bounds[0] if bounds else 0
            height = bounds[3] - bounds[1] if bounds else 0
            pw = proposal_rectangle[2] - proposal_rectangle[0]
            ph = proposal_rectangle[3] - proposal_rectangle[1]
            actionable = role in {
                "button",
                "checkbox",
                "combobox",
                "hyperlink",
                "listitem",
                "menuitem",
                "radiobutton",
                "splitbutton",
                "tabitem",
                "treeitem",
            }
            if (
                bounds
                and actionable
                and pw > 0
                and ph > 0
                and bounds[0] <= point[0] < bounds[2]
                and bounds[1] <= point[1] < bounds[3]
                and width <= pw * 4
                and height <= ph * 4
                and width * height <= pw * ph * 8
            ):
                self._diagnostics.record_event(
                    request_id,
                    "uia_icon_control_identified",
                    step_number=step_number,
                    point=point,
                    icon_label=proposal.screen_icon_label,
                    hit_name=hit.get("name"),
                    hit_role=hit.get("role"),
                    hit_rectangle=bounds,
                )
                return point, hit
            self._diagnostics.record_event(
                request_id,
                "uia_icon_control_unconfirmed",
                step_number=step_number,
                point=point,
                icon_label=proposal.screen_icon_label,
                hit_name=hit.get("name"),
                hit_role=hit.get("role"),
                hit_rectangle=hit.get("rectangle"),
            )
            return point, None
        if not self._uia_element_matches_visual_target(hit, proposal, proposal_rectangle):
            self._diagnostics.record_event(
                request_id,
                "uia_visual_target_not_plausible",
                step_number=step_number,
                point=point,
                target=proposal.description,
                hit_name=hit.get("name"),
                hit_role=hit.get("role"),
                hit_rectangle=hit.get("rectangle"),
            )
            if proposal.grounding_method == "ocr_first":
                name_terms = self._meaningful_ui_terms(str(hit.get("name") or ""))
                target_terms = self._meaningful_ui_terms(proposal.description)
                if (
                    name_terms
                    and target_terms
                    and name_terms.isdisjoint(target_terms)
                    and str(hit.get("role") or "").casefold()
                    in {
                        "button",
                        "checkbox",
                        "combobox",
                        "hyperlink",
                        "listitem",
                        "menuitem",
                        "radiobutton",
                        "splitbutton",
                        "tabitem",
                        "treeitem",
                    }
                ):
                    raise _ScreenshotGeometryChanged(
                        "uia_target_mismatch_before_click",
                        details={"point": point, "hit_name": hit.get("name")},
                    )
            return point, None
        bounds = self._rect_tuple(hit.get("rectangle"))
        if bounds is None:
            return point, None
        snapped = ((bounds[0] + bounds[2]) // 2, (bounds[1] + bounds[3]) // 2)
        self._diagnostics.record_event(
            request_id,
            "uia_visual_target_snapped",
            step_number=step_number,
            proposed_point=point,
            snapped_point=snapped,
            target=proposal.description,
            hit_name=hit.get("name"),
            hit_role=hit.get("role"),
            hit_rectangle=bounds,
        )
        return snapped, hit

    def _resolve_screen_text_control(
        self,
        point: tuple[int, int],
        label: str,
        hit: dict[str, object] | None,
    ) -> dict[str, object] | None:
        """Resolve the first actionable control that owns a matching text hit."""
        if hit is None or hit.get("enabled") is False:
            return None

        def matches(control: dict[str, object]) -> bool:
            name = str(control.get("name") or "").strip()
            bounds = self._rect_tuple(control.get("rectangle"))
            return bool(
                name
                and bounds
                and ocr_label_matches_control(label, name)
                and bounds[0] <= point[0] < bounds[2]
                and bounds[1] <= point[1] < bounds[3]
            )

        role = str(hit.get("role") or "").casefold()
        if role in _TEXT_CLICK_ROLES:
            return hit if matches(hit) else None
        if role != "text" or not matches(hit):
            return None
        try:
            chain = self._observer.hit_test_at_point(point)
        except (AttributeError, OSError, RuntimeError, ValueError, TypeError):
            return None
        if (
            not isinstance(chain, (list, tuple))
            or not chain
            or not self._same_uia_element(hit, chain[0])
        ):
            return None
        for parent in chain[1:]:
            if not parent.get("process_id") or parent["process_id"] != hit.get("process_id"):
                break
            role = str(parent.get("role") or "").casefold()
            if parent.get("enabled") is False or role in {"header", "headeritem"}:
                break
            if role in _TEXT_CLICK_ROLES:
                return parent if parent.get("enabled") is True and matches(parent) else None
        return None

    def _query_uia_element_at_point(
        self,
        point: tuple[int, int],
        *,
        request_id: str,
        step_number: int,
        phase: str,
    ) -> dict[str, object] | None:
        started = time.perf_counter()
        try:
            hit = self._tool_registry.call("inspect_point", {"x": point[0], "y": point[1]}).element
            status = "matched" if isinstance(hit, dict) else "unavailable"
        except Exception as exc:
            hit = None
            status = "error"
            exception_type = type(exc).__name__
        self._diagnostics.record_event(
            request_id,
            "uia_point_lookup",
            step_number=step_number,
            phase=phase,
            point=point,
            duration_ms=round((time.perf_counter() - started) * 1_000, 2),
            status=status,
            **({"exception_type": exception_type} if status == "error" else {}),
            **(
                {
                    "hit_name": hit.get("name"),
                    "hit_role": hit.get("role"),
                    "hit_process_id": hit.get("process_id"),
                    "hit_rectangle": hit.get("rectangle"),
                }
                if hit
                else {}
            ),
        )
        return hit if isinstance(hit, dict) else None

    @staticmethod
    def _uia_element_matches_visual_target(
        hit: dict[str, object],
        proposal: VisualTargetProposal,
        proposal_rectangle: tuple[int, int, int, int],
    ) -> bool:
        """Require matching UIA label/type and bounds close in scale to the model box."""
        bounds = ScreenshotActionGrounder._rect_tuple(hit.get("rectangle"))
        role = str(hit.get("role") or "").casefold()
        name_terms = ScreenshotActionGrounder._meaningful_ui_terms(str(hit.get("name") or ""))
        target_terms = ScreenshotActionGrounder._meaningful_ui_terms(proposal.description)
        if bounds is None or not name_terms or not (name_terms & target_terms):
            return False
        role_matches = {
            "button": {
                "button",
                "checkbox",
                "hyperlink",
                "menuitem",
                "radiobutton",
                "splitbutton",
                "tabitem",
            },
            "text_input": {"combobox", "document", "edit"},
            "other": {"dataitem", "listitem", "tabitem", "text", "treeitem"},
        }.get(proposal.target_kind, set())
        if role not in role_matches:
            return False
        width = bounds[2] - bounds[0]
        height = bounds[3] - bounds[1]
        proposed_width = proposal_rectangle[2] - proposal_rectangle[0]
        proposed_height = proposal_rectangle[3] - proposal_rectangle[1]
        return (
            width > 0
            and height > 0
            and width <= proposed_width * 4
            and height <= proposed_height * 4
            and width * height <= proposed_width * proposed_height * 8
        )

    def _window_for_desktop_target(
        self,
        screen: CapturedScreen,
        proposal: VisualTargetProposal,
        point: tuple[int, int],
        current: tuple[int, int] | None,
    ) -> tuple[int, int] | None:
        """Identify an explicitly pictured control's window before activating an old target."""
        try:
            if (
                proposal.target_matches_goal != "yes"
                or screen.screen_bounds not in self._screen_capture.display_bounds()
            ):
                return None
            hit = self._observer.element_at_point(point)
            if not isinstance(hit, dict):
                return None
            name = self._meaningful_ui_terms(str(hit.get("name") or ""))
            described = self._meaningful_ui_terms(proposal.description)
            if not name or not name.intersection(described):
                return None
            candidates = self._observer.window_identities_at_screen_point(point)
            for identity in candidates:
                if identity == current or not self._observer.surface_owns_point(identity, point):
                    continue
                info = self._window_manager.agent_window_info(identity)
                if info.get("visible") and info.get("state") in {"foreground", "background"}:
                    return identity
        except (AttributeError, TypeError, ValueError, OSError, RuntimeError):
            pass
        return None

    @staticmethod
    def _meaningful_ui_terms(value: str) -> set[str]:
        ignored = {
            "a",
            "an",
            "and",
            "at",
            "by",
            "click",
            "control",
            "for",
            "in",
            "icon",
            "on",
            "the",
            "to",
            "with",
        }
        return {
            term
            for term in re.findall(r"[^\W_]+", value.casefold())
            if len(term) > 1 and term not in ignored
        }

    @staticmethod
    def _rect_tuple(value: object) -> tuple[int, int, int, int] | None:
        if (
            not isinstance(value, (tuple, list))
            or len(value) != 4
            or any(type(part) is not int for part in value)
        ):
            return None
        rectangle = tuple(value)
        return rectangle if rectangle[0] < rectangle[2] and rectangle[1] < rectangle[3] else None

    @staticmethod
    def _same_uia_element(
        expected: dict[str, object] | None,
        current: dict[str, object] | None,
    ) -> bool:
        if expected is None or current is None:
            return False
        return all(
            expected.get(key) == current.get(key)
            for key in ("name", "role", "automation_id", "rectangle", "process_id")
        )

    def _is_desktop_diagnostic_target(self, identity: tuple[int, int]) -> bool:
        try:
            return self._window_manager.is_desktop_window(identity) is True
        except (AttributeError, OSError, RuntimeError, ValueError):
            return False

    def _capture_hover_diagnostics(
        self,
        *,
        request_id: str,
        step_number: int,
        point: tuple[int, int],
        target_identity: tuple[int, int],
    ) -> None:
        """Save the bounded target while the real pointer hovers over it."""
        try:
            actual_before = self._pointer.position()
        except OSError:
            actual_before = None
        self._diagnostics.record_event(
            request_id,
            "screenshot_pointer_hovered_target",
            step_number=step_number,
            target_x=point[0],
            target_y=point[1],
            actual_pointer_before=actual_before,
            dwell_ms=self._HOVER_DWELL_MS,
        )
        self._diagnostics.record_event(
            request_id,
            "screenshot_hover_observation_started",
            step_number=step_number,
        )
        try:
            session = window_tool_session.get()
            selected_window = session.selected_capture_window if session is not None else None
            if selected_window is None and self._is_desktop_diagnostic_target(target_identity):
                screens = self._tool_registry.call("capture_displays", {}).screens
            elif selected_window is None or selected_window == target_identity:
                self._observer.window_bounds_for_identity(target_identity)
                screen = self._tool_registry.call(
                    "capture_window", {"handle": target_identity[0]}
                ).screen
                self._observer.window_bounds_for_identity(target_identity)
                screens = (screen,)
            else:
                return
        except Exception as exc:
            self._diagnostics.record_event(
                request_id,
                "screenshot_hover_observation_failed",
                step_number=step_number,
                exception_type=type(exc).__name__,
            )
            return

        try:
            actual_after = self._pointer.position()
        except OSError:
            actual_after = None

        for display_index, screen in enumerate(screens, start=1):
            stem = screen.file_name.rsplit(".", 1)[0]
            extension = ".webp" if screen.mime_type == "image/webp" else ".jpg"
            try:
                self._diagnostics.save_image(
                    request_id,
                    screen.image_bytes,
                    screen.mime_type,
                    f"action-step-{step_number:02d}-hover-display-{display_index:02d}-{stem}{extension}",
                    screen.width,
                    screen.height,
                    local_diagnostic=True,
                )
            except OSError as exc:
                self._diagnostics.record_event(
                    request_id,
                    "screenshot_hover_diagnostics_save_failed",
                    step_number=step_number,
                    display_index=display_index,
                    exception_type=type(exc).__name__,
                )
                continue
        self._diagnostics.record_event(
            request_id,
            "screenshot_hover_observation_completed",
            step_number=step_number,
            display_count=len(screens),
            actual_pointer_before=actual_before,
            actual_pointer_after=actual_after,
            display_bounds=[screen.screen_bounds for screen in screens],
            cursor_in_image=False,
        )

    @staticmethod
    def _mark_route_started(validator: Callable[[], None]) -> Callable[[], None]:
        """Mark geometry invalidation after cursor movement so the overlay can resume there."""

        def validate() -> None:
            try:
                validator()
            except _ScreenshotGeometryChanged as exc:
                exc.pointer_route_started = True
                raise

        return validate

    def _revalidate_captured_window(
        self,
        *,
        target_identity: tuple[int, int],
        target_bounds: tuple[int, int, int, int],
        capture_foreground_identity: tuple[int, int],
        request_id: str,
        step_number: int,
        planning_attempt: int,
        phase: str,
        background_capture: bool = False,
    ) -> bool:
        """Reject a capture if focus or the target window changed before planning continues."""
        tracker = self._surface_tracker.get()
        if (
            tracker is not None
            and tracker.identity == target_identity
            and not tracker.is_exposed(target_identity)
        ):
            raise _ScreenshotGeometryChanged("interaction_surface_no_longer_exposed")
        try:
            current_identity = self._observer.foreground_identity()
        except Exception as exc:
            self._diagnostics.record_event(
                request_id,
                "screenshot_foreground_revalidation_failed",
                step_number=step_number,
                planning_attempt=planning_attempt,
                phase=phase,
                exception_type=type(exc).__name__,
            )
            return False
        if current_identity != capture_foreground_identity:
            self._diagnostics.record_event(
                request_id,
                "multimodal_foreground_changed_during_observation_allowed",
                step_number=step_number,
                planning_attempt=planning_attempt,
                phase=phase,
                capture_foreground_identity=capture_foreground_identity,
                current_foreground_identity=current_identity,
            )
        try:
            current_bounds = self._observer.window_bounds_for_identity(target_identity)
        except Exception as exc:
            self._diagnostics.record_event(
                request_id,
                "screenshot_target_window_revalidation_failed",
                step_number=step_number,
                planning_attempt=planning_attempt,
                phase=phase,
                exception_type=type(exc).__name__,
                exception_message=str(exc)[:500],
                target_window_handle=target_identity[0],
                target_process_id=target_identity[1],
                captured_bounds=target_bounds,
            )
            raise _ScreenshotGeometryChanged(
                f"target_window_revalidation_failed_{phase}",
                details={"exception_type": type(exc).__name__},
            ) from exc
        if current_bounds != target_bounds:
            self._diagnostics.record_event(
                request_id,
                "screenshot_target_window_geometry_changed",
                step_number=step_number,
                planning_attempt=planning_attempt,
                phase=phase,
                captured_bounds=target_bounds,
                current_bounds=current_bounds,
            )
            raise _ScreenshotGeometryChanged(
                f"target_window_bounds_changed_{phase}",
                details={
                    "captured_window_bounds": target_bounds,
                    "current_window_bounds": current_bounds,
                },
            )
        return True

    def _validate_hover_chain_context(
        self,
        request_id: str,
        step_number: int,
        identity: tuple[int, int],
        window_bounds: tuple[int, int, int, int],
        screen_bounds: tuple[int, int, int, int] | None,
        point: tuple[int, int],
        capture_foreground_identity: tuple[int, int],
    ) -> None:
        """Recheck the window, hit point and real pointer before a hover follow-up."""
        check_interruption = getattr(self._pointer, "check_interruption", None)
        if callable(check_interruption):
            check_interruption()
        self._validate_click_context(
            request_id,
            step_number,
            identity,
            window_bounds,
            screen_bounds,
            point,
            capture_foreground_identity,
        )
        try:
            current_pointer = self._pointer.position()
        except OSError as exc:
            raise _ScreenshotGeometryChanged("pointer_unavailable_after_hover") from exc
        if not self._points_are_near(current_pointer, point):
            raise _ScreenshotGeometryChanged("pointer_moved_after_hover")

    def _validate_click_context(
        self,
        request_id: str,
        step_number: int,
        expected_identity: tuple[int, int],
        expected_window_bounds: tuple[int, int, int, int],
        expected_display_bounds: tuple[int, int, int, int] | None,
        point: tuple[int, int],
        capture_foreground_identity: tuple[int, int],
    ) -> None:
        """Validate background-window geometry and hit-test the exact click location."""
        try:
            current_identity = self._observer.foreground_identity()
        except Exception as exc:
            raise ActionTargetChanged("foreground_unavailable_before_screenshot_click") from exc
        callback = self._foreground_change_callback.get()
        if current_identity != capture_foreground_identity:
            if callback is not None:
                callback(current_identity)
            self._diagnostics.record_event(
                request_id,
                "screenshot_foreground_changed_before_click",
                step_number=step_number,
                capture_foreground_identity=capture_foreground_identity,
                current_foreground_identity=current_identity,
            )
            raise _ScreenshotGeometryChanged(
                "foreground_changed_before_click",
                details={
                    "capture_foreground_identity": capture_foreground_identity,
                    "current_foreground_identity": current_identity,
                },
            )
        if callback is not None and current_identity != expected_identity:
            callback(current_identity)
        if expected_display_bounds is None:
            raise ActionTargetChanged("screenshot_display_bounds_missing")
        try:
            current_window_bounds = self._observer.window_bounds_for_identity(expected_identity)
        except Exception as exc:
            self._diagnostics.record_event(
                request_id,
                "screenshot_target_window_revalidation_failed",
                step_number=step_number,
                phase="before_click",
                exception_type=type(exc).__name__,
                exception_message=str(exc)[:500],
                target_window_handle=expected_identity[0],
                target_process_id=expected_identity[1],
                captured_bounds=expected_window_bounds,
            )
            raise _ScreenshotGeometryChanged(
                "target_window_revalidation_failed_before_click",
                details={"exception_type": type(exc).__name__},
            ) from exc
        try:
            current_display_bounds = self._screen_capture.display_bounds()
        except Exception as exc:
            raise ActionTargetChanged("screenshot_geometry_revalidation_failed") from exc
        if current_window_bounds != expected_window_bounds:
            raise _ScreenshotGeometryChanged(
                "target_window_geometry_changed",
                details={
                    "captured_window_bounds": expected_window_bounds,
                    "current_window_bounds": current_window_bounds,
                },
            )
        is_display_capture = expected_display_bounds in current_display_bounds
        is_window_capture = expected_display_bounds == _visible_window_bounds(
            current_window_bounds,
            current_display_bounds,
        )
        if not is_display_capture and not is_window_capture:
            try:
                is_window_capture = (
                    expected_display_bounds
                    == self._screen_capture.window_capture_bounds(expected_identity[0])
                )
            except Exception:
                is_window_capture = False
        if not is_display_capture and not is_window_capture:
            raise _ScreenshotGeometryChanged(
                "display_geometry_changed",
                details={
                    "captured_bounds": expected_display_bounds,
                    "current_display_bounds": current_display_bounds,
                },
            )
        point_on_display = any(
            left <= point[0] < right and top <= point[1] < bottom
            for left, top, right, bottom in current_display_bounds
        )
        if not point_on_display:
            raise _ScreenshotGeometryChanged(
                "target_point_outside_connected_displays",
                details={"point": point},
            )
        tracked_surface = self._tracks_surface(expected_identity)
        hit_windows = (
            () if tracked_surface else self._observer.window_identities_at_screen_point(point)
        )
        target_is_topmost = (
            self._observer.surface_owns_point(expected_identity, point) is True
            if tracked_surface
            else expected_identity in hit_windows
        )
        if not target_is_topmost:
            self._diagnostics.record_event(
                request_id,
                "screenshot_target_not_topmost_at_click_point",
                step_number=step_number,
                target_process_id=expected_identity[1],
                point=point,
                hit_windows=hit_windows,
                active_process_id=current_identity[1],
            )
            raise _ScreenshotGeometryChanged(
                "target_not_topmost_at_click_point",
                details={
                    "target_process_id": expected_identity[1],
                    "active_process_id": current_identity[1],
                    "hit_windows": hit_windows,
                    "point": point,
                },
            )

    def _record_click(
        self,
        *,
        request_id: str,
        step_number: int,
        proposal: VisualTargetProposal,
        screen: CapturedScreen,
        target_window_bounds: tuple[int, int, int, int],
        origin: tuple[int, int],
        point: tuple[int, int],
        use_native_cursor: bool,
        event: str,
    ) -> None:
        box = proposal.box_1000
        image_target = (
            (
                round(((box[0] + box[2]) / 2_000) * screen.width),
                round(((box[1] + box[3]) / 2_000) * screen.height),
            )
            if box is not None
            else None
        )
        self._diagnostics.record_event(
            request_id,
            event,
            step_number=step_number,
            target=proposal.description,
            action_kind=proposal.action_kind,
            confidence=proposal.confidence,
            image_index=proposal.screen_index + 1,
            display_index=(
                proposal.screen_index + 1
                if "window capture" not in screen.label.casefold()
                else None
            ),
            display_label=screen.label,
            target_window_bounds=target_window_bounds,
            screen_bounds=screen.screen_bounds,
            screenshot_size=[screen.width, screen.height],
            target_box_1000=proposal.box_1000,
            target_image_x=image_target[0] if image_target is not None else None,
            target_image_y=image_target[1] if image_target is not None else None,
            target_x=point[0],
            target_y=point[1],
            click_count=(2 if proposal.action_kind == "double_click" else 1),
            scroll_amount=proposal.scroll_amount,
            drag_destination_box_1000=proposal.drag_destination_box_1000,
            cursor_mode="system_pointer",
        )
        self._diagnostics.record_event(
            request_id,
            "screenshot_pointer_route_completed",
            step_number=step_number,
            origin_x=origin[0],
            origin_y=origin[1],
            target_x=point[0],
            target_y=point[1],
            action_kind=proposal.action_kind,
            click_count=2 if proposal.action_kind == "double_click" else 1,
        )

    @classmethod
    def _target_point(
        cls,
        screen: CapturedScreen,
        proposal: VisualTargetProposal,
    ) -> tuple[int, int] | None:
        """Scale the normalized target center to desktop pixels after local checks."""
        box = proposal.box_1000
        bounds = screen.screen_bounds
        if (
            bounds is None
            or box is None
            or type(proposal.confidence) not in (int, float)
            or not 0.0 <= proposal.confidence <= 1.0
            or proposal.confidence < MIN_VISUAL_TARGET_CONFIDENCE
            or len(box) != 4
            or any(type(value) is not int for value in box)
        ):
            return None
        x1, y1, x2, y2 = box
        if (
            x1 < 0
            or y1 < 0
            or x2 > 1000
            or y2 > 1000
            or x2 - x1 < 2
            or y2 - y1 < 2
            or (
                proposal.action_kind not in {"scroll_up", "scroll_down"}
                and (x2 - x1) * (y2 - y1) > 300_000
            )
        ):
            return None
        left, top, right, bottom = bounds
        if right <= left or bottom <= top:
            return None
        point = (
            left + round(((x1 + x2) / 2_000) * (right - left)),
            top + round(((y1 + y2) / 2_000) * (bottom - top)),
        )
        return point if left <= point[0] < right and top <= point[1] < bottom else None
