"""Client-side policy and execution for model-proposed desktop interactions."""

import json
import os
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, replace

from desktop_agent.application.conditional_plan_executor import (
    ConditionalPlanExecutor,
)
from desktop_agent.application.errors import (
    ActionTargetChanged,
    UserInterruptedPointerMove,
)
from desktop_agent.application.hybrid_execution import HybridExecutionState
from desktop_agent.application.ocr_verification import verify_local_ocr
from desktop_agent.application.ports import (
    ApplicationSelector,
    DesktopActionPlanner,
    DesktopPointerInput,
    DesktopScreenCapture,
    DesktopTextInput,
    DesktopUIAutomation,
    DesktopWindowManager,
    VoiceRequestDiagnostics,
)
from desktop_agent.application.screenshot_action_grounder import ScreenshotActionGrounder
from desktop_agent.application.system_ui_tools import SurfaceTracker, register_system_ui_navigation
from desktop_agent.application.tool_registry import (
    DesktopItemResult,
    FindDesktopItemInput,
    PointDesktopItemResult,
    ToolCapabilityUnavailable,
    ToolDefinition,
    ToolRegistry,
    register_accessible_control_lookup,
    register_change_wait,
    register_control_wait,
    register_desktop_item_pointer,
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
from desktop_agent.application.usage_context import request_id_context
from desktop_agent.application.window_tool_session import WindowToolSession, window_tool_session
from desktop_agent.domain.application_selection import ApplicationSelectionStatus
from desktop_agent.domain.desktop_action import (
    DEFAULT_SETTLE_WAIT_SECONDS,
    MIN_SETTLE_WAIT_SECONDS,
    ActionRisk,
    ControlTarget,
    RequestIntent,
    RequestPlan,
    WindowActivation,
)
from desktop_agent.domain.platform_capabilities import PlatformCapabilityReport
from desktop_agent.domain.screen_capture import (
    MIN_VISUAL_TARGET_CONFIDENCE,
    CapturedScreen,
)
from desktop_agent.domain.voice_request import (
    LocalDesktopCommand, PointerWindowContext, explicit_click_label, explicit_local_command,
    is_single_launch_context,
)
from desktop_agent.i18n import translate


def _observation_error_details(exc: Exception) -> dict[str, object]:
    """Capture bounded local diagnostics without depending on a COM implementation."""
    cause = getattr(exc, "original_exception", exc)
    hresult = getattr(cause, "hresult", None)
    if type(hresult) is not int:
        hresult = None
    return {
        "exception_type": type(cause).__name__,
        "observation_stage": getattr(exc, "stage", "unknown"),
        "exception_message": str(cause)[:1000],
        "hresult": hresult,
        "hresult_hex": f"0x{hresult & 0xFFFFFFFF:08X}" if hresult is not None else None,
    }


@dataclass(frozen=True, slots=True)
class _LocalPlanAttempt:
    """Local graph outcome for a later visual fallback."""

    action_result: tuple[str, tuple[tuple[int, int], tuple[int, int]] | None] | None


class DesktopActionService:
    """Ground model proposals using the selected source, then enforce local policy."""

    _SUPPORTED_CONTROL_TYPES = frozenset(
        {"Button", "MenuItem", "TabItem", "CheckBox", "RadioButton", "ListItem"}
    )
    _GUIDE_NAVIGATION_TYPES = frozenset({"Button", "MenuItem", "TabItem", "ListItem"})

    def __init__(
        self,
        *,
        observer: DesktopUIAutomation,
        planner: DesktopActionPlanner,
        pointer: DesktopPointerInput,
        text_input: DesktopTextInput,
        screen_capture: DesktopScreenCapture,
        window_manager: DesktopWindowManager,
        application_selector: ApplicationSelector,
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
        activation_order_provider: Callable[[], tuple[str, ...]] | None = None,
        task_view_activation=None,
        local_media_verifier: Callable[[RequestPlan], bool] | None = None,
        process_audio_observer: Callable | None = None,
        media_poll_settings_provider: Callable | None = None,
        automation_limits_provider: Callable | None = None,
        capability_report: PlatformCapabilityReport | None = None,
        desktop_item_locator: Callable[[str], object | None] | None = None,
        ocr_decisions=None,
        launch_readiness=None,
    ) -> None:
        self._observer = observer
        self._tool_registry = ToolRegistry(
            capability_report,
            ocr_decisions=ocr_decisions,
            launch_readiness=launch_readiness,
        )
        if local_media_verifier is not None:
            from desktop_agent.application.tool_registry import register_media_playback

            register_media_playback(
                self._tool_registry,
                local_media_verifier,
                media_poll_settings_provider,
                process_audio_observer,
            )
        if process_audio_observer is not None:
            from desktop_agent.application.tool_registry import register_process_audio

            register_process_audio(self._tool_registry, process_audio_observer)
        register_point_inspection(self._tool_registry, observer)
        register_window_capture(self._tool_registry, screen_capture)
        register_region_inspection(self._tool_registry, screen_capture)
        register_window_inspection(self._tool_registry, screen_capture)
        register_display_inspection(self._tool_registry, screen_capture)
        register_change_wait(self._tool_registry, screen_capture)
        register_control_wait(self._tool_registry, observer)
        register_accessible_control_lookup(self._tool_registry, observer)
        from desktop_agent.application.tool_registry import register_bounded_wait

        register_bounded_wait(self._tool_registry)
        register_window_observation(
            self._tool_registry,
            window_manager=window_manager,
            screen_capture=screen_capture,
            diagnostics=diagnostics,
            automation_limits_provider=automation_limits_provider,
        )
        register_window_ocr(self._tool_registry, screen_capture)
        from desktop_agent.application.snapshot_tools import register_snapshot_tools

        register_snapshot_tools(
            self._tool_registry, screen_capture, observer=observer, diagnostics=diagnostics,
            settings=media_poll_settings_provider() if media_poll_settings_provider else None,
        )
        register_text_input(self._tool_registry, text_input)
        register_keyboard_actions(self._tool_registry, text_input)
        register_pointer_actions(self._tool_registry, pointer)
        register_system_ui_navigation(
            self._tool_registry,
            observer=observer,
            pointer=pointer,
            text_input=text_input,
        )
        self._desktop_item_locator = desktop_item_locator
        self._companion_activity_callback = None

        def find_item(args: FindDesktopItemInput, _context=None) -> DesktopItemResult:
            if self._desktop_item_locator is None:
                raise ToolCapabilityUnavailable(
                    "desktop_item_lookup", "platform_adapter_not_configured"
                )
            if self._companion_activity_callback is not None:
                try:
                    self._companion_activity_callback()
                except Exception:
                    pass  # A visual cue must never prevent a lookup.
            item = self._desktop_item_locator(args.name)
            if item is None:
                raise ActionTargetChanged("desktop_item_missing_or_ambiguous")
            return DesktopItemResult(
                name=item.name,
                screen_position=item.screen_position,
                monitor=item.monitor,
                process_id=item.process_id,
            )

        self._tool_registry.register(
            ToolDefinition(
                "find_desktop_item",
                "Find a desktop item by name.",
                FindDesktopItemInput,
                DesktopItemResult,
                find_item,
                conditional_plan_safe=True,
                requires_capabilities=("desktop_item_lookup",),
            )
        )
        self._planner = planner
        configure_tools = getattr(type(planner), "set_tool_registry", None)
        if callable(configure_tools):
            configure_tools(planner, self._tool_registry)
        self._pointer = pointer
        self._text_input = text_input
        self._screen_capture = screen_capture
        self._window_manager = window_manager
        self._application_selector = application_selector
        self._diagnostics = diagnostics
        self._visual_cursor_presenter = visual_cursor_presenter
        self._conditional_plan_executor = ConditionalPlanExecutor()
        register_desktop_item_pointer(
            self._tool_registry,
            lambda item, context=None: self._point_desktop_item(
                item,
                animate=getattr(context, "animate", context is True),
            ),
        )
        self._guided_step_limit_provider = guided_step_limit_provider
        self._local_plan_execution_limit_provider = local_plan_execution_limit_provider
        self._local_plan_step_limit_provider = local_plan_step_limit_provider
        self._activation_order_provider = activation_order_provider
        self._task_view_activation = task_view_activation
        self._local_media_verifier = local_media_verifier
        self._automation_limits_provider = automation_limits_provider
        self._screenshot_grounder = ScreenshotActionGrounder(
            observer=observer,
            planner=planner,
            pointer=pointer,
            text_input=text_input,
            screen_capture=screen_capture,
            window_manager=window_manager,
            diagnostics=diagnostics,
            visual_cursor_presenter=visual_cursor_presenter,
            guided_step_limit_provider=guided_step_limit_provider,
            local_plan_execution_limit_provider=local_plan_execution_limit_provider,
            local_plan_step_limit_provider=local_plan_step_limit_provider,
            previous_pointer_context_provider=previous_pointer_context_provider,
            include_previous_visual_state_provider=include_previous_visual_state_provider,
            coordinate_grid_enabled_provider=coordinate_grid_enabled_provider,
            screen_text_first_enabled_provider=screen_text_first_enabled_provider,
            screen_map_text_limit_provider=screen_map_text_limit_provider,
            focused_click_grounding_enabled_provider=focused_click_grounding_enabled_provider,
            foreground_activator=self._activate_using_order,
            local_media_verifier=local_media_verifier,
            media_poll_settings_provider=media_poll_settings_provider,
            automation_limits_provider=automation_limits_provider,
            process_audio_observer=process_audio_observer,
            tool_registry=self._tool_registry,
        )

        from desktop_agent.application.sequence_tools import register_sequence_actions

        register_sequence_actions(self._tool_registry, self)

    def set_companion_activity_callback(self, callback) -> None:
        self._companion_activity_callback = callback

    def resolve_predicted_launch(self, text: str, prediction) -> LocalDesktopCommand | None:
        if prediction is None or prediction.intent != "open_app" or not prediction.accepted:
            return None
        if any(ord(character) < 32 for character in text):
            return None
        find_mention = getattr(type(self._window_manager), "find_catalog_launch_mention", None)
        if not callable(find_mention):
            return None
        mention = find_mention(self._window_manager, text)
        if mention is None:
            return None
        reference, context = mention
        if is_single_launch_context(context):
            return LocalDesktopCommand("open_app", reference)
        return None

    def resolve_explicit_local_command(self, text: str) -> LocalDesktopCommand | None:
        lookup = getattr(self._window_manager, "has_catalog_launch_match", None)
        choices = getattr(self._window_manager, "ambiguous_catalog_product_names", None)
        window_lookup = getattr(self._window_manager, "find_switch_window", None)
        return explicit_local_command(
            text, resolves_app=lookup, app_choices=choices, resolves_window=window_lookup,
        )

    def execute_explicit_local_command(self, command: LocalDesktopCommand, pointer_window):
        """Dispatch a local command through the approved Windows adapters."""
        if command.action == "open_app" and command.application_reference is not None:
            name = self._window_manager.open_catalog_application(command.application_reference)
            return translate("Opening {application}.", application=name)
        if command.action == "open_folder" and command.folder is not None:
            self._window_manager.open_known_folder(command.folder)
            return translate("Opened {folder}.", folder=translate(command.folder))
        if (
            command.action == "switch_window" and command.application_reference is not None
            and command.window_identity is not None
        ):
            self._window_manager.switch_to_window(command.application_reference, command.window_identity)
            return translate("Switched to {window}.", window=command.application_reference)
        if command.action not in {"scroll_up", "scroll_down"}:
            raise ValueError("unknown_local_command")
        if pointer_window is None:
            return translate("Move the pointer over the window you want to scroll, then try again.")
        identity = pointer_window.identity

        def validate():
            if not self._observer.surface_owns_point(identity, self._pointer.position()):
                raise ActionTargetChanged("The window under the pointer changed.")

        validate()
        self._pointer.scroll_at_pointer(120 if command.action == "scroll_up" else -120, validate)
        return translate("Scrolled up." if command.action == "scroll_up" else "Scrolled down.")

    def try_accessible_click(self, transcript: str, identity, request_id: str) -> str | None:
        """Try one exact requested click without capturing or running a planner."""
        label = explicit_click_label(transcript)
        if not label or identity is None or identity[1] == os.getpid():
            return None
        invoke = getattr(type(self._observer), "invoke_named_control", None)
        session = window_tool_session.get()
        if (
            not callable(invoke)
            or (session is not None and session.selected_capture_window is not None)
            or not self._tool_registry.capability_available("ui_automation")
        ):
            return None

        from desktop_agent.application.request_steering import check_for_steering
        from desktop_agent.application.usage_context import check_request_cancelled

        check_request_cancelled()
        check_for_steering()
        if not invoke(self._observer, identity, label):
            self._diagnostics.record_event(request_id, "accessible_control_lookup_missed")
            return None
        self._diagnostics.record_event(request_id, "accessible_control_invoked")
        return translate("Activated {control}.", control=label)

    def capture_foreground_identity(self) -> tuple[int, int] | None:
        """Capture the active HWND and process ID before the microphone opens."""
        try:
            return self._observer.foreground_identity()
        except Exception:
            return None

    def capture_pointer_window(self) -> PointerWindowContext | None:
        """Remember the app under the pointer at request submission."""
        try:
            point = self._pointer.position()
            return self._pointer_window_at(point)
        except Exception:
            return None

    def _pointer_window_at(self, point: tuple[int, int]) -> PointerWindowContext | None:
        try:
            hits = self._observer.window_identities_at_screen_point(point)
            if not hits or hits[0][1] == os.getpid():
                return None
            windows = {
                (info["handle"], info["process_id"])
                for info in self._window_manager.list_agent_windows()
                if info.get("state") in {"foreground", "background"}
            }
            identity = next((hit for hit in hits if hit in windows), None)
            return PointerWindowContext(point, identity) if identity is not None else None
        except Exception:
            return None

    def capture_window_at(self, point: tuple[int, int]) -> PointerWindowContext | None:
        return self._pointer_window_at(point)

    def capture_selection_evidence(self, pointer_window, rectangle):
        return self._hovered_window_evidence(pointer_window, None, rectangle)

    def _hovered_window_evidence(
        self,
        pointer_window: PointerWindowContext,
        session: WindowToolSession | None,
        selected_region: tuple[int, int, int, int] | None = None,
        *, pointer_question: bool = False,
    ) -> tuple[dict[str, object] | None, tuple[CapturedScreen, ...]]:
        """Encode the window and a readable crop from the same native frame."""
        try:
            identity = pointer_window.identity
            info = self._window_manager.agent_window_info(identity, include_title=True)
            if info.get("state") not in {"foreground", "background"}:
                return None, ()
            if (
                selected_region is None and session is not None
                and self._tool_registry.is_available("find_accessible_control")
            ):
                x, y = pointer_window.point
                context = {
                    "title": info.get("title"),
                    "state": info["state"],
                    "pointer_desktop": (x, y),
                    "window_id": session.register(identity),
                }
                session.hovered_identity = identity
                try:
                    if self._observer.surface_owns_point(identity, (x, y)):
                        hit = self._observer.element_at_point((x, y))
                        if hit:
                            context["accessible_control_at_pointer"] = {
                                key: hit[key] for key in ("name", "role", "automation_id", "help_text") if key in hit
                            }
                except Exception:
                    pass
                control = context.get("accessible_control_at_pointer", {})
                if not pointer_question or control.get("name") or control.get("help_text"):
                    return context, ()
            image, bounds = self._screen_capture.capture_native_window(identity[0])
            with image:
                left, top, right, bottom = bounds
                x, y = pointer_window.point
                if not (left <= x < right and top <= y < bottom):
                    return None, ()
                if selected_region is not None:
                    x1, y1, x2, y2 = selected_region
                    if not (left <= x1 < x2 <= right and top <= y1 < y2 <= bottom):
                        return None, ()
                    region = selected_region
                else:
                    region = (
                        max(left, x - 160), max(top, y - 160),
                        min(right, x + 160), min(bottom, y + 160),
                    )
                x1, y1, x2, y2 = region
                with image.crop((x1 - left, y1 - top, x2 - left, y2 - top)) as crop:
                    detail = self._screen_capture.encode_native_image(crop, region)
                full = None if pointer_question else self._screen_capture.encode_native_image(image, bounds)
            current = self._window_manager.agent_window_info(identity)
            if (
                current.get("state") not in {"foreground", "background"}
                or self._screen_capture.window_capture_bounds(identity[0]) != bounds
            ):
                return None, ()
            context = {
                "title": info.get("title"),
                "state": info["state"],
                "pointer_desktop": pointer_window.point,
                "window_bounds": bounds,
            }
            if selected_region is not None:
                context["user_selected_region_desktop"] = selected_region
                context["selection_instruction"] = (
                    "The second image is the exact area the user marked. "
                    "Use it as the subject of their request."
                )
            if session is not None:
                context["window_id"] = session.register(identity)
                session.hovered_identity = identity
            detail = replace(detail, label="Exact area selected by the user" if selected_region else "Detail around the user's pointer")
            if full is None:
                return context, (detail,)
            full = replace(full, label="Window containing the user's selection" if selected_region else "Window under the user's pointer")
            return context, (full, detail)
        except Exception:
            return None, ()

    def wait_for_application_catalog(self, cancel_requested=None):
        """Wait until a catalog is available or the initial scan fails."""
        from desktop_agent.application.errors import VoiceRequestError

        if not self._window_manager.wait_for_application_catalog(cancel_requested):
            if cancel_requested is not None and cancel_requested():
                raise VoiceRequestError("Request cancelled while waiting for app indexing.")
            raise VoiceRequestError("Munshi could not index apps. Please try again after indexing.")

    def _activate_by_caption_click(
        self,
        identity: tuple[int, int],
        request_id: str,
        *,
        animate: bool,
        use_native_cursor: bool,
    ) -> bool:
        """Click an exposed caption only after Windows confirms it is a title bar."""
        try:
            bounds = self._observer.window_bounds_for_identity(identity)
        except Exception:
            self._diagnostics.record_event(
                request_id, "foreground_caption_fallback_unavailable", reason="window_unavailable"
            )
            return False
        left, top, right, bottom = bounds
        point = None
        for dy in (10, 20, 30, 40):
            for numerator in (1, 2, 3):
                candidate = (left + (right - left) * numerator // 4, top + dy)
                if candidate[1] < bottom and self._observer.caption_point_is_safe(
                    identity, candidate
                ):
                    point = candidate
                    break
            if point is not None:
                break
        if point is None:
            self._diagnostics.record_event(
                request_id, "foreground_caption_fallback_unavailable", reason="no_exposed_caption"
            )
            return False

        def validate_caption() -> None:
            if self._observer.foreground_identity() == identity:
                raise ActionTargetChanged("target_already_foreground")
            if self._observer.window_bounds_for_identity(identity) != bounds:
                raise ActionTargetChanged("caption_window_moved")
            if not self._observer.caption_point_is_safe(identity, point):
                raise ActionTargetChanged("caption_no_longer_exposed")

        target = ControlTarget(
            target_id="foreground-caption",
            name="Window title bar",
            control_type="Button",
            automation_id="",
            enabled=True,
            rectangle=(point[0] - 1, point[1] - 1, point[0] + 1, point[1] + 1),
        )
        try:
            origin = self._pointer.position()
            self._visual_cursor_presenter((origin, point), animate)
            self._diagnostics.record_event(
                request_id,
                "foreground_caption_fallback_started",
                target_x=point[0],
                target_y=point[1],
            )
            self._pointer.move_to_and_click(
                target,
                animate=animate,
                validate_before_click=validate_caption,
                restore_after_action=not use_native_cursor,
            )
        except ActionTargetChanged as exc:
            if str(exc) == "target_already_foreground":
                return True
            self._diagnostics.record_event(
                request_id, "foreground_caption_fallback_failed", reason=str(exc)
            )
            return False
        except UserInterruptedPointerMove:
            raise
        except Exception as exc:
            self._diagnostics.record_event(
                request_id, "foreground_caption_fallback_failed", exception_type=type(exc).__name__
            )
            return False

        active = self._observer.foreground_identity() == identity
        self._diagnostics.record_event(
            request_id, "foreground_caption_fallback_completed", recovered=active
        )
        return active

    def _activate_using_order(
        self,
        identity: tuple[int, int],
        request_id: str,
        *,
        retry_count: int,
        animate: bool,
        use_native_cursor: bool,
        visual_fallback: Callable[[], bool] | None = None,
    ) -> bool:
        """Try the configured activation methods in order, with bounded retries."""
        default_order = ("native", "title_bar", "task_view")
        try:
            order = (
                tuple(self._activation_order_provider())
                if self._activation_order_provider
                else default_order
            )
        except Exception:
            order = default_order
        if len(order) != 3 or set(order) != set(default_order):
            order = default_order
        if order.index("task_view") < order.index("native"):
            methods = list(order)
            methods.remove("native")
            methods.insert(methods.index("task_view"), "native")
            order = tuple(methods)
        for method in order:
            attempts = max(0, retry_count) + 1 if method == "native" else 1
            for attempt in range(1, attempts + 1):
                try:
                    if self._observer.foreground_identity() == identity:
                        return True
                    if method == "native":
                        self._window_manager.activate_window(identity)
                        recovered = self._observer.foreground_identity() == identity
                    elif method == "title_bar":
                        recovered = self._activate_by_caption_click(
                            identity,
                            request_id,
                            animate=animate,
                            use_native_cursor=use_native_cursor,
                        )
                    else:
                        recovered = bool(
                            self._task_view_activation
                            and self._task_view_activation.activate(
                                identity,
                                request_id,
                                animate=animate,
                                use_native_cursor=use_native_cursor,
                                preserve_view_on_failure=visual_fallback is not None,
                            )
                        )
                except UserInterruptedPointerMove:
                    raise
                except Exception as exc:
                    recovered = False
                    self._diagnostics.record_event(
                        request_id,
                        "foreground_activation_method_error",
                        method=method,
                        attempt=attempt,
                        exception_type=type(exc).__name__,
                        failure_code=getattr(exc, "failure_code", None),
                    )
                self._diagnostics.record_event(
                    request_id,
                    "foreground_activation_method_completed",
                    method=method,
                    attempt=attempt,
                    recovered=recovered,
                )
                if recovered:
                    return self._observer.foreground_identity() == identity
                if method == "task_view" and visual_fallback is not None:
                    try:
                        recovered = visual_fallback()
                    except UserInterruptedPointerMove:
                        raise
                    except Exception as exc:
                        self._diagnostics.record_event(
                            request_id,
                            "task_view_visual_fallback_failed",
                            exception_type=type(exc).__name__,
                        )
                        recovered = False
                    self._diagnostics.record_event(
                        request_id,
                        "task_view_visual_fallback_completed",
                        recovered=recovered,
                    )
                    if recovered:
                        return self._observer.foreground_identity() == identity
        return False

    def _visually_activate_task_view_window(
        self,
        *,
        transcript: str,
        plan: RequestPlan,
        api_key: str,
        model_id: str,
        request_id: str,
        identity: tuple[int, int],
        animate: bool,
        use_native_cursor: bool,
    ) -> bool:
        """Use screenshot grounding when semantic Task View tile discovery fails."""
        session = window_tool_session.get()
        if session is not None and session.selected_capture_window is not None:
            return False
        application_name = (plan.application_reference or "").strip()
        if not application_name:
            return False
        started = time.perf_counter()
        self._diagnostics.record_event(
            request_id,
            "task_view_visual_selection_started",
            application=application_name,
        )
        try:
            capture_foreground = self._observer.foreground_identity()
            screens = self._screen_capture.capture_displays()
            for index, screen in enumerate(screens, start=1):
                extension = ".webp" if screen.mime_type == "image/webp" else ".jpg"
                try:
                    self._diagnostics.save_image(
                        request_id,
                        screen.image_bytes,
                        screen.mime_type,
                        f"task-view-activation-display-{index}{extension}",
                        screen.width,
                        screen.height,
                        local_diagnostic=True,
                        activity_label=f"Monitor {index}",
                    )
                except OSError:
                    pass
            goal = (
                "Windows Task View is open because native foreground activation failed. "
                f"Select only the visible Task View window tile for {application_name!r} "
                "to bring that existing window forward. Do not click controls inside the "
                "application. If Task View or the matching tile is not clearly visible, "
                "do not choose a target."
            )
            proposal = self._planner.propose_visual_target(
                transcript=transcript,
                goal=goal,
                completed_steps=(
                    "The requested app window exists in the background.",
                    "Windows denied native foreground activation.",
                    "Semantic Task View selection could not identify a unique visible tile. "
                    "Use the screenshot to select the matching Task View tile only.",
                ),
                screens=screens,
                api_key=api_key,
                model_id=model_id,
                environment_context=self._screen_capture.environment_context(),
                allow_completion=False,
                allow_text_input=False,
            )
            ui_state = " ".join(
                (proposal.ui_state if proposal else "").casefold().replace("-", " ").split()
            )
            task_view_visible = any(
                marker in ui_state for marker in ("task view", "task switching", "window switcher")
            )
            if (
                proposal is None
                or proposal.message
                or proposal.complete
                or proposal.wait_for_interface
                or proposal.action_kind != "click"
                or proposal.risk is not ActionRisk.NAVIGATION
                or proposal.confidence < MIN_VISUAL_TARGET_CONFIDENCE
                or application_name.casefold() not in proposal.description.casefold()
                or not task_view_visible
                or proposal.screen_index < 0
                or proposal.screen_index >= len(screens)
                or proposal.box_1000 is None
            ):
                self._diagnostics.record_event(
                    request_id,
                    "task_view_visual_selection_rejected",
                    reason="proposal_missing_or_unsafe",
                    proposal_available=proposal is not None,
                    task_view_visible=task_view_visible,
                    duration_ms=round((time.perf_counter() - started) * 1_000),
                )
                return False

            screen = screens[proposal.screen_index]
            if screen.screen_bounds is None:
                return False
            x1, y1, x2, y2 = proposal.box_1000
            if not (0 <= x1 < x2 <= 1000 and 0 <= y1 < y2 <= 1000):
                return False
            if x2 - x1 < 8 or y2 - y1 < 8 or (x2 - x1) * (y2 - y1) > 300_000:
                return False
            point = screen.map_normalized_center(proposal.box_1000)
            target_rectangle = screen.map_normalized_rectangle(proposal.box_1000)
            if self._observer.foreground_identity() != capture_foreground:
                self._diagnostics.record_event(
                    request_id,
                    "task_view_visual_selection_rejected",
                    reason="foreground_changed_during_planning",
                )
                return False

            target = ControlTarget(
                target_id="task-view-window-tile",
                name=proposal.description,
                control_type="Button",
                automation_id="",
                enabled=True,
                rectangle=target_rectangle,
            )

            def validate_target() -> None:
                if self._observer.foreground_identity() != capture_foreground:
                    raise ActionTargetChanged("foreground_changed_before_task_view_click")
                self._observer.window_bounds_for_identity(identity)

            origin = self._pointer.position()
            self._visual_cursor_presenter((origin, point), animate)
            self._pointer.move_to_and_click(
                target,
                animate=animate,
                validate_before_click=validate_target,
                restore_after_action=not use_native_cursor,
            )
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline:
                if self._observer.foreground_identity() == identity:
                    self._diagnostics.record_event(
                        request_id,
                        "task_view_visual_selection_confirmed",
                        application=application_name,
                        target=proposal.description,
                        target_x=point[0],
                        target_y=point[1],
                        confidence=proposal.confidence,
                        duration_ms=round((time.perf_counter() - started) * 1_000),
                    )
                    return True
                time.sleep(0.05)
            self._diagnostics.record_event(
                request_id,
                "task_view_visual_selection_unconfirmed",
                application=application_name,
                target=proposal.description,
                target_x=point[0],
                target_y=point[1],
                foreground_identity=self._observer.foreground_identity(),
                duration_ms=round((time.perf_counter() - started) * 1_000),
            )
            return False
        except UserInterruptedPointerMove:
            raise
        except Exception as exc:
            self._diagnostics.record_event(
                request_id,
                "task_view_visual_selection_failed",
                exception_type=type(exc).__name__,
                reason=str(exc)[:200],
                duration_ms=round((time.perf_counter() - started) * 1_000),
            )
            return False

    def plan_request(
        self,
        transcript: str,
        api_key: str,
        model_id: str,
        *,
        pointer_window: PointerWindowContext | None = None,
        selected_region: tuple[int, int, int, int] | None = None,
        selected_evidence=None,
    ) -> RequestPlan | None:
        """Plan from current context without preemptively launching an app."""
        context_started = time.perf_counter()
        runtime_context = self._screen_capture.environment_context()
        request_id = request_id_context.get()
        if request_id:
            self._diagnostics.record_event(
                request_id,
                "request_runtime_context_collected",
                duration_ms=round((time.perf_counter() - context_started) * 1000),
            )
        try:
            environment = json.loads(runtime_context)
            if not isinstance(environment, dict):
                environment = {"runtime_context": environment}
        except (TypeError, ValueError):
            environment = {"runtime_context": runtime_context}

        environment["local_plan_execution_limit"] = (
            self._local_plan_execution_limit_provider()
            if self._local_plan_execution_limit_provider
            else 128
        )
        environment["local_plan_step_limit"] = (
            self._local_plan_step_limit_provider() if self._local_plan_step_limit_provider else 128
        )

        try:
            environment["running_windows"] = self._window_manager.running_window_context()
        except Exception as exc:
            environment["running_windows"] = None
            if request_id:
                self._diagnostics.record_event(
                    request_id, "running_windows_unavailable", exception_type=type(exc).__name__
                )

        capability_context = self._tool_registry.capability_context()
        if capability_context is not None:
            environment["platform_capabilities"] = capability_context

        session = window_tool_session.get()
        from desktop_agent.domain.streaming_voice import is_pointer_question

        pointer_question = is_pointer_question(transcript)
        referring_to_screen = pointer_question or bool(
            re.search(r"\b(?:this|that|here|these|those)\b", transcript, re.I)
        )
        initial_screens = ()
        if selected_evidence is not None and pointer_window is not None:
            hovered, initial_screens = selected_evidence
            hovered = dict(hovered)
            if session is not None:
                hovered["window_id"] = session.register(pointer_window.identity)
                session.hovered_identity = pointer_window.identity
            environment["hovered_window"] = hovered
        elif selected_region is not None:
            x1, y1, x2, y2 = selected_region
            current_window = self._pointer_window_at(((x1 + x2) // 2, (y1 + y2) // 2))
            if pointer_window is None or current_window is None or current_window.identity != pointer_window.identity:
                raise ValueError("The selected area is no longer available. Please select it again.")
        if selected_evidence is None and (referring_to_screen or selected_region is not None) and pointer_window is not None:
            if selected_region is None:
                hovered, initial_screens = self._hovered_window_evidence(
                    pointer_window, session, pointer_question=pointer_question,
                )
            else:
                hovered, initial_screens = self._hovered_window_evidence(pointer_window, session, selected_region)
            if selected_region is not None and not initial_screens:
                raise ValueError("The selected area could not be captured. Please select it again.")
            if hovered is not None:
                environment["hovered_window"] = hovered
        environment_context = json.dumps(
            environment,
            ensure_ascii=True,
            separators=(",", ":"),
        )
        plan = self._plan_request_with_tools(
            transcript,
            api_key,
            model_id,
            environment_context,
            initial_screens=initial_screens,
        )
        return replace(plan, environment_context=environment_context) if plan else None

    def _plan_request_with_tools(
        self,
        transcript: str,
        api_key: str,
        model_id: str,
        environment_context: str,
        *,
        initial_screens: tuple[CapturedScreen, ...] = (),
    ) -> RequestPlan | None:
        """Keep planner window IDs request-scoped while it performs local observations."""
        session = window_tool_session.get()
        owned = session is None
        if owned:
            session = WindowToolSession(self._window_manager)
        session_token = window_tool_session.set(session)
        try:
            return self._planner.plan_request(
                transcript,
                api_key,
                model_id,
                environment_context,
                **({"initial_screens": initial_screens} if initial_screens else {}),
            )
        finally:
            if owned:
                session.close()
            window_tool_session.reset(session_token)

    def create_request_session(self, *, api_key: str = "", model_id: str = "") -> WindowToolSession:
        """Create the window and snapshot session shared by one graph invocation."""
        session = WindowToolSession(self._window_manager)
        select = getattr(type(self._planner), "select_accessible_control", None)
        if api_key and model_id and callable(select):
            session.select_accessible_control = lambda label, controls: select(
                self._planner, label, controls, api_key, model_id,
            )
        return session

    def resolve_application(
        self,
        transcript: str,
        plan: RequestPlan,
        api_key: str,
        model_id: str,
    ) -> RequestPlan:
        """Resolve only a planner-named app, or replan to clarification when unmatched."""
        if plan.application_reference is None:
            return plan

        catalog_context = self._window_manager.application_context(wait_for_initial=True)
        application_names = catalog_context.pop("launchable_applications", [])
        catalog_context.pop("application_catalog_details", None)
        if not isinstance(application_names, list) or not all(
            isinstance(name, str) for name in application_names
        ):
            application_names = []
        catalog_status = str(catalog_context.get("application_catalog_status", "degraded"))
        requested_application = plan.application_reference
        resolve_name = getattr(type(self._window_manager), "resolve_catalog_application_name", None)
        if resolve_name is not None:
            requested_application = (
                resolve_name(self._window_manager, requested_application) or requested_application
            )
        selection = self._application_selector.select_application(
            transcript,
            requested_application,
            tuple(application_names),
            api_key,
            catalog_status,
        )
        if selection.status is ApplicationSelectionStatus.SELECTED:
            return replace(
                plan,
                application_reference=selection.application_name,
            )

        try:
            clarification_context = json.loads(plan.environment_context or "{}")
            if not isinstance(clarification_context, dict):
                clarification_context = {"runtime_context": clarification_context}
        except (TypeError, ValueError):
            clarification_context = {"runtime_context": plan.environment_context}
        clarification_context.update(catalog_context)
        clarification_context["application_resolution"] = {
            "status": ApplicationSelectionStatus.NO_MATCH.value,
            "application_name": None,
            "requested_application": plan.application_reference,
            "model_id": selection.model_id,
            "candidate_count": selection.candidate_count,
        }
        clarification_plan = self._plan_request_with_tools(
            transcript,
            api_key,
            model_id,
            json.dumps(clarification_context, ensure_ascii=True, separators=(",", ":")),
        )
        if clarification_plan is None or clarification_plan.intent is not RequestIntent.CLARIFY:
            raise ValueError("Planner must clarify when a requested app has no catalog match.")
        return replace(
            clarification_plan,
            environment_context=plan.environment_context,
        )

    def handle_desktop_request(
        self,
        transcript: str,
        plan: RequestPlan,
        api_key: str,
        model_id: str,
        request_id: str,
        *,
        expected_foreground_identity: tuple[int, int] | None,
        pointer_animation_enabled: bool,
        use_native_cursor: bool,
        screenshot_foreground_retry_count: int = 9,
    ) -> tuple[str, tuple[tuple[int, int], tuple[int, int]] | None]:
        """Expose the desktop when requested and restore affected windows afterward."""
        session = window_tool_session.get()
        if (
            session is not None
            and session.hovered_identity is not None
            and not plan.application_reference
            and not plan.needs_desktop
        ):
            expected_foreground_identity = session.hovered_identity
        try:
            local_tool_call_limit = (
                int(self._local_plan_execution_limit_provider())
                if self._local_plan_execution_limit_provider
                else 128
            )
        except (OSError, TypeError, ValueError):
            local_tool_call_limit = 128
        local_tool_call_limit = max(1, min(local_tool_call_limit, 1024))
        try:
            guide_step_limit = (
                int(self._guided_step_limit_provider()) if self._guided_step_limit_provider else 128
            )
        except (OSError, TypeError, ValueError):
            guide_step_limit = 128
        from desktop_agent.application.request_steering import steering_context

        steering_inbox = steering_context.get()
        execution_state = steering_inbox.execution_state if steering_inbox else None
        if execution_state is None:
            execution_state = HybridExecutionState(
                local_tool_call_limit=local_tool_call_limit,
                guide_step_limit=max(0, min(guide_step_limit, 1000)),
                guided_task=plan.intent is RequestIntent.GUIDE,
            )
            if steering_inbox is not None:
                steering_inbox.execution_state = execution_state
        else:
            execution_state.guided_task = plan.intent is RequestIntent.GUIDE
            execution_state.ocr_ambiguity = None
        self._diagnostics.record_event(
            request_id,
            "hybrid_execution_started",
            execution_strategy=plan.execution_strategy.value,
            teaching_mode=plan.teaching_mode,
            verification_artifact=plan.verification_artifact,
            local_tool_call_limit=execution_state.local_tool_call_limit,
            guide_step_limit=(
                execution_state.guide_step_limit if execution_state.guided_task else None
            ),
        )

        def run_initial_local_plan(
            current_plan: RequestPlan,
        ) -> tuple[RequestPlan, tuple[str, tuple[tuple[int, int], tuple[int, int]] | None] | None]:
            """Run one local graph and keep visual fallback within the same task."""
            if current_plan.local_plan is None:
                return current_plan, None
            local_attempt = self._run_conditional_plan(
                current_plan,
                request_id,
                pointer_animation_enabled,
                transcript=transcript,
                api_key=api_key,
                use_native_cursor=use_native_cursor,
                activation_retry_count=screenshot_foreground_retry_count,
                execution_state=execution_state,
            )
            if local_attempt.action_result is not None:
                self._diagnostics.record_event(
                    request_id,
                    "hybrid_task_completed_locally",
                    graph_segments=execution_state.graph_segments,
                    local_tool_calls_used=execution_state.local_tool_calls_used,
                )
                return current_plan, local_attempt.action_result
            self._diagnostics.record_event(
                request_id,
                "hybrid_visual_handoff",
                graph_segments=execution_state.graph_segments,
                local_tool_calls_used=execution_state.local_tool_calls_used,
                local_tool_calls_remaining=execution_state.remaining_local_tool_calls,
            )
            return replace(current_plan, local_plan=None), None

        teaching_start_route = bool(
            plan.teaching_mode and plan.needs_desktop and plan.application_reference
        )
        if plan.intent in {RequestIntent.GUIDE, RequestIntent.CLICK} or plan.local_plan is not None:

            def is_requested_app(identity: tuple[int, int]) -> bool:
                if plan.application_reference is None:
                    return False
                match = self._window_manager.find_referenced_window(plan.application_reference)
                return isinstance(match, WindowActivation) and match.identity == identity

            execution_state.surface_tracker = SurfaceTracker(
                self._observer,
                is_requested_app,
                discover_target=teaching_start_route,
            )
        if plan.local_plan is not None:
            with self._screenshot_grounder.track_surfaces(execution_state.surface_tracker):
                plan, local_action_result = run_initial_local_plan(plan)
            if local_action_result is not None:
                return local_action_result
        if plan.intent in {RequestIntent.GUIDE, RequestIntent.CLICK}:
            required = (
                "screen_capture",
                "image_processing",
                "pointer_input",
                "window_management",
            )
            missing = next(
                (
                    capability
                    for capability in required
                    if not self._tool_registry.capability_available(capability)
                ),
                None,
            )
            if missing is not None:
                state = (
                    self._tool_registry.capability_report.capabilities.get(missing)
                    if self._tool_registry.capability_report is not None
                    else None
                )
                reason = state.reason_code if state is not None else "capability_unavailable"
                reason_labels = {
                    "image_capture_dependency_missing": "capability_reason.image_capture_dependency_missing",
                    "image_processing_dependency_missing": "capability_reason.image_processing_dependency_missing",
                }
                reason_text = translate(reason_labels.get(reason, "capability_reason.unspecified"))
                self._diagnostics.record_event(
                    request_id,
                    "required_platform_capability_unavailable",
                    capability=missing,
                    reason_code=reason,
                )
                return (
                    translate(
                        "error.required_platform_capability_unavailable",
                        capability=translate(f"capability.{missing}"),
                        reason=reason_text,
                    ),
                    None,
                )
        tracker = execution_state.surface_tracker
        surface = tracker.resolve() if tracker is not None else None
        discover_target = tracker is not None and tracker.needs_desktop_capture
        if not plan.needs_desktop or teaching_start_route or surface is not None or discover_target:
            current_identity = surface or expected_foreground_identity
            if discover_target:
                try:
                    current_identity = self._observer.foreground_identity()
                except Exception:
                    current_identity = expected_foreground_identity
            if current_identity is not None and current_identity != expected_foreground_identity:
                self._diagnostics.record_event(
                    request_id,
                    "interaction_surface_handoff",
                    target_window_handle=current_identity[0],
                    target_process_id=current_identity[1],
                    observed_surface=tracker is not None and tracker.identity == current_identity,
                    desktop_discovery=discover_target,
                )
            return self._handle_desktop_request(
                transcript,
                plan,
                api_key,
                model_id,
                request_id,
                expected_foreground_identity=current_identity,
                pointer_animation_enabled=pointer_animation_enabled,
                use_native_cursor=use_native_cursor,
                screenshot_foreground_retry_count=screenshot_foreground_retry_count,
                execution_state=execution_state,
            )
        try:
            minimized = self._window_manager.show_desktop()
        except Exception as exc:
            self._diagnostics.record_event(
                request_id,
                "show_desktop_failed",
                exception_type=type(exc).__name__,
                reason=str(exc)[:300],
            )
            self._diagnostics.record_event(request_id, "show_desktop_visual_fallback")
            return self._handle_desktop_request(
                transcript,
                plan,
                api_key,
                model_id,
                request_id,
                expected_foreground_identity=expected_foreground_identity,
                pointer_animation_enabled=pointer_animation_enabled,
                use_native_cursor=use_native_cursor,
                screenshot_foreground_retry_count=screenshot_foreground_retry_count,
                execution_state=execution_state,
            )
        try:
            self._diagnostics.record_event(
                request_id, "show_desktop_completed", minimized_count=len(minimized)
            )
            desktop_identity = self._observer.foreground_identity()
            if not self._window_manager.is_desktop_window(desktop_identity):
                raise RuntimeError("The Windows desktop did not become foreground")
            return self._handle_desktop_request(
                transcript,
                plan,
                api_key,
                model_id,
                request_id,
                expected_foreground_identity=desktop_identity,
                pointer_animation_enabled=pointer_animation_enabled,
                use_native_cursor=use_native_cursor,
                screenshot_foreground_retry_count=screenshot_foreground_retry_count,
                execution_state=execution_state,
            )
        except Exception as exc:
            self._diagnostics.record_event(
                request_id,
                "desktop_task_failed",
                exception_type=type(exc).__name__,
                reason=str(exc)[:300],
            )
            return translate("error.desktop_task_failed"), None
        finally:
            try:
                self._window_manager.restore_desktop_windows(minimized)
                self._diagnostics.record_event(
                    request_id, "desktop_windows_restored", window_count=len(minimized)
                )
            except Exception as exc:
                self._diagnostics.record_event(
                    request_id,
                    "desktop_window_restore_failed",
                    exception_type=type(exc).__name__,
                    reason=str(exc)[:300],
                )

    def _run_conditional_plan(
        self,
        plan: RequestPlan,
        request_id: str,
        animate: bool,
        *,
        transcript: str = "",
        api_key: str = "",
        use_native_cursor: bool = True,
        activation_retry_count: int = 9,
        execution_state: HybridExecutionState | None = None,
    ) -> _LocalPlanAttempt:
        """Run validated local branches, falling back to visual planning when needed."""
        if plan.local_plan is None:
            return _LocalPlanAttempt(None)
        if plan.teaching_mode:
            from desktop_agent.domain.desktop_action import TEACHING_PROHIBITED_LOCAL_TOOLS

            attempted_shortcuts = sorted(
                {
                    step.tool_name
                    for step in plan.local_plan.steps
                    if step.tool_name in TEACHING_PROHIBITED_LOCAL_TOOLS
                }
            )
            if attempted_shortcuts:
                self._diagnostics.record_event(
                    request_id,
                    "teaching_plan_direct_shortcut_rejected",
                    tools=attempted_shortcuts,
                )
                return _LocalPlanAttempt(None)

        def record_step(event: str, step_id: str, details: dict[str, object]) -> None:
            self._diagnostics.record_event(
                request_id,
                f"conditional_plan_step_{event}",
                step_id=step_id,
                **details,
            )

        started = time.perf_counter()
        session = window_tool_session.get()
        owned = session is None
        if owned:
            session = WindowToolSession(self._window_manager)
        session_token = window_tool_session.set(session)
        try:
            from desktop_agent.application.sequence_tools import SequenceContext

            if execution_state is not None:
                limit = execution_state.execution_limit_for_next_graph()
            else:
                limit = (
                    self._local_plan_execution_limit_provider()
                    if self._local_plan_execution_limit_provider
                    else 128
                )
            if limit <= 0:
                reason = "request_execution_budget_exhausted"
                if execution_state is not None:
                    execution_state.record_local_graph((), reason=reason, source="request_plan")
                return _LocalPlanAttempt(None)
            result = self._conditional_plan_executor.execute(
                plan.local_plan,
                self._tool_registry,
                execution_context=SequenceContext(
                    transcript,
                    plan,
                    request_id,
                    animate,
                    use_native_cursor,
                    check_interruption=getattr(self._pointer, "check_interruption", None),
                    surface_tracker=execution_state.surface_tracker if execution_state else None,
                    resolve_ocr_control=self._screenshot_grounder._resolve_screen_text_control,
                    activate_window=lambda identity: self._activate_using_order(
                        identity,
                        request_id,
                        retry_count=activation_retry_count,
                        animate=animate,
                        use_native_cursor=use_native_cursor,
                    ),
                ),
                execution_limit=limit,
                automation_limits=(
                    self._automation_limits_provider() if self._automation_limits_provider else None
                ),
                step_limit=self._local_plan_step_limit_provider()
                if self._local_plan_step_limit_provider
                else 128,
                on_step=record_step,
            )
            if execution_state is not None:
                execution_state.ocr_ambiguity = result.ocr_ambiguity
                execution_state.record_local_graph(
                    result.history,
                    reason=result.reason or result.disposition,
                    source="request_plan",
                )
                self._diagnostics.record_event(
                    request_id,
                    "hybrid_checkpoint_created",
                    source="request_plan",
                    segment=execution_state.graph_segments,
                    tool_calls=len(result.history),
                    total_local_tool_calls=execution_state.local_tool_calls_used,
                    remaining_local_tool_calls=execution_state.remaining_local_tool_calls,
                    guide_steps_used=execution_state.guide_steps_used,
                    disposition=result.disposition,
                    reason=result.reason,
                )
        except UserInterruptedPointerMove:
            raise
        except Exception as exc:
            from desktop_agent.application.request_steering import SteeringPending

            if isinstance(exc, SteeringPending):
                if execution_state is not None and exc.history:
                    execution_state.record_local_graph(
                        exc.history, reason="user_steering", source="request_plan"
                    )
                raise
            if execution_state is not None:
                execution_state.record_local_graph(
                    (), reason=f"plan_rejected:{type(exc).__name__}", source="request_plan"
                )
                self._diagnostics.record_event(
                    request_id,
                    "hybrid_checkpoint_created",
                    source="request_plan",
                    segment=execution_state.graph_segments,
                    tool_calls=0,
                    total_local_tool_calls=execution_state.local_tool_calls_used,
                    remaining_local_tool_calls=execution_state.remaining_local_tool_calls,
                    disposition="visual_fallback",
                    reason=f"plan_rejected:{type(exc).__name__}",
                )
            self._diagnostics.record_event(
                request_id,
                "conditional_plan_rejected",
                exception_type=type(exc).__name__,
            )
            return _LocalPlanAttempt(None)
        finally:
            if owned:
                session.close()
            window_tool_session.reset(session_token)
        self._diagnostics.record_event(
            request_id,
            "conditional_plan_finished",
            disposition=result.disposition,
            last_step=result.last_step,
            reason=result.reason,
            duration_ms=round((time.perf_counter() - started) * 1000),
        )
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
            return _LocalPlanAttempt((verified, None))
        if result.disposition != "complete" or not result.last_result:
            if result.last_result and result.last_result.get("input_may_be_partial"):
                return _LocalPlanAttempt(
                    (
                        translate("error.sequence_input_uncertain"),
                        None,
                    )
                )
            return _LocalPlanAttempt(None)

        payload = result.last_result.get("result")
        if not isinstance(payload, dict):
            return _LocalPlanAttempt(None)
        final_step = next(
            (step for step in plan.local_plan.steps if step.step_id == result.last_step),
            None,
        )
        if final_step is None:
            return _LocalPlanAttempt(None)
        if final_step.tool_name != "point_desktop_item":
            return _LocalPlanAttempt(
                (plan.success_message or translate("error.screen_action_stopped"), None),
            )
        origin = payload.get("origin")
        final_position = payload.get("final_position")
        if (
            not isinstance(origin, (list, tuple))
            or len(origin) != 2
            or not isinstance(final_position, (list, tuple))
            or len(final_position) != 2
        ):
            return _LocalPlanAttempt(None)
        item_name = plan.prepared_text or ""
        message = translate("desktop.item_pointed_to", item_name=item_name)
        if payload.get("minimized_window_count", 0):
            message += "\n\n" + translate("desktop.icon_blockers_minimized")
        return _LocalPlanAttempt(
            (message, (tuple(origin), tuple(final_position))),
        )

    def _point_desktop_item(
        self,
        icon: DesktopItemResult,
        *,
        animate: bool,
    ) -> PointDesktopItemResult:
        """Recheck a desktop item, reveal only blockers, then move the pointer to it."""
        point = (icon.screen_position[0] + 20, icon.screen_position[1] + 20)
        minimized: list[tuple[int, int]] = []
        succeeded = False
        try:
            while True:
                hit = self._observer.element_at_point(point)
                if (
                    str(hit.get("name", "")).casefold() == icon.name.casefold()
                    and hit.get("process_id") == icon.process_id
                ):
                    break
                blocker = self._window_manager.minimize_window_covering_point(point)
                if blocker is None or blocker in minimized:
                    raise ActionTargetChanged("target_cannot_be_exposed")
                minimized.append(blocker)
                self._diagnostics.record_event(
                    request_id_context.get() or "unknown",
                    "local_window_minimized",
                    window_handle=blocker[0],
                    process_id=blocker[1],
                )

            rect = tuple(hit.get("rectangle", ()))
            if len(rect) != 4 or rect[2] <= rect[0] or rect[3] <= rect[1]:
                raise ActionTargetChanged("target_rectangle_invalid")
            target_point = ((rect[0] + rect[2]) // 2, (rect[1] + rect[3]) // 2)
            target = ControlTarget(
                target_id="local-target",
                name=icon.name,
                control_type="ListItem",
                automation_id="",
                enabled=True,
                rectangle=rect,
            )

            def validate() -> None:
                current = self._observer.element_at_point(target_point)
                if (
                    str(current.get("name", "")).casefold() != icon.name.casefold()
                    or tuple(current.get("rectangle", ())) != rect
                    or current.get("process_id") != icon.process_id
                ):
                    raise ActionTargetChanged("target_changed_or_covered")

            validate()
            origin = self._pointer.position()
            self._visual_cursor_presenter((origin, target_point), animate)
            self._pointer.move_to(target, animate=animate, validate_after_move=validate)
            succeeded = True
            return PointDesktopItemResult(
                completed=True,
                origin=origin,
                final_position=target_point,
                minimized_window_count=len(minimized),
            )
        finally:
            if minimized and not succeeded:
                self._window_manager.restore_desktop_windows(tuple(minimized))

    def _handle_desktop_request(
        self,
        transcript: str,
        plan: RequestPlan,
        api_key: str,
        model_id: str,
        request_id: str,
        *,
        expected_foreground_identity: tuple[int, int] | None,
        pointer_animation_enabled: bool,
        use_native_cursor: bool,
        screenshot_foreground_retry_count: int = 9,
        execution_state: HybridExecutionState | None = None,
    ) -> tuple[str, tuple[tuple[int, int], tuple[int, int]] | None]:
        """Keep the planned target stable when the user changes foreground windows."""
        session = window_tool_session.get()
        if (
            plan.intent not in {RequestIntent.GUIDE, RequestIntent.CLICK}
            or not plan.target_description
        ):
            return self._handle_request_in_target_window(
                transcript,
                plan,
                api_key,
                model_id,
                request_id,
                expected_foreground_identity=expected_foreground_identity,
                pointer_animation_enabled=pointer_animation_enabled,
                use_native_cursor=use_native_cursor,
                screenshot_foreground_retry_count=screenshot_foreground_retry_count,
                execution_state=execution_state,
            )

        try:
            user_foreground_identity = self._observer.foreground_identity()
        except Exception as exc:
            self._diagnostics.record_event(
                request_id,
                "action_pre_activation_foreground_failed",
                exception_type=type(exc).__name__,
            )
            return "Munshi could not check the active app. No action was performed.", None

        if (
            not plan.application_reference
            and expected_foreground_identity is not None
            and expected_foreground_identity[1] == os.getpid()
        ):
            try:
                if user_foreground_identity[1] == os.getpid():
                    self._window_manager.minimize_own_window(user_foreground_identity)
                    deadline = time.monotonic() + 1.0
                    while time.monotonic() < deadline:
                        user_foreground_identity = self._observer.foreground_identity()
                        if user_foreground_identity[1] != os.getpid():
                            break
                        time.sleep(0.05)
                if user_foreground_identity[1] == os.getpid():
                    raise RuntimeError("No other foreground window became available")
                expected_foreground_identity = user_foreground_identity
                self._diagnostics.record_event(
                    request_id,
                    "action_self_window_minimized",
                    target_window_handle=user_foreground_identity[0],
                    target_process_id=user_foreground_identity[1],
                )
            except Exception as exc:
                self._diagnostics.record_event(
                    request_id,
                    "action_self_window_minimize_failed",
                    exception_type=type(exc).__name__,
                    reason=str(exc)[:300],
                )
                return translate("error.target_app_needed"), None

        target_identity = expected_foreground_identity
        tracked_surface = (
            execution_state.surface_tracker.identity
            if execution_state is not None and execution_state.surface_tracker is not None
            else None
        )
        discover_target = (
            execution_state is not None
            and execution_state.surface_tracker is not None
            and execution_state.surface_tracker.needs_desktop_capture
        )
        focus_restore_identity = [user_foreground_identity]

        def remember_changed_foreground(identity: tuple[int, int]) -> None:
            focus_restore_identity[0] = identity

        initial_capture_delay_seconds = 0.0
        if (
            plan.application_reference
            and plan.launch_app_if_missing
            and tracked_surface is None
            and not discover_target
        ):
            app_resolution_started_at = time.perf_counter()
            self._diagnostics.record_event(
                request_id,
                "application_resolution_started",
                application_reference=plan.application_reference,
            )
            try:
                if plan.intent is RequestIntent.GUIDE:
                    activation = self._window_manager.find_referenced_window(
                        plan.application_reference
                    )
                    if activation is not None:
                        try:
                            window_info = self._window_manager.agent_window_info(
                                activation.identity
                            )
                            if window_info.get("state") in {"minimized", "cloaked", "hidden"}:
                                raise RuntimeError("target_window_requires_activation")
                            self._observer.window_bounds_for_identity(activation.identity)
                        except Exception:
                            recovered = self._activate_using_order(
                                activation.identity,
                                request_id,
                                retry_count=screenshot_foreground_retry_count,
                                animate=pointer_animation_enabled,
                                use_native_cursor=use_native_cursor,
                                visual_fallback=(
                                    lambda: self._visually_activate_task_view_window(
                                        transcript=transcript,
                                        plan=plan,
                                        api_key=api_key,
                                        model_id=model_id,
                                        request_id=request_id,
                                        identity=activation.identity,
                                        animate=pointer_animation_enabled,
                                        use_native_cursor=use_native_cursor,
                                    )
                                ),
                            )
                            if not recovered:
                                return (
                                    "Munshi could not bring the target app forward. No action was performed.",
                                    None,
                                )
                            activation = WindowActivation(
                                identity=activation.identity,
                                candidate_count=activation.candidate_count,
                                activated=True,
                            )
                    if activation is None:
                        activation = self._window_manager.launch_application(
                            plan.application_reference
                        )
                else:
                    activation = self._window_manager.activate_referenced_window(
                        plan.application_reference
                    )
                    if activation is None:
                        activation = self._window_manager.launch_application(
                            plan.application_reference
                        )
            except UserInterruptedPointerMove:
                return (
                    "Munshi stopped because pointer input or Escape interrupted activation.",
                    None,
                )
            except Exception as exc:
                self._diagnostics.record_event(
                    request_id,
                    "action_referenced_application_start_failed",
                    exception_type=type(exc).__name__,
                    failure_code=getattr(exc, "failure_code", "unexpected_error"),
                    duration_ms=round((time.perf_counter() - app_resolution_started_at) * 1000),
                )
                return "Munshi could not open the requested app. No action was performed.", None
            if activation is None:
                self._diagnostics.record_event(
                    request_id,
                    "action_referenced_application_not_found",
                )
                catalog_status = self._window_manager.application_context().get(
                    "application_catalog_status"
                )
                if catalog_status in {"partial", "degraded"}:
                    return (
                        "Munshi's Windows app catalog is incomplete, so it could not safely "
                        "resolve the requested app. No action was performed.",
                        None,
                    )
                return (
                    "Munshi could not find the exact requested app in the installed app catalog. "
                    "No action was performed.",
                    None,
                )
            target_identity = activation.identity
            if activation.launched or activation.activated:
                if session is not None:
                    session.snapshots.clear()
            uia_first = (
                session is not None and not plan.needs_desktop and not plan.teaching_mode
                and self._tool_registry.is_available("find_accessible_control")
                and session.needs_uia_before_pixels(session.register(activation.identity))
            )
            if activation.launched and not uia_first:
                from desktop_agent.application.snapshot_tools import observe_application_launch

                observation = observe_application_launch(
                    self._tool_registry,
                    self._screen_capture,
                    activation.identity,
                    plan.readiness_question,
                    application_name=plan.application_reference,
                    check_interruption=getattr(self._pointer, "check_interruption", None),
                    diagnostics=self._diagnostics,
                    request_id=request_id,
                    limits=self._automation_limits_provider()
                    if self._automation_limits_provider
                    else None,
                    snapshot_session=session,
                )
                if observation is not None:
                    self._diagnostics.record_event(
                        request_id, "application_launch_ui_probe", **observation
                    )
                else:
                    initial_capture_delay_seconds = DEFAULT_SETTLE_WAIT_SECONDS
            elif activation.activated:
                initial_capture_delay_seconds = MIN_SETTLE_WAIT_SECONDS
            self._diagnostics.record_event(
                request_id,
                "application_resolution_completed",
                duration_ms=round((time.perf_counter() - app_resolution_started_at) * 1000),
                launched=activation.launched,
                activated=activation.activated,
                initial_capture_delay_seconds=initial_capture_delay_seconds,
            )
            self._diagnostics.record_event(
                request_id,
                "action_referenced_application_launched"
                if activation.launched
                else (
                    "action_referenced_window_activated"
                    if activation.activated
                    else "action_referenced_window_found_in_background"
                ),
            )
            self._diagnostics.record_event(
                request_id,
                "action_application_activation_details",
                matching_window_count=activation.candidate_count,
                process_id=activation.identity[1],
                launch_method=activation.launch_method
                or ("activated_window" if activation.activated else "background_window"),
            )
        elif (
            expected_foreground_identity is not None
            and user_foreground_identity != expected_foreground_identity
            and expected_foreground_identity != tracked_surface
            and not discover_target
        ):
            try:
                recovered = self._activate_using_order(
                    expected_foreground_identity,
                    request_id,
                    retry_count=screenshot_foreground_retry_count,
                    animate=pointer_animation_enabled,
                    use_native_cursor=use_native_cursor,
                    visual_fallback=(
                        (
                            lambda: self._visually_activate_task_view_window(
                                transcript=transcript,
                                plan=plan,
                                api_key=api_key,
                                model_id=model_id,
                                request_id=request_id,
                                identity=expected_foreground_identity,
                                animate=pointer_animation_enabled,
                                use_native_cursor=use_native_cursor,
                            )
                        )
                        if plan.application_reference
                        else None
                    ),
                )
            except UserInterruptedPointerMove:
                return (
                    "Munshi stopped because pointer input or Escape interrupted activation.",
                    None,
                )
            if not recovered:
                self._diagnostics.record_event(
                    request_id,
                    "action_original_window_unavailable_after_focus_change",
                    expected_process_id=expected_foreground_identity[1],
                )
                return (
                    "The app Munshi was using is no longer available. No action was performed.",
                    None,
                )
            target_identity = expected_foreground_identity
            self._diagnostics.record_event(
                request_id,
                "action_original_window_reactivated_after_focus_change",
                process_id=expected_foreground_identity[1],
            )

        try:
            return self._handle_request_in_target_window(
                transcript,
                plan,
                api_key,
                model_id,
                request_id,
                expected_foreground_identity=target_identity,
                pointer_animation_enabled=pointer_animation_enabled,
                use_native_cursor=use_native_cursor,
                screenshot_foreground_retry_count=screenshot_foreground_retry_count,
                initial_capture_delay_seconds=initial_capture_delay_seconds,
                foreground_change_callback=remember_changed_foreground,
                execution_state=execution_state,
            )
        finally:
            foreground_to_restore = focus_restore_identity[0]
            if (
                foreground_to_restore is not None
                and target_identity is not None
                and foreground_to_restore != target_identity
            ):
                try:
                    foreground_after_action = self._observer.foreground_identity()
                except Exception:
                    foreground_after_action = None
                if foreground_after_action == target_identity:
                    try:
                        restored = self._window_manager.activate_window(foreground_to_restore)
                    except Exception as exc:
                        restored = None
                        self._diagnostics.record_event(
                            request_id,
                            "action_user_foreground_restore_failed",
                            exception_type=type(exc).__name__,
                            failure_code=getattr(exc, "failure_code", "unexpected_error"),
                        )
                    self._diagnostics.record_event(
                        request_id,
                        "action_user_foreground_restored"
                        if restored is not None
                        else "action_user_foreground_restore_unavailable",
                    )
                else:
                    self._diagnostics.record_event(
                        request_id,
                        "action_user_foreground_restore_skipped",
                        reason=(
                            "foreground_changed_during_action"
                            if foreground_after_action is not None
                            else "foreground_unavailable"
                        ),
                    )

    def _handle_request_in_target_window(
        self,
        transcript: str,
        plan: RequestPlan,
        api_key: str,
        model_id: str,
        request_id: str,
        *,
        expected_foreground_identity: tuple[int, int] | None,
        pointer_animation_enabled: bool,
        use_native_cursor: bool,
        screenshot_foreground_retry_count: int = 9,
        initial_capture_delay_seconds: float = 0.0,
        foreground_change_callback: Callable[[tuple[int, int]], None] | None = None,
        execution_state: HybridExecutionState | None = None,
    ) -> tuple[str, tuple[tuple[int, int], tuple[int, int]] | None]:
        """Ground one graph-approved Guide/Click plan and enforce local policy."""
        if plan.intent is RequestIntent.CLARIFY:
            message = plan.message or "I need you to clarify what you want me to do."
            self._diagnostics.record_event(request_id, "request_clarification_requested")
            return message, None
        if plan.intent not in {RequestIntent.GUIDE, RequestIntent.CLICK}:
            return translate("error.no_action"), None
        if not plan.target_description:
            return self._safe_fallback(
                plan,
                translate("error.no_action"),
            ), None

        return self._screenshot_grounder.handle_request(
            transcript=transcript,
            plan=plan,
            api_key=api_key,
            model_id=model_id,
            request_id=request_id,
            expected_foreground_identity=expected_foreground_identity,
            pointer_animation_enabled=pointer_animation_enabled,
            use_native_cursor=use_native_cursor,
            screenshot_foreground_retry_count=screenshot_foreground_retry_count,
            initial_capture_delay_seconds=initial_capture_delay_seconds,
            foreground_change_callback=foreground_change_callback,
            execution_state=execution_state,
        )

    @staticmethod
    def _safe_fallback(plan: RequestPlan, default: str) -> str:
        """Return local policy text instead of model-generated manual instructions."""
        del plan
        return default
