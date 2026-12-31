"""Desktop application composition root."""

import logging
import os
from pathlib import Path
import subprocess
import sys
import time
from threading import Event, Thread

from PySide6.QtCore import QObject, Qt, Signal, Slot
from PySide6.QtWidgets import QApplication

from desktop_agent.application.action_approval_gate import ActionApprovalGate
from desktop_agent.application.audio_input_device_service import AudioInputDeviceService
from desktop_agent.application.desktop_action_service import DesktopActionService
from desktop_agent.application.settings_service import SettingsService
from desktop_agent.application.sound_policy import SoundPolicy
from desktop_agent.application.voice_request_service import VoiceRequestService
from desktop_agent.domain.providers import Provider
from desktop_agent.ui.compact_dialog import AppMessageBox as QMessageBox, configure_dialogs
from desktop_agent.i18n import PRODUCT_NAME, translate
from desktop_agent.infrastructure.json_settings_repository import JsonSettingsRepository
from desktop_agent.infrastructure.langchain_connection_tester import LangChainConnectionTester
from desktop_agent.infrastructure.paths import settings_file_path
from desktop_agent.infrastructure.providers.langchain_action_planner import LangChainActionPlanner
from desktop_agent.infrastructure.providers.openai_transcriber import OpenAITranscriber
from desktop_agent.infrastructure.providers.openrouter_application_selector import (
    OpenRouterApplicationSelector,
)
from desktop_agent.infrastructure.providers.openrouter_transcriber import OpenRouterTranscriber
from desktop_agent.infrastructure.voice_request_diagnostics import LocalVoiceRequestDiagnostics
from desktop_agent.platform.adapter_factory import select_platform_adapter
from desktop_agent.ui.action_approval import ActionApprovalPrompt
from desktop_agent.ui.active_cursor_mascot import CursorMascot
from desktop_agent.ui.companion_message import CompanionMessage
from desktop_agent.ui.input_action_toast import (
    InputActionNotifier,
    InputActionToast,
    format_activation_hint,
)
from desktop_agent.ui.mouse_trail import MouseTrail
from desktop_agent.ui.response_window import ResponseWindow
from desktop_agent.ui.settings_window import SettingsWindow
from desktop_agent.ui.floating_reply import FloatingReply
from desktop_agent.ui.quick_input import QuickInput
from desktop_agent.ui.system_tray import MunshiSystemTray
from desktop_agent.ui.target_highlight import TargetHighlight
from desktop_agent.ui.typography import medium_ui_font
from desktop_agent.ui.voice_request_controller import VoiceRequestController
from desktop_agent.ui.wordmark import application_icon


def _warm_agent_dependencies() -> None:
    """Load optional agent libraries away from the UI thread before the first request."""
    try:
        from langchain_core.tools import tool  # noqa: F401
        from langchain_openai import ChatOpenAI  # noqa: F401
        from langgraph.graph import StateGraph  # noqa: F401
    except Exception:
        logging.getLogger(__name__).exception("Agent dependency warmup failed")


class _VisualCursorDispatcher(QObject):
    """Show action feedback on the Qt thread before the pointer worker continues."""

    route_requested = Signal(object, object)

    def __init__(self, highlight: object | None = None) -> None:
        super().__init__()
        self._highlight = highlight
        self.route_requested.connect(self._show_route)

    def present(
        self,
        route: tuple[tuple[int, int], tuple[int, int]],
        animate: bool,
    ) -> None:
        """Queue status feedback on the UI thread before native pointer movement."""
        del animate
        displayed = Event()
        self.route_requested.emit(route, displayed)
        if not displayed.wait(5.0):
            raise RuntimeError("The visual cursor could not be displayed.")

    @Slot(object, object)
    def _show_route(
        self,
        route: tuple[tuple[int, int], tuple[int, int]],
        displayed: Event,
    ) -> None:
        if self._highlight is not None:
            self._highlight.dismiss()
        del route
        displayed.set()


def main(*, require_elevation: bool = True) -> int:
    """Select platform adapters, compose services, and start the Settings window."""
    adapter = select_platform_adapter()
    if not adapter.supported:
        application = QApplication(sys.argv)
        application.setApplicationName(PRODUCT_NAME)
        QMessageBox.critical(
            None,
            PRODUCT_NAME,
            translate(
                "error.platform_adapter_unavailable",
                platform={"darwin": "macOS", "linux": "Linux"}.get(
                    adapter.platform_id,
                    adapter.platform_id,
                ),
            ),
        )
        return 2

    adapter.enable_process_dpi_awareness()
    if require_elevation and not adapter.ensure_elevated():
        return 0

    os.environ["LANGSMITH_TRACING"] = "false"
    os.environ["LANGCHAIN_TRACING_V2"] = "false"
    Thread(target=_warm_agent_dependencies, name="desktop-agent-warmup", daemon=True).start()

    application = QApplication(sys.argv)
    application.setApplicationName(PRODUCT_NAME)
    application.setWindowIcon(application_icon())
    application.setFont(medium_ui_font(application.font()))
    from desktop_agent.ui.single_instance import SingleInstance

    instance = SingleInstance(settings_file_path().parent, application)
    if not instance.acquire():
        QMessageBox.warning(
            None, PRODUCT_NAME,
            "The previous Munshi instance did not exit. Close it and try again.",
        )
        return 1

    preferences_path = settings_file_path()
    settings_repository = JsonSettingsRepository(preferences_path)
    welcome_marker = preferences_path.with_name("welcome-tour-complete")
    welcome_pending = not welcome_marker.exists()
    from desktop_agent.infrastructure.development_secrets import (
        DevelopmentSecretStore,
        PreviewSecretStore,
        key_preview_mode,
    )

    key_preview = key_preview_mode()
    if key_preview in {"1", "both"}:
        secure_secret_store = secret_store = PreviewSecretStore()
    else:
        secure_secret_store = adapter.create_secret_store()
        secret_store = DevelopmentSecretStore(secure_secret_store)
    settings_service = SettingsService(
        repository=settings_repository,
        secret_store=secure_secret_store,
        connection_tester=LangChainConnectionTester(),
        runtime_secret_store=secret_store,
        preview_required_providers=(Provider.OPENAI, Provider.OPENROUTER) if key_preview == "both" else (),
    )
    settings = settings_service.load()
    from desktop_agent.i18n import install_translation, set_language
    from desktop_agent.ui.motion import set_motion_preference

    set_motion_preference(settings.reduce_motion)
    set_language(settings.language)
    application.setFont(medium_ui_font(application.font()))
    install_translation(application)
    microphone_available = adapter.capabilities.is_available("microphone_capture")
    if welcome_pending:
        from desktop_agent.ui.welcome_tour import show_welcome_tour

        gesture = (
            settings.activation_hotkey
            if microphone_available and adapter.capabilities.is_available("global_hotkey")
            else "disabled"
        )
        if not show_welcome_tour(gesture, settings.approval_mode, settings.appearance):
            instance.release()
            return 0
        try:
            welcome_marker.touch(exist_ok=True)
        except OSError:
            logging.getLogger(__name__).exception("Could not remember completion of the welcome tour")
    audio_device_service = AudioInputDeviceService(adapter.create_audio_device_catalog())
    diagnostics = LocalVoiceRequestDiagnostics(enabled=settings.local_diagnostics_enabled)
    window = SettingsWindow(
        settings_service,
        audio_device_service,
        diagnostics,
        audio_level_worker_factory=(
            adapter.create_audio_level_worker if microphone_available else None
        ),
    )
    window.local_diagnostics_saved.connect(diagnostics.set_enabled)
    window_manager = adapter.create_window_manager()
    application_catalog_monitor = adapter.create_application_catalog_monitor(
        publish_catalog=window_manager.replace_application_catalog,
        parent=application,
    )
    pointer_input = adapter.create_pointer_input(
        movement_duration_provider=lambda: settings_repository.load().cursor_movement_seconds,
        easing_provider=lambda: settings_repository.load().cursor_easing,
    )
    input_toast = InputActionToast(diagnostics, display_mode=settings.toast_monitor_mode)
    window.toast_monitor_mode_saved.connect(input_toast.set_display_mode)
    input_notifier = InputActionNotifier(input_toast)
    text_input = adapter.create_text_input()
    for device, callback in (
        (pointer_input, input_notifier.mouse),
        (text_input, input_notifier.keyboard),
    ):
        set_feedback = getattr(device, "set_action_feedback", None)
        if callable(set_feedback):
            set_feedback(callback)
    cancel_event = Event()
    if hasattr(pointer_input, "check_interruption"):
        pointer_input._cancel_requested = cancel_event.is_set
    cursor_session = adapter.create_cursor_session()
    sound_policy = SoundPolicy(settings_repository.load)
    cursor_session.set_sound_enabled_provider(lambda: sound_policy.enabled("activation"))
    highlight = TargetHighlight(getattr(cursor_session, "_native_to_qt_position", None))
    companion_message = CompanionMessage()
    companion_message.requested.connect(companion_message.show_message)
    set_target_feedback = getattr(pointer_input, "set_target_feedback", None)
    if callable(set_target_feedback):

        def show_target_highlight(rectangle, label):
            settings = settings_repository.load()
            if settings.target_highlight_enabled:
                highlight.requested.emit(
                    rectangle, label if settings.target_highlight_labels else ""
                )

        set_target_feedback(show_target_highlight)
    visual_cursor_dispatcher = _VisualCursorDispatcher(highlight)
    ui_observer = adapter.create_ui_automation(diagnostics)
    task_view_activation = adapter.create_task_view_activation(
        ui_observer,
        pointer_input,
        diagnostics,
        visual_cursor_dispatcher.present,
    )
    set_task_view_feedback = getattr(task_view_activation, "set_action_feedback", None)
    if callable(set_task_view_feedback):
        set_task_view_feedback(input_notifier.keyboard)
    screen_capture = adapter.create_screen_capture()
    configure_capture_indicator = getattr(screen_capture, "set_privacy_indicator_provider", None)
    if callable(configure_capture_indicator):
        configure_capture_indicator(
            lambda: settings_repository.load().show_capture_privacy_indicators
        )
    media_verifier = (
        adapter.create_media_session_verifier()
        if adapter.capabilities.is_available("media_session_verification")
        else None
    )
    from desktop_agent.application.launch_readiness import LaunchReadinessProbe
    from desktop_agent.application.ocr_decisions import OcrDecisionResolver
    from desktop_agent.application.usage_context import request_id_context
    from desktop_agent.infrastructure.mobilenet_readiness import MobileNetReadinessClassifier
    from desktop_agent.infrastructure.providers.openrouter_decisions import OpenRouterDecisions

    def record_decision(event, **details):
        if request_id := request_id_context.get():
            diagnostics.record_event(request_id, event, **details)

    decisions = OpenRouterDecisions(
        secret_store, diagnostics, status_callback=window.decision_model_status.emit
    )
    window.set_decision_model_availability_checker(decisions.refresh_availability)
    planner = LangChainActionPlanner(
        settings_repository,
        diagnostics,
        tool_filter_decisions=decisions,
        running_window_context=window_manager.running_window_context,
        show_companion_tooltip=companion_message.requested.emit,
    )
    desktop_action_handler = DesktopActionService(
        observer=ui_observer,
        planner=planner,
        pointer=pointer_input,
        text_input=text_input,
        screen_capture=screen_capture,
        window_manager=window_manager,
        application_selector=OpenRouterApplicationSelector(
            diagnostics,
            settings_repository.load,
            decisions=decisions,
        ),
        diagnostics=diagnostics,
        visual_cursor_presenter=visual_cursor_dispatcher.present,
        guided_step_limit_provider=lambda: settings_repository.load().guided_step_limit,
        local_plan_execution_limit_provider=lambda: (
            settings_repository.load().local_plan_execution_limit
        ),
        local_plan_step_limit_provider=lambda: settings_repository.load().local_plan_step_limit,
        previous_pointer_context_provider=lambda: (
            settings_repository.load().previous_pointer_context
        ),
        include_previous_visual_state_provider=lambda: (
            settings_repository.load().include_previous_visual_state
        ),
        coordinate_grid_enabled_provider=lambda: settings_repository.load().coordinate_grid_enabled,
        screen_text_first_enabled_provider=lambda: (
            settings_repository.load().screen_text_first_enabled
        ),
        screen_map_text_limit_provider=lambda: settings_repository.load().screen_map_text_limit,
        focused_click_grounding_enabled_provider=lambda: (
            settings_repository.load().focused_click_grounding_enabled
        ),
        activation_order_provider=lambda: settings_repository.load().foreground_activation_order,
        task_view_activation=task_view_activation,
        local_media_verifier=media_verifier,
        media_poll_settings_provider=settings_repository.load,
        automation_limits_provider=lambda: settings_repository.load().automation_limits,
        process_audio_observer=adapter.observe_process_audio,
        capability_report=adapter.capabilities,
        desktop_item_locator=adapter.locate_desktop_item,
        ocr_decisions=OcrDecisionResolver(
            decisions,
            settings_repository.load,
            record_decision,
        ),
        launch_readiness=LaunchReadinessProbe(
            decisions,
            settings_repository.load,
            classifier=MobileNetReadinessClassifier(),
        ),
    )
    from desktop_agent.application.local_model_warmup import warm_local_models
    from desktop_agent.application.local_intent import predict_local_intent

    Thread(
        target=predict_local_intent,
        args=("warmup",),
        name="local-intent-warmup",
        daemon=True,
    ).start()
    window.set_model_warmup_status("loading", "")
    Thread(
        target=warm_local_models,
        args=(settings,),
        kwargs={"on_status": window.model_warmup_status.emit},
        name="local-model-warmup",
        daemon=True,
    ).start()
    from desktop_agent.application.request_steering import SteeringInbox
    from desktop_agent.infrastructure.conversation_store_factory import create_conversation_store

    conversation_history = create_conversation_store()
    steering_inbox = SteeringInbox()
    response_window = ResponseWindow(
        conversation_history,
        appearance_provider=lambda: window.appearance_combo.currentData(),
    )
    response_window.set_local_diagnostics_enabled(settings.local_diagnostics_enabled)
    window.local_diagnostics_saved.connect(response_window.set_local_diagnostics_enabled)

    def set_local_diagnostics_enabled(enabled):
        current = settings_repository.load()
        if current.local_diagnostics_enabled != enabled:
            settings_repository.save(
                current.model_copy(update={"local_diagnostics_enabled": enabled})
            )
        diagnostics.set_enabled(enabled)
        response_window.set_local_diagnostics_enabled(enabled)

    response_window.local_diagnostics_toggle_requested.connect(set_local_diagnostics_enabled)
    from desktop_agent.ui.language_controls import connect_language_controls

    connect_language_controls(window, response_window, settings.language)
    companion_message.set_app_font(response_window.font())
    response_window.set_settings_view(window)
    response_window.set_busy_behavior_provider(lambda: window.busy_message_combo.currentData())
    response_window.set_approval_mode(settings.approval_mode)
    window.approval_mode_saved.connect(response_window.set_approval_mode)

    def select_approval_mode(mode):
        if mode == settings_repository.load().approval_mode:
            return
        if not window.save_approval_mode(mode):
            response_window.show_notice(
                "Could not save permissions", "Check settings storage and try again."
            )

    response_window.approval_mode_selected.connect(select_approval_mode)

    def capture_approval_foreground(title):
        identity = ui_observer.foreground_identity()
        result = {"identity": identity, "focused_control": None}
        if title in {"Type text", "Press keys"} and identity[1] != os.getpid():
            from desktop_agent.platform.windows.ui_automation import focused_uia_control

            control = focused_uia_control()
            runtime_id = control.element_info.runtime_id if control is not None else None
            if runtime_id is None:
                raise RuntimeError("The focused control could not be identified for approval.")
            result["focused_control"] = tuple(runtime_id)
        return result

    def restore_approval_foreground(previous):
        identity = previous["identity"]
        if ui_observer.foreground_identity() != identity:
            if window_manager.activate_window(identity) is None:
                return False
            deadline = time.monotonic() + 1.0
            while ui_observer.foreground_identity() != identity:
                if time.monotonic() >= deadline or cancel_event.is_set():
                    return False
                time.sleep(0.05)
        if previous["focused_control"] is not None:
            from desktop_agent.platform.windows.ui_automation import focused_uia_control

            control = focused_uia_control()
            runtime_id = control.element_info.runtime_id if control is not None else None
            if runtime_id is None or tuple(runtime_id) != previous["focused_control"]:
                return False
        return True

    approval_prompt = ActionApprovalPrompt(
        response_window, capture_approval_foreground,
        sound_enabled_provider=lambda: sound_policy.enabled("permission"),
    )
    approval_gate = ActionApprovalGate(
        lambda: settings_repository.load().approval_mode,
        approval_prompt.ask,
        cancel_event,
        restore_focus=restore_approval_foreground,
        audit=record_decision,
        session_changed=approval_prompt.session_changed.emit,
    )
    def update_session_approval(enabled):
        response_window._session_approval = enabled
        response_window.set_approval_mode(settings_repository.load().approval_mode)

    approval_prompt.session_changed.connect(update_session_approval)
    response_window.approval_mode_selected.connect(lambda _mode: approval_gate.reset_session())
    window.approval_mode_saved.connect(lambda _mode: approval_gate.reset_session())
    for device in (pointer_input, text_input, window_manager, ui_observer, task_view_activation):
        setter = getattr(device, "set_action_approval", None)
        if callable(setter):
            setter(approval_gate.require)
    window.appearance_combo.currentIndexChanged.connect(response_window._apply_appearance)
    QApplication.styleHints().colorSchemeChanged.connect(response_window._apply_appearance)
    response_window.settings_requested.connect(response_window.show_settings)
    window.back_to_app_requested.connect(response_window.show_workspace)
    transcribers = {
        Provider.OPENROUTER: OpenRouterTranscriber(diagnostics, settings_repository.load),
        Provider.OPENAI: OpenAITranscriber(diagnostics, settings_repository.load),
    }
    from desktop_agent.application.conversation_router import ConversationRouter

    conversation_router = ConversationRouter(
        decisions, settings_repository, planner,
        running_windows=window_manager.running_window_context,
    )
    voice_request_service = VoiceRequestService(
        settings_repository=settings_repository,
        secret_store=secret_store,
        transcriber=transcribers[Provider.OPENROUTER],
        transcribers=transcribers,
        diagnostics=diagnostics,
        desktop_action_handler=desktop_action_handler,
        conversation_router=conversation_router,
        cancel_requested=cancel_event.is_set,
        conversation_history=conversation_history,
        steering_inbox=steering_inbox,
    )
    quick_input = QuickInput(response_window)
    floating_reply = FloatingReply(quick_input)
    screen_answer = CompanionMessage()
    pinned_answer = CompanionMessage()
    screen_answer.set_app_font(response_window.font())
    configure_dialogs(response_window, quick_input, companion_message)
    request_controller = VoiceRequestController(
        service=voice_request_service,
        cursor_session=cursor_session,
        response_window=response_window,
        settings_window=window,
        diagnostics=diagnostics,
        pointer_input=pointer_input,
        audio_capture_worker_factory=adapter.create_audio_capture_worker,
        cancel_event=cancel_event,
        steering_inbox=steering_inbox,
        settings_service=settings_service,
        quick_input=quick_input,
    )
    response_window.text_request_submitted.connect(request_controller.handle_text_request)
    response_window.immediate_text_submitted.connect(
        request_controller.handle_immediate_text_request
    )
    response_window.set_busy_guard(lambda: request_controller.is_busy(include_queued=False))
    from desktop_agent.infrastructure.pending_requests import load_pending, save_pending

    from PySide6.QtCore import QTimer

    pending_path = settings_file_path().parent / "pending_requests.sqlite3"
    pending_restored = True
    try:
        load_pending(pending_path, request_controller, response_window)
    except Exception:
        pending_restored = False
        logging.getLogger(__name__).exception("Could not restore pending requests")

    pending_timer = QTimer(application)
    pending_timer.setSingleShot(True)

    def persist_pending():
        if not pending_restored:
            return
        try:
            save_pending(pending_path, request_controller, response_window)
        except Exception:
            logging.getLogger(__name__).exception("Could not save pending requests")

    pending_timer.timeout.connect(persist_pending)
    request_controller.pending_changed.connect(lambda: pending_timer.start(0))
    response_window.request_input.textChanged.connect(lambda: pending_timer.start(0))
    response_window.model_selector_menu.selection_changed.connect(lambda: pending_timer.start(0))

    def save_pending_on_exit():
        try:
            if not pending_restored:
                raise RuntimeError("Pending state could not be restored")
            pending_timer.stop()
            save_pending(pending_path, request_controller, response_window)
            return window.close()
        except Exception:
            logging.getLogger(__name__).exception("Could not save pending requests")
            response_window.show_notice(
                "Could not save pending requests",
                "Munshi could not save your queued messages and drafts. Check access to its data folder.",
            )
            return False

    response_window.set_microphone_available(microphone_available)
    response_window.set_close_guard(save_pending_on_exit)
    hotkey_started = False
    quick_input.text_submitted.connect(lambda text: request_controller.handle_text_request(text, floating=True))
    quick_input.microphone_requested.connect(request_controller.handle_floating_microphone_request)
    quick_input.dictation_send_requested.connect(request_controller.handle_floating_dictation_send)
    application.aboutToQuit.connect(quick_input.close)
    response_window._system_tray = MunshiSystemTray(
        application,
        response_window,
        gesture_provider=lambda: (
            settings_repository.load().activation_hotkey if hotkey_started else "disabled"
        ),
        quick_input=quick_input,
        request_controller=request_controller,
    )

    from desktop_agent.ui.update_controller import UpdateController

    restart_models = False

    def restart_after_model_update():
        nonlocal restart_models
        restart_models = True

    updater = UpdateController.for_installation(
        response_window, preferences_path.parent, settings_repository.load,
        response_window.close_for_exit,
        lambda: request_controller.is_busy(include_queued=False), application.quit,
        restart_after_model_update,
    )
    if updater is not None:
        response_window._title_bar.update_button.clicked.connect(updater.open_dialog)
        response_window._system_tray.update_action.triggered.connect(updater.open_dialog)
        window.auto_download_updates_saved.connect(updater.preference_changed)
        application.aboutToQuit.connect(updater.stop)
        window.set_model_pack_controls(updater)
        if updater.model_plan is not None:
            Thread(target=updater.retry_retired_cleanup, daemon=True,
                   name="munshi-model-cleanup").start()

    def replace_existing_instance():
        if request_controller.is_busy():
            request_controller.handle_cancel_activation()
            QTimer.singleShot(250, replace_existing_instance)
            return
        response_window._system_tray.exit()

    instance.set_shutdown_handler(replace_existing_instance)

    hotkey = None
    if microphone_available and adapter.capabilities.is_available("global_hotkey"):
        hotkey = adapter.create_hotkey_listener(
            gesture_provider=lambda: settings_repository.load().activation_hotkey
        )
        hotkey.activated.connect(request_controller.handle_activation)
        hotkey.cancelled.connect(
            lambda: request_controller.handle_activation() if request_controller.is_busy() else None
        )
        if hasattr(hotkey, "control_pressed"):
            from desktop_agent.ui.voice_region_selector import VoiceRegionSelector

            voice_region_selector = VoiceRegionSelector(pointer_input)
            request_controller.set_voice_region_selector(voice_region_selector)
            hotkey.control_pressed.connect(request_controller.begin_voice_region)
            hotkey.control_released.connect(request_controller.finish_voice_region)
            hotkey.control_chord.connect(voice_region_selector.cancel_gesture)
            hotkey.escape_pressed.connect(voice_region_selector.cancel_draft)
            voice_region_selector.drag_started.connect(hotkey.mark_pointer_gesture)
            application.aboutToQuit.connect(voice_region_selector.cancel)
        try:
            hotkey.start()
            hotkey_started = True
        except Exception:
            logging.getLogger(__name__).exception("Global activation listener could not start")
            QMessageBox.warning(
                window,
                PRODUCT_NAME,
                translate("error.global_hotkey_unavailable"),
            )
    elif not microphone_available:
        window.microphone_status.setText(translate("error.microphone_capture_unavailable"))
    elif settings.activation_hotkey != "disabled":
        window.microphone_status.setText(translate("error.global_hotkey_unavailable"))

    response_window.set_activation_gesture_provider(
        lambda: settings_repository.load().activation_hotkey if hotkey_started else "disabled"
    )
    window.activation_hotkey_saved.connect(response_window.refresh_activation_gesture)
    window.activation_hotkey_saved.connect(quick_input.refresh_activation_gesture)
    if hotkey is not None:
        application.aboutToQuit.connect(hotkey.stop)
    if settings.activation_hotkey == "hold-left-ctrl":
        activation_hint = "Hold left Ctrl to activate Munshi and ask a question"
    elif settings.activation_hotkey == "disabled":
        activation_hint = "Enable an activation gesture in Settings"
    else:
        activation_hint = "Double tap Left Ctrl to activate Munshi and ask a question"
    if not microphone_available or not hotkey_started:
        activation_hint = "Enable the microphone and activation gesture in Settings"
    activation_hint = translate(activation_hint)
    companion = CursorMascot(
        settings.cursor_companion,
        settings.cursor_companion_visibility,
    )
    companion_message._mascot = companion
    configure_dialogs(response_window, quick_input, companion_message, companion)
    companion_message.visibility_changed.connect(companion.set_message_visible)
    mouse_trail = MouseTrail(
        settings.mouse_trail_enabled,
        parent=application,
        coordinate_mapper=getattr(cursor_session, "_native_to_qt_position", None),
    )
    set_movement_feedback = getattr(pointer_input, "set_movement_feedback", None)
    if callable(set_movement_feedback):
        set_movement_feedback(mouse_trail.segment_requested.emit)
    window.mouse_trail_saved.connect(mouse_trail.set_enabled)
    cursor_session.set_cursor_style(settings.active_cursor_style)
    cursor_session.session_active_changed.connect(companion.set_session_active)
    input_notifier.action.connect(companion.handle_input_action, Qt.ConnectionType.QueuedConnection)
    request_controller.interaction_state_changed.connect(companion.set_work_state)
    visual_cursor_dispatcher.route_requested.connect(
        lambda _route, _displayed: companion.set_work_state("acting")
    )

    def update_companion_activity(request_id, payload):
        from desktop_agent.platform.windows.sounds import play_feedback_sound

        active_request_id = request_controller._active_request_id
        companion.handle_activity(request_id, active_request_id, payload)
        if not active_request_id or request_id != active_request_id or not isinstance(payload, dict):
            return
        event = payload.get("event")
        if event == "task_completed":
            if sound_policy.enabled("completed"):
                play_feedback_sound("completed")
        elif event in {
            "task_failed", "llm_call_failed", "llm_retry_scheduled", "request_planning_failed",
            "request_plan_unavailable", "conditional_plan_repair_requested",
            "screenshot_target_planning_failed",
        } or (payload.get("type") in {"model_response", "decision_response"}
              and payload.get("success") is not True):
            if sound_policy.enabled("error"):
                play_feedback_sound("error")

    request_controller.activity_received.connect(update_companion_activity)
    request_controller.companion_activity.connect(update_companion_activity)
    request_controller.clarification_requested.connect(companion_message.show_message)
    request_controller.screen_answer_requested.connect(screen_answer.show_screen_answer)
    request_controller.floating_reply_requested.connect(floating_reply.show_reply)

    def pin_answer(card):
        pinned_answer.set_app_font(response_window.font())
        pinned_answer.show_pinned_answer(card)
        card.dismiss()

    def open_answer_in_chat(card, location):
        if response_window.open_overlay_reply(location) and card is not pinned_answer:
            card.dismiss()

    pinned_answer.pin_requested.connect(pinned_answer.keep_pinned)
    for card in (floating_reply, screen_answer):
        card.pin_requested.connect(lambda source=card: pin_answer(source))
    for card in (floating_reply, screen_answer, pinned_answer):
        card.chat_requested.connect(lambda location, source=card: open_answer_in_chat(source, location))
        application.aboutToQuit.connect(card.close)
    quick_input.text_submitted.connect(floating_reply.dismiss)
    request_controller.microphone_error.connect(companion_message.show_message)

    from desktop_agent.domain.interaction import InteractionState
    from desktop_agent.ui.reply_reader import ReplyReader
    from desktop_agent.ui.reply_speech import ReplySpeech
    from desktop_agent.ui.voice_shortcuts import VoiceShortcuts

    wake = VoiceShortcuts(response_window)
    speech = ReplySpeech(response_window)
    reader = None
    reading_card = None
    current_answer = None

    def read_reply(text, card=None):
        nonlocal reading_card
        if reading_card is not None and reading_card is not card:
            reading_card.set_reading(False)
        reading_card = card
        speech.read(text)
        if card is not None:
            card.set_reading(speech.speaking)

    def on_reading_changed(active):
        if reading_card is not None:
            reading_card.set_reading(active)
        wake.set_reading(active)

    def open_reader(text, anchor):
        nonlocal reader
        if reader is not None:
            reader.close()
        reader = ReplyReader(text, dark=response_window._dark, anchor=anchor)
        reader.finished.connect(clear_reader)
        reader.show()
        reader.raise_()

    def clear_reader(_result):
        nonlocal reader
        reader = None

    def handle_reply_control(command):
        if command in {"quiet", "shush"}:
            speech.stop()
        elif reader is not None:
            reader.reject()
        elif current_answer is not None and current_answer.isVisible():
            current_answer.dismiss()
        elif pinned_answer.isVisible():
            pinned_answer.dismiss()

    def on_reply_received(text):
        nonlocal current_answer
        current_answer = next((card for card in (screen_answer, floating_reply) if card.isVisible() and card._source_message == text.strip()), None)
        if settings_repository.load().voice_read_replies:
            read_reply(text, current_answer)

    def on_wake(audio):
        quick_input.show_input(activate=False)
        request_controller.handle_activation(voice_only=True, floating=True, captured_audio=audio)

    def wake_status(active, unavailable):
        window.set_wake_status(active, unavailable)
        label = translate("Munshi · Listening for Hey Munshi") if active else PRODUCT_NAME
        response_window._system_tray.icon.setToolTip(label)

    def update_voice_state(state):
        idle = state == InteractionState.IDLE.value and not window.microphone_test_is_running()
        wake.set_idle(idle)
        if state in (InteractionState.PREPARING.value, InteractionState.LISTENING.value):
            speech.stop()

    def apply_voice_preferences():
        wake.set_enabled(settings_repository.load().voice_wake_enabled)

    for card in (floating_reply, screen_answer, pinned_answer):
        card.read_requested.connect(lambda text, source=card: read_reply(text, source))
        card.stop_reading_requested.connect(speech.stop)
        card.open_reader_requested.connect(open_reader)
    speech.speaking_changed.connect(on_reading_changed)
    speech.unavailable.connect(lambda: quick_input.show_voice_notice("No system voice is available to read this reply."))
    wake.status_changed.connect(wake_status)
    wake.wake_requested.connect(on_wake)
    wake.reply_control_requested.connect(handle_reply_control)
    request_controller.voice_control_requested.connect(handle_reply_control)
    request_controller.reply_received.connect(on_reply_received)
    request_controller.interaction_state_changed.connect(update_voice_state)
    window.microphone_level_meter.running_changed.connect(
        lambda _active: update_voice_state(request_controller._state.value)
    )
    window.voice_preferences_saved.connect(apply_voice_preferences)
    application.aboutToQuit.connect(speech.stop)
    application.aboutToQuit.connect(wake.close)
    apply_voice_preferences()

    def record_companion_message(message):
        if request_id := request_controller._active_request_id:
            request_controller.activity_received.emit(
                request_id,
                {"type": "companion_message", "text": message},
            )

    companion_message.message_shown.connect(record_companion_message)
    screen_answer.message_shown.connect(record_companion_message)

    def notify_companion_search():
        if request_id := request_id_context.get():
            request_controller.companion_activity.emit(request_id, {"event": "search_started"})

    for source in (screen_capture, desktop_action_handler):
        configure_activity = getattr(source, "set_companion_activity_callback", None)
        if callable(configure_activity):
            configure_activity(notify_companion_search)
    window.active_cursor_style_saved.connect(cursor_session.set_cursor_style)
    window.cursor_companion_saved.connect(companion.set_style)
    window.cursor_companion_visibility_saved.connect(companion.set_visibility)
    window.reduce_motion_saved.connect(set_motion_preference)
    application.aboutToQuit.connect(cursor_session.end_session)
    application.aboutToQuit.connect(companion.close)
    application.aboutToQuit.connect(companion_message.close)
    application.aboutToQuit.connect(mouse_trail.close)
    application.aboutToQuit.connect(input_toast.close)
    application.aboutToQuit.connect(application_catalog_monitor.stop)
    application.aboutToQuit.connect(diagnostics.close)
    application.aboutToQuit.connect(screen_capture.close)
    application_catalog_monitor.start()
    response_window.show_conversations()
    def reveal_startup_controls():
        quick_input.show_input(activate=False)
        companion.start()
        if not welcome_pending:
            input_toast.show_hint(format_activation_hint(activation_hint))

    QTimer.singleShot(0, reveal_startup_controls)
    exit_code = application.exec()
    instance.release()
    if restart_models:
        try:
            subprocess.Popen([sys.executable], cwd=Path(sys.executable).parent,
                             env={**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"})
        except OSError:
            logging.getLogger(__name__).exception("Could not reopen Munshi after model update")
    return exit_code
