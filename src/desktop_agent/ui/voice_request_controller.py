"""Coordinate the activation, bounded audio capture, and voice request workers."""

import logging
from collections.abc import Callable
from concurrent.futures import Future
from dataclasses import replace
from threading import Event, Thread
from time import monotonic
from uuid import uuid4

from PySide6.QtCore import QObject, QSignalBlocker, QThread, QTimer, Signal, Slot

from desktop_agent.application.usage_context import model_overrides_context
from desktop_agent.application.errors import SettingsError, VoiceRequestError, request_error_key
from desktop_agent.application.ports import DesktopPointerInput, VoiceRequestDiagnostics
from desktop_agent.application.voice_request_service import VoiceRequestService
from desktop_agent.domain.interaction import InteractionState
from desktop_agent.domain.speech_endpoint import Endpoint, permits_automatic_send
from desktop_agent.domain.streaming_voice import is_pointer_question, remaining_speech
from desktop_agent.domain.text_limits import MAX_REQUEST_CHARACTERS
from desktop_agent.domain.voice_request import RequestTarget, VoiceAnswer, VoiceRequestProfile
from desktop_agent.i18n import translate
from desktop_agent.ui.request_key_prompt import prompt_for_request_keys
from desktop_agent.ui.response_window import ResponseWindow
from desktop_agent.ui.settings_window import SettingsWindow


class _PrepareWorker(QThread):
    """Check provider credentials and image capability off the UI thread."""

    ready = Signal(object)
    failed = Signal(str)

    def __init__(self, service: VoiceRequestService, model_overrides=None, target: RequestTarget | None = None) -> None:
        super().__init__()
        self._service = service
        self._model_overrides = dict(model_overrides or {})
        self._target = target

    def run(self) -> None:
        token = model_overrides_context.set(self._model_overrides)
        try:
            profile = self._service.prepare()
            if self._target is not None:
                profile = replace(profile, foreground_identity=self._target.foreground_identity, pointer_window=self._target.pointer_window)
            self.ready.emit(profile)
        except VoiceRequestError as exc:
            self.failed.emit(str(exc))
        except Exception as exc:
            self.failed.emit(
                translate(request_error_key(exc))
            )
        finally:
            model_overrides_context.reset(token)


class _ProcessWorker(QThread):
    """Transcribe and answer off the UI thread, then release the audio reference."""

    completed = Signal(object)
    failed = Signal(str)

    def __init__(
        self,
        service: VoiceRequestService,
        profile: VoiceRequestProfile,
        audio_wav: bytes,
        request_id: str,
        live_transcript: str | None = None,
        model_overrides=None,
        streaming_launch=None,
    ) -> None:
        super().__init__()
        self._streaming_launch = streaming_launch
        self._service = service
        self._profile = profile
        self._audio_wav = audio_wav
        self._request_id = request_id
        self._live_transcript = live_transcript
        self._model_overrides = dict(model_overrides or {})

    def run(self) -> None:
        token = model_overrides_context.set(self._model_overrides)
        try:
            kwargs = {"live_transcript": self._live_transcript} if self._live_transcript is not None else {}
            if self._streaming_launch is not None:
                kwargs["streaming_launch"] = self._streaming_launch
            self.completed.emit(self._service.process(self._profile, self._audio_wav, self._request_id, **kwargs))
        except VoiceRequestError as exc:
            self.failed.emit(str(exc))
        except Exception as exc:
            self.failed.emit(translate(request_error_key(exc)))
        finally:
            model_overrides_context.reset(token)
            self._audio_wav = b""


class _ReviewTranscriptionWorker(QThread):
    completed = Signal(str)
    failed = Signal(str)

    def __init__(self, service, profile, audio):
        super().__init__()
        self._service = service
        self._profile = profile
        self._audio = audio

    def run(self):
        try:
            self.completed.emit(self._service.transcribe_for_review(self._profile, self._audio))
        except VoiceRequestError as exc:
            self.failed.emit(str(exc))
        except Exception:
            logging.getLogger(__name__).exception("Could not transcribe dictation draft")
            self.failed.emit("Could not transcribe the recording. Please try again.")
        finally:
            self._audio = b""


class _TextProcessWorker(QThread):
    """Run a direct-text request through the same planner without microphone use."""

    completed = Signal(object)
    failed = Signal(str)
    profile_ready = Signal(object)

    def __init__(
        self,
        service: VoiceRequestService,
        text: str,
        request_id: str,
        target_hint: VoiceRequestProfile | RequestTarget | None = None,
        selection=None,
        model_overrides=None,
    ) -> None:
        super().__init__()
        self._service = service
        self._text = text
        self._request_id = request_id
        self._target_hint = target_hint
        self._selection = selection
        self._model_overrides = dict(model_overrides or {})

    def run(self) -> None:
        token = model_overrides_context.set(self._model_overrides)
        try:
            can_dispatch_local = getattr(type(self._service), "can_dispatch_local_text", None)
            local_text = self._selection is None and callable(can_dispatch_local) and can_dispatch_local(self._service, self._text)
            profile = self._service.prepare(local_text=True) if local_text else self._service.prepare()
            if self._target_hint is not None:
                profile = replace(
                    profile,
                    foreground_identity=self._target_hint.foreground_identity,
                    pointer_window=self._target_hint.pointer_window,
                )
            if self._selection is not None:
                rectangle, window, evidence = self._selection
                profile = replace(profile, selected_region=rectangle, pointer_window=window, selected_evidence=evidence)
            self.profile_ready.emit(profile)
            self.completed.emit(
                self._service.process_text(
                    profile,
                    self._text,
                    self._request_id,
                )
            )
        except VoiceRequestError as exc:
            self.failed.emit(str(exc))
        except Exception as exc:
            self.failed.emit(translate(request_error_key(exc)))
        finally:
            model_overrides_context.reset(token)
            self._text = ""


class VoiceRequestController(QObject):
    """Enforce the interaction lifecycle and reset after no input or any failure."""

    _COOLDOWN_MILLISECONDS = 750
    activity_received = Signal(str, object)
    companion_activity = Signal(str, object)
    clarification_requested = Signal(str)
    screen_answer_requested = Signal(str, object, object)
    floating_reply_requested = Signal(str, object)
    reply_received = Signal(str)
    voice_control_requested = Signal(str)
    microphone_error = Signal(str)
    interaction_state_changed = Signal(str)
    pending_changed = Signal()

    def __init__(
        self,
        *,
        service: VoiceRequestService,
        cursor_session: object,
        response_window: ResponseWindow,
        settings_window: SettingsWindow,
        diagnostics: VoiceRequestDiagnostics,
        pointer_input: DesktopPointerInput,
        audio_capture_worker_factory: Callable[[object], object],
        cancel_event=None,
        steering_inbox=None,
        settings_service=None,
        quick_input=None,
    ) -> None:
        super().__init__()
        self._service = service
        self._settings_service = settings_service
        self._quick_input = quick_input
        self._key_prompt_open = False
        self._floating_text_ids: set[str] = set()
        self._floating_text_running = False
        self._voice_shortcut_from_tray = False
        self._cancel_event = cancel_event
        self._steering_inbox = steering_inbox
        self._cursor_session = cursor_session
        self._response_window = response_window
        self._settings_window = settings_window
        self._diagnostics = diagnostics
        if callable(getattr(type(diagnostics), "request_usage", None)):
            response_window.set_request_usage_provider(diagnostics.request_usage)
        self._pointer_input = pointer_input
        self._audio_capture_worker_factory = audio_capture_worker_factory
        self._state = InteractionState.IDLE
        self._prepare_worker: _PrepareWorker | None = None
        self._capture_worker: object | None = None
        self._live_worker = None
        self._pending_live_audio = None
        self._wake_audio = b""
        self._spoken_request = None
        self._voice_endpoint: Endpoint | None = None
        self._streaming_launch = None
        self._launch_job = None
        self._launch_cancel = Event()
        self._launch_candidate = None
        self._spoken_pointer_captured = False
        self._spoken_pointer_target = None
        self._launch_timer = QTimer(self)
        self._launch_timer.setSingleShot(True)
        self._launch_timer.setInterval(550)
        self._launch_timer.timeout.connect(self._commit_stable_launch)
        self._live_failed = False
        self._capture_detected_speech = True
        self._finishing_recording = False
        self._process_worker: _ProcessWorker | _TextProcessWorker | None = None
        self._active_profile: VoiceRequestProfile | None = None
        self._voice_region_selector = None
        self._selected_region = None
        self._selected_region_window = None
        self._draft_selection = None
        self._queued_selections = {}
        self._queued_models = {}
        self._voice_model_overrides = {}
        self._selecting_draft = False
        self._draft_was_maximized = False
        self._draft_capture_failed = False
        self._active_request_id: str | None = None
        self._queued_text_requests: list[tuple[str, str]] = []
        self._auto_run_queue = False
        self._floating_voice = False
        self._review_voice = False
        self._review_send_pending = False
        self._review_ready = False
        self._review_partial = ""
        self._last_activation_at = 0.0
        self.activity_received.connect(response_window.append_activity)
        if callable(getattr(type(diagnostics), "set_activity_listener", None)):
            diagnostics.set_activity_listener(self.activity_received.emit)
        settings_window.set_close_guard(lambda: self.is_busy(include_queued=False))
        settings_window.text_request_submitted.connect(self.handle_text_request)
        settings_window.text_request_cancelled.connect(self.handle_cancel_text_request)
        response_window.queued_request_deleted.connect(self._delete_queued_request)
        response_window.queued_request_steered.connect(self._steer_queued_request)
        response_window.queued_request_edited.connect(self._edit_queued_request)
        response_window.steer_text_submitted.connect(self._steer_text)
        response_window.stop_requested.connect(self.handle_cancel_activation)
        response_window.microphone_requested.connect(self.handle_microphone_request)
        response_window.finish_recording_requested.connect(self.handle_finish_recording)
        response_window.screen_area_requested.connect(self._select_draft_region)

    def is_busy(self, *, include_queued: bool = True) -> bool:
        """Tell the Settings window whether closing would destroy active work."""
        state_is_busy = self._state in {
            InteractionState.PREPARING,
            InteractionState.LISTENING,
            InteractionState.CANCELLING,
            InteractionState.PROCESSING,
        }
        worker_is_running = any(
            worker is not None and worker.isRunning()
            for worker in (
                self._prepare_worker,
                self._capture_worker,
                self._process_worker,
            )
        )
        return state_is_busy or worker_is_running or (include_queued and bool(self._queued_text_requests))

    @Slot()
    def handle_cancel_activation(self) -> None:
        """Cancel preparation or recording when the cancel gesture is used."""
        if self._state is InteractionState.PREPARING:
            self._auto_run_queue = False
            self._record_diagnostic("cancel_requested", stage="preflight")
            self._state = InteractionState.CANCELLING
            self._sync_request_ui()
        elif self._state is InteractionState.LISTENING:
            self._auto_run_queue = False
            self._record_diagnostic("cancel_requested", stage="microphone")
            if self._cancel_event is not None:
                self._cancel_event.set()
            self._launch_timer.stop()
            self._launch_cancel.set()
            self._state = InteractionState.CANCELLING
            self._sync_request_ui()
            self._response_window.dismiss_voice_capture()
            if self._capture_worker is not None:
                self._capture_worker.cancel()
        elif self._state is InteractionState.PROCESSING and self._cancel_event is not None:
            self._auto_run_queue = False
            self._cancel_event.set()
            self._response_window.clear_approval_card()
            self._state = InteractionState.CANCELLING
            self._sync_request_ui()
            self._record_diagnostic("cancel_requested", stage="processing")
            if self._live_worker is not None:
                self._live_worker.cancel()
        elif self._state is InteractionState.IDLE:
            self.handle_cancel_text_request()

    @Slot()
    def handle_microphone_request(self) -> None:
        """Start voice capture without consuming a paused queued text request."""
        self.handle_activation(voice_only=True)

    @Slot()
    def handle_floating_microphone_request(self) -> None:
        if self._floating_voice:
            self.handle_finish_recording()
        elif self._state is InteractionState.IDLE:
            self.handle_activation(voice_only=True, floating=True)

    @Slot()
    def handle_floating_dictation_send(self) -> None:
        if (
            self._floating_voice
            and self._state is InteractionState.LISTENING
            and self._capture_worker is not None
            and not self._finishing_recording
        ):
            self._review_send_pending = True
            self.handle_finish_recording()

    def set_voice_region_selector(self, selector) -> None:
        self._voice_region_selector = selector
        selector.selected.connect(self._set_voice_region)
        selector.drag_started.connect(self._clear_voice_region)
        selector.completed.connect(self._selection_completed)

    def _select_draft_region(self) -> None:
        if self._draft_selection is not None:
            self._draft_selection = None
            self._response_window.set_screen_area_selected(False)
            return
        if self._voice_region_selector is None or self._selecting_draft:
            return
        self._selecting_draft = True
        self._draft_capture_failed = False
        self._draft_was_maximized = self._response_window.isMaximized()
        self._response_window.showMinimized()
        QTimer.singleShot(200, lambda: self._voice_region_selector.begin(finish_on_release=True))

    def _selection_completed(self) -> None:
        if not self._selecting_draft:
            return
        self._selecting_draft = False
        self._voice_region_selector.cancel()
        if self._draft_was_maximized:
            self._response_window.showMaximized()
        else:
            self._response_window.showNormal()
        self._response_window.raise_()
        self._response_window.activateWindow()
        self._response_window.set_screen_area_selected(self._draft_selection is not None)
        if self._draft_capture_failed:
            self._response_window.show_screen_area_error()

    def _clear_voice_region(self) -> None:
        self._selected_region = None
        self._selected_region_window = None

    def _set_voice_region(self, rectangle) -> None:
        if self._selecting_draft:
            window, evidence = self._service.capture_selection(tuple(rectangle))
            if window is not None and evidence is not None:
                self._draft_selection = (tuple(rectangle), window, evidence)
            else:
                self._draft_capture_failed = True
            return
        if self._state is InteractionState.LISTENING:
            self._selected_region = tuple(rectangle)
            self._selected_region_window = self._service.capture_selection_window(self._selected_region)
            self._record_diagnostic("voice_region_selected", bounds=self._selected_region)

    def begin_voice_region(self) -> None:
        if self._state is InteractionState.LISTENING and not self._finishing_recording and self._voice_region_selector is not None:
            if self._capture_worker is not None:
                self._capture_worker.set_selection_active(True)
            self._voice_region_selector.begin()

    def finish_voice_region(self) -> None:
        if self._voice_region_selector is not None:
            self._voice_region_selector.finish()
        if self._capture_worker is not None:
            self._capture_worker.set_selection_active(False)

    @Slot()
    def handle_finish_recording(self) -> None:
        """Stop listening and process the utterance already captured."""
        if (
            self._state is not InteractionState.LISTENING
            or self._capture_worker is None
            or self._finishing_recording
        ):
            return
        self._finishing_recording = True
        self._launch_timer.stop()
        self._record_diagnostic("recording_finish_requested")
        self._sync_request_ui()
        self._capture_worker.finish()

    @Slot()
    def handle_activation(self, *, voice_only: bool = False, floating: bool = False, captured_audio: bytes = b"") -> None:
        """Start, finish, or cancel a request according to its current state."""
        if self._key_prompt_open:
            return
        if self._state is InteractionState.PREPARING:
            self.handle_cancel_activation()
            return

        if self._state is InteractionState.LISTENING:
            if self._finishing_recording:
                self.handle_cancel_activation()
            else:
                self.handle_finish_recording()
            return

        if self._state is InteractionState.PROCESSING:
            if self._review_voice:
                if not self._floating_voice:
                    self._review_send_pending = True
            else:
                self.handle_cancel_activation()
            return

        if self._review_ready and not voice_only:
            if self._state is InteractionState.COOLDOWN:
                QTimer.singleShot(100, self._submit_review)
                return
            if self._state is InteractionState.IDLE:
                self._review_ready = False
                self._response_window._queue_request()
                return

        if self._state is not InteractionState.IDLE:
            return

        now = monotonic()
        if now - self._last_activation_at < self._COOLDOWN_MILLISECONDS / 1000:
            return

        self._voice_shortcut_from_tray = not voice_only and self._response_window._hidden_to_tray

        if self._cancel_event is not None:
            self._cancel_event.clear()

        if self._queued_text_requests and not voice_only:
            self._last_activation_at = now
            self._run_next_text(floating=self._response_window._hidden_to_tray)
            return

        if self._settings_window.microphone_test_is_running():
            self._show_voice_notice(
                "Microphone test active",
                "Stop the microphone test in Munshi Settings before asking a question.",
                floating=floating,
            )
            return

        allowed, target = self._ensure_request_keys(
            voice=True, floating=floating or self._response_window._hidden_to_tray, keep_bar_open=floating,
        )
        if not allowed:
            return

        try:
            self._active_request_id = self._diagnostics.begin_request()
        except OSError:
            self._show_voice_notice(
                "Could not save diagnostics",
                "Munshi could not create the diagnostics folder. Check access to the app data folder.",
                floating=floating,
            )
            return
        try:
            pointer_x, pointer_y = self._pointer_input.position()
        except OSError:
            self._record_diagnostic("activation_received", pointer_position_available=False)
        else:
            self._record_diagnostic(
                "activation_received",
                pointer_position_available=True,
                pointer_x=pointer_x,
                pointer_y=pointer_y,
            )
        self._last_activation_at = monotonic()
        self._selected_region = None
        self._wake_audio = captured_audio
        self._floating_voice = floating and self._quick_input is not None
        if self._floating_voice:
            self._quick_input.begin_voice_dictation()
        self._state = InteractionState.PREPARING
        self._sync_request_ui()
        self._settings_window.set_text_request_enabled(False)
        if not self._floating_voice:
            self._cursor_session.activate()

        self._voice_model_overrides = self._current_model_overrides()
        worker = _PrepareWorker(self._service, self._voice_model_overrides, target)
        self._prepare_worker = worker
        worker.ready.connect(self._on_request_prepared)
        worker.failed.connect(self._on_request_failed)
        worker.finished.connect(lambda current=worker: self._release_prepare_worker(current))
        worker.finished.connect(worker.deleteLater)
        worker.start()

    @Slot(str)
    def handle_text_request(self, text: str, *, floating: bool = False) -> None:
        """Start typed requests immediately, or queue them while another task runs."""
        self._review_ready = False
        request_text = text
        if not request_text.strip():
            return
        if len(request_text) > MAX_REQUEST_CHARACTERS:
            self._response_window.show_notice(
                "Message too long", translate("Enter {count:,} characters or fewer.", count=MAX_REQUEST_CHARACTERS)
            )
            return
        item_id = uuid4().hex
        self._queued_text_requests.append((item_id, request_text))
        if floating:
            self._floating_text_ids.add(item_id)
        self._queued_models[item_id] = self._current_model_overrides()
        if self._draft_selection is not None:
            self._queued_selections[item_id] = self._draft_selection
            self._draft_selection = None
            self._response_window.set_screen_area_selected(False)
        self._auto_run_queue = True
        self._sync_request_ui()
        if self._state is InteractionState.IDLE:
            self._run_next_text(floating=floating)

    def _ensure_request_keys(
        self, *, voice: bool, floating: bool, keep_bar_open: bool = False,
    ) -> tuple[bool, RequestTarget | None]:
        if self._key_prompt_open:
            return False, None
        if self._settings_service is None:
            return True, None
        try:
            missing = self._settings_service.missing_request_keys(voice=voice)
        except SettingsError:
            self._show_voice_notice(
                "API keys", translate("Secure credential storage is unavailable."), floating=keep_bar_open,
            )
            return False, None
        if not missing:
            return True, None
        target = self._service.capture_request_target()
        self._key_prompt_open = True
        try:
            accepted = prompt_for_request_keys(
                self._response_window, self._settings_service, missing, voice=voice, floating=floating,
                quick_input=self._quick_input, keep_bar_open=keep_bar_open,
            )
        finally:
            self._key_prompt_open = False
        return accepted, target

    def _run_next_text(self, target_hint=None, *, floating: bool = False) -> None:
        if not self._queued_text_requests or self._key_prompt_open:
            return
        first_id, first_text = self._queued_text_requests[0]
        can_dispatch_local = getattr(type(self._service), "can_dispatch_local_text", None)
        if (
            first_id not in self._queued_selections
            and callable(can_dispatch_local)
            and can_dispatch_local(self._service, first_text)
        ):
            allowed, setup_target = True, self._service.capture_request_target()
        else:
            allowed, setup_target = self._ensure_request_keys(
                voice=False, floating=floating or first_id in self._floating_text_ids,
            )
        if not allowed:
            self._auto_run_queue = False
            self._sync_request_ui()
            return
        if not self._queued_text_requests or self._state is not InteractionState.IDLE:
            return
        if self._cancel_event is not None:
            self._cancel_event.clear()
        item = self._queued_text_requests.pop(0)
        request_id, text = item
        self._floating_text_running = request_id in self._floating_text_ids
        self._auto_run_queue = True
        self._sync_request_ui()
        if self._start_text_request(
            text, target_hint or setup_target, self._queued_selections.get(request_id), self._queued_models.get(request_id),
        ):
            self._queued_selections.pop(request_id, None)
            self._queued_models.pop(request_id, None)
            self._floating_text_ids.discard(request_id)
        else:
            self._floating_text_running = False
            self._queued_text_requests.insert(0, item)
            self._auto_run_queue = False
            self._sync_request_ui()

    @Slot(str)
    def handle_immediate_text_request(self, text: str) -> None:
        self.handle_text_request(text)

    @Slot()
    def handle_cancel_text_request(self) -> None:
        """Discard a queued request before it reaches the model or desktop planner."""
        if not self._queued_text_requests:
            return
        request_id, _ = self._queued_text_requests.pop(0)
        self._floating_text_ids.discard(request_id)
        self._queued_selections.pop(request_id, None)
        self._queued_models.pop(request_id, None)
        self._sync_request_ui()

    def _sync_request_ui(self) -> None:
        self.pending_changed.emit()
        self.interaction_state_changed.emit(self._state.value)
        first = self._queued_text_requests[0][1] if self._queued_text_requests else None
        self._settings_window.set_text_request_queued(first is not None, first)
        self._response_window.set_pending_requests(self._queued_text_requests)
        self._response_window.set_task_active(
            self._state
            in {
                InteractionState.PREPARING,
                InteractionState.LISTENING,
                InteractionState.PROCESSING,
                InteractionState.CANCELLING,
            } and not (self._review_voice and self._state is InteractionState.PROCESSING),
            self._state is InteractionState.CANCELLING,
            recording=not self._floating_voice and self._state is InteractionState.LISTENING,
            finishing_recording=not self._floating_voice and (
                self._finishing_recording or (self._review_voice and self._state is InteractionState.PROCESSING)
            ),
        )
        if self._quick_input is not None:
            self._quick_input.set_text_pending(
                self._floating_text_running or (self._auto_run_queue and bool(self._floating_text_ids))
            )
            self._quick_input.set_voice_state(
                active=self._floating_voice,
                recording=self._floating_voice and (
                    self._state is InteractionState.LISTENING and not self._finishing_recording
                ),
                transcribing=self._floating_voice and (self._finishing_recording or self._state is InteractionState.PROCESSING),
            )

    def _delete_queued_request(self, request_id: str) -> None:
        self._floating_text_ids.discard(request_id)
        self._queued_selections.pop(request_id, None)
        self._queued_models.pop(request_id, None)
        self._queued_text_requests = [
            item for item in self._queued_text_requests if item[0] != request_id
        ]
        self._sync_request_ui()

    def _edit_queued_request(self, request_id: str, text: str) -> None:
        self._queued_text_requests = [
            (key, text if key == request_id else value) for key, value in self._queued_text_requests
        ]
        self._sync_request_ui()

    def _steer_text(self, text: str) -> None:
        if self._steering_inbox is not None and self._state in {
            InteractionState.PREPARING,
            InteractionState.LISTENING,
            InteractionState.PROCESSING,
        }:
            self._steering_inbox.put(text)
            self._record_diagnostic("user_steering_received", character_count=len(text))
        else:
            self.handle_text_request(text)

    def _steer_queued_request(self, request_id: str) -> None:
        if request_id in self._queued_selections:
            self._response_window.show_selected_area_queue_notice()
            return
        selected = next(
            (item for item in self._queued_text_requests if item[0] == request_id), None
        )
        if selected is not None and self._state in {
            InteractionState.PREPARING,
            InteractionState.LISTENING,
            InteractionState.PROCESSING,
        }:
            self._steer_text(selected[1])
            self._delete_queued_request(request_id)

    def _remember_profile(self, profile: VoiceRequestProfile) -> None:
        self._active_profile = profile

    def _current_model_overrides(self):
        accessor = getattr(type(self._response_window), "model_overrides", None)
        return dict(accessor(self._response_window)) if callable(accessor) else {}

    def _start_text_request(self, request_text: str, target_hint=None, selection=None, model_overrides=None) -> bool:
        """Start the same request graph from a saved transcript, without audio capture."""
        try:
            request_id = self._diagnostics.begin_request()
        except OSError:
            self._response_window.show_notice(
                "Could not save diagnostics",
                "Munshi could not create the diagnostics folder. Check access to the app data folder.",
            )
            return False

        self._active_request_id = request_id
        self._response_window.begin_activity(request_id, request_text)
        self._state = InteractionState.PROCESSING
        self._sync_request_ui()
        self._settings_window.set_text_request_enabled(False)
        self._record_diagnostic("text_request_submitted", character_count=len(request_text))
        self._cursor_session.activate()
        worker = _TextProcessWorker(self._service, request_text, request_id, target_hint, selection, model_overrides)
        self._process_worker = worker
        worker.profile_ready.connect(self._remember_profile)
        worker.completed.connect(self._on_request_completed)
        worker.failed.connect(self._on_request_failed)
        worker.finished.connect(lambda current=worker: self._release_process_worker(current))
        worker.finished.connect(self._settings_window.refresh_token_usage)
        worker.finished.connect(worker.deleteLater)
        worker.start()
        return True

    def _on_request_prepared(self, profile: VoiceRequestProfile) -> None:
        if self._state is InteractionState.CANCELLING:
            self._record_diagnostic("request_cancelled", stage="preflight")
            diagnostic_path = self._current_diagnostics_directory()
            self._show_voice_notice(
                "Request cancelled",
                "The microphone did not open. Use your activation gesture to try again.",
                diagnostic_path,
            )
            self._finish_cycle()
            return
        if self._state is not InteractionState.PREPARING:
            return
        self._review_voice = self._floating_voice or (
            self._response_window.isVisible()
            and not self._response_window.isMinimized()
            and not self._response_window._hidden_to_tray
        )
        self._review_send_pending = False
        self._review_ready = False
        self._review_partial = ""
        self._state = InteractionState.LISTENING
        self._record_diagnostic(
            "provider_preflight_completed",
            provider=profile.provider.value,
            model_id=profile.model_id,
            microphone=(
                profile.audio_input_device.display_name
                if profile.audio_input_device is not None
                else "Windows default"
            ),
        )
        wake_audio, self._wake_audio = self._wake_audio, b""
        if wake_audio:
            self._active_profile = profile
            self._live_worker = None
            self._live_failed = False
            self._finishing_recording = False
            self._on_audio_captured(wake_audio)
            return
        worker = self._audio_capture_worker_factory(profile.audio_input_device)
        live_factory = getattr(type(self._service), "create_live_transcription_worker", None)
        try:
            live = live_factory(self._service, profile) if callable(live_factory) else None
        except VoiceRequestError as exc:
            self._on_request_failed(str(exc))
            return
        self._live_worker = live
        self._live_failed = False
        self._capture_detected_speech = True
        self._pending_live_audio = None
        if live is not None:
            live.partial.connect(self._on_live_partial)
            live.progress.connect(self._on_live_progress)
            live.completed.connect(self._on_live_completed)
            live.failed.connect(self._on_live_failed)
            live.usage.connect(self._on_live_usage)
            live.finished.connect(lambda current=live, request_id=self._active_request_id, current_profile=profile: self._release_live_worker(current, request_id, current_profile))
            live.finished.connect(live.deleteLater)
            worker.audio_chunk.connect(live.push_audio)
            worker.set_live_transcription(True)
            live.start()
        if callable(getattr(worker, "set_manual_finish", None)):
            worker.set_manual_finish(False)
        self._capture_worker = worker
        self._finishing_recording = False
        self._sync_request_ui()
        worker.ready.connect(self._on_microphone_ready)
        if hasattr(worker, "level_changed"):
            worker.level_changed.connect(self._response_window.set_voice_level)
        worker.captured.connect(self._on_audio_captured)
        worker.no_speech.connect(self._on_no_speech)
        worker.cancelled.connect(self._on_recording_cancelled)
        worker.failed.connect(self._on_microphone_failed)
        worker.finished.connect(lambda current=worker: self._release_capture_worker(current))
        worker.finished.connect(worker.deleteLater)
        self._active_profile = profile
        worker.start()

    def _on_microphone_failed(self, message: str) -> None:
        if self._state is InteractionState.CANCELLING:
            self._on_request_failed(message)
            return
        self._record_diagnostic("microphone_open_failed", message=message)
        self._record_diagnostic("request_failed", message=message)
        if self._floating_voice:
            self._quick_input.show_voice_notice(message)
            self._finish_cycle()
            return
        self._response_window.dismiss_voice_capture()
        with QSignalBlocker(self._settings_window.microphone_combo):
            self._settings_window._refresh_microphone_devices()
        combo = self._settings_window.microphone_combo
        devices = [
            (combo.itemText(i), combo.itemData(i))
            for i in range(combo.count())
            if combo.itemData(i) is None or isinstance(combo.itemData(i), int)
        ]
        self._response_window.show_microphone_error(message, devices, combo.currentData(), self._select_microphone)
        if getattr(self, "_voice_shortcut_from_tray", False):
            self.microphone_error.emit(message)
        self._finish_cycle()

    def _select_microphone(self, device_index) -> None:
        settings = self._settings_window
        device = settings._audio_input_devices.get(device_index) if device_index is not None else None
        if device_index is not None and device is None:
            return
        try:
            current = settings._service.load()
            updated = current.model_copy(update={
                "microphone_device_index": device.index if device else None,
                "microphone_device_name": device.name if device else None,
                "microphone_host_api": device.host_api if device else None,
            })
            settings._service.save(updated)
            settings._settings = updated
            with QSignalBlocker(settings.microphone_combo):
                settings.microphone_combo.setCurrentIndex(settings.microphone_combo.findData(device_index))
            settings._update_microphone_status()
        except Exception:
            self._response_window.show_notice("Microphone", "Could not save the microphone selection.")

    def _on_microphone_ready(self) -> None:
        if self._state is InteractionState.LISTENING:
            self._record_diagnostic("microphone_opened")
            if self._floating_voice:
                return
            visible = self._response_window.show_voice_capture()
            self._record_diagnostic("composer_waveform_shown" if visible else "composer_waveform_hidden")

    def _on_audio_captured(self, audio_wav: bytes) -> None:
        if self._state is InteractionState.CANCELLING:
            self._on_recording_cancelled()
            return
        if self._state is not InteractionState.LISTENING:
            return
        self._capture_detected_speech = getattr(self._capture_worker, "speech_detected", True) is not False
        if self._voice_region_selector is not None:
            self._voice_region_selector.finish()
            self._voice_region_selector.cancel()
        profile = self._active_profile
        if profile is None:
            self._finish_cycle()
            return
        if self._selected_region is not None:
            profile = replace(profile, selected_region=self._selected_region, pointer_window=self._selected_region_window)
        elif self._spoken_pointer_captured:
            profile = replace(profile, pointer_window=self._spoken_pointer_target)
        stopped_manually = self._finishing_recording
        endpoint = getattr(self._capture_worker, "endpoint", None)
        self._voice_endpoint = endpoint if not stopped_manually and isinstance(endpoint, Endpoint) else None
        if self._voice_endpoint is not None:
            self._record_diagnostic("voice_endpoint", outcome=self._voice_endpoint.value)
        if self._voice_endpoint is not None and not self._review_voice:
            self._review_voice = True
            if self._quick_input is not None:
                self._floating_voice = True
                self._quick_input.begin_voice_dictation()
            else:
                self._response_window.request_input.begin_dictation()
        self._launch_timer.stop()
        self._state = InteractionState.PROCESSING
        self._response_window.dismiss_voice_capture()
        self._finishing_recording = False
        self._sync_request_ui()
        self._record_diagnostic("audio_capture_completed", byte_count=len(audio_wav))
        request_id = self._active_request_id
        if request_id is None:
            self._finish_cycle()
            return
        try:
            self._diagnostics.queue_audio_recording(request_id, audio_wav)
        except (OSError, ValueError, RuntimeError):
            logging.getLogger(__name__).warning("Could not queue audio diagnostics")
        if self._review_voice:
            editor = self._dictation_editor()
            send_from_bar = self._floating_voice and self._review_send_pending
            if send_from_bar or (
                not stopped_manually and self._voice_endpoint is not Endpoint.REVIEW and editor.can_send_dictation()
            ):
                self._spoken_request = (profile, audio_wav, request_id)
        elif self._capture_detected_speech:
            self._response_window.begin_activity(request_id, audio_wav=audio_wav)
        live = self._live_worker
        if live is not None and live.isRunning() and not self._live_failed:
            if self._review_voice and not getattr(live, "has_connection", True):
                self._record_diagnostic("live_transcription_still_connecting_at_stop")
                self._live_worker = None
                live.cancel()
            else:
                self._pending_live_audio = (profile, audio_wav, request_id)
                live.finish()
                return
        if self._review_voice:
            self._start_review_transcription(profile, audio_wav)
            return
        if live is not None:
            self._live_failed = True
        if not self._capture_detected_speech:
            if self._live_failed:
                self._response_window._in_app_toast.show_message(
                    translate("Live transcription unavailable. Check your connection and try again."),
                    dark=self._response_window._dark,
                )
            self._on_no_speech()
            return
        if self._live_failed:
            self._response_window._in_app_toast.show_message(
                translate("Live transcription unavailable. Using the recorded-audio model."),
                dark=self._response_window._dark,
            )
        self._start_voice_processing(profile, audio_wav, request_id)

    def _dictation_editor(self):
        return self._quick_input.editor if self._floating_voice else self._response_window.request_input

    def _start_review_transcription(self, profile, audio_wav):
        self._pending_live_audio = None
        self._record_diagnostic("draft_transcription_started")
        worker = _ReviewTranscriptionWorker(self._service, profile, audio_wav)
        self._process_worker = worker
        worker.completed.connect(self._finish_voice_review)
        worker.failed.connect(self._review_transcription_failed)
        worker.finished.connect(lambda current=worker: self._release_process_worker(current))
        worker.finished.connect(worker.deleteLater)
        worker.start()

    @Slot(str)
    def _review_transcription_failed(self, message):
        self._record_diagnostic("draft_transcription_failed")
        self._spoken_request = None
        self._review_send_pending = False
        floating = self._floating_voice
        self._finish_voice_review(self._review_partial)
        if floating:
            self._quick_input.show_voice_notice(message)
        else:
            self._response_window._in_app_toast.show_message(
                translate(message), dark=self._response_window._dark
            )

    @Slot(str)
    def _finish_voice_review(self, text):
        if self._state is InteractionState.CANCELLING:
            self._show_processing_cancelled()
            return
        self._pending_live_audio = None
        finalized = text.strip()
        text = finalized or self._review_partial.strip()
        if self._handle_voice_control(text):
            self._finish_cycle()
            return
        if not text:
            self._review_voice = False
            self._on_no_speech()
            return
        self._record_diagnostic("draft_transcription_completed", character_count=len(text))
        request, self._spoken_request = self._spoken_request, None
        if request is not None and is_pointer_question(text) and not self._spoken_pointer_captured:
            profile, audio, request_id = request
            capture = getattr(type(self._service), "capture_spoken_pointer_target", None)
            if profile.selected_region is None and callable(capture):
                request = replace(profile, pointer_window=capture(self._service)), audio, request_id
        if request is not None:
            if self._floating_voice and self._review_send_pending:
                self._quick_input.finish_voice_transcript(text)
                text = self._quick_input.editor.toPlainText().strip()
                if text:
                    self._send_spoken_request(*request, text, requested=True)
                    return
            elif self._dictation_editor().can_send_dictation() and permits_automatic_send(
                self._voice_endpoint, finalized, self._review_partial,
            ):
                self._send_spoken_request(*request, text)
                return
        if self._floating_voice:
            self._quick_input.finish_voice_transcript(text)
            if self._voice_endpoint is not None:
                self._quick_input.show_input(activate=False)
        else:
            self._response_window.finish_voice_transcript(text)
            if self._voice_endpoint is not None and not self._response_window.isVisible():
                self._response_window.restore_from_tray()
            self._review_ready = True
        if self._streaming_launch is not None and self._active_profile is not None and self._active_request_id:
            prefix, _result = self._streaming_launch
            editor = self._dictation_editor()
            draft = editor.toPlainText()
            remainder = remaining_speech(draft, prefix)
            if remainder is not None:
                editor.setPlainText(remainder)
            self._send_spoken_request(
                self._active_profile, b"", self._active_request_id, prefix,
            )
            return
        send = self._review_send_pending
        self._review_voice = False
        self._review_send_pending = False
        self._finish_cycle()
        if send:
            # Wait for the cooldown to finish before invoking the normal composer path.
            QTimer.singleShot(self._COOLDOWN_MILLISECONDS + 100, self._submit_review)

    def _send_spoken_request(self, profile, audio_wav, request_id, transcript, *, requested=False):
        editor = self._dictation_editor()
        if requested:
            editor.clear()
        else:
            editor.end_dictation(keep=False)
        self._review_voice = False
        self._review_send_pending = False
        if self._floating_voice:
            self._floating_voice = False
            self._floating_text_running = True
            self._cursor_session.activate()
        self._response_window.begin_activity(request_id, audio_wav=audio_wav or None)
        self._response_window.update_live_voice_transcript(request_id, transcript)
        self._record_diagnostic("voice_sent_from_floating_bar" if requested else "voice_sent_after_pause")
        self._sync_request_ui()
        self._start_voice_processing(profile, audio_wav, request_id, transcript)

    def _handle_voice_control(self, transcript: str) -> bool:
        command = transcript.strip().rstrip(".!?").casefold()
        if command == "stop listening":
            return True
        if command in {"quiet", "shush", "done reading", "hide the output"}:
            self.voice_control_requested.emit(command)
            return True
        return False

    def _submit_review(self):
        if self._review_ready and self._state is InteractionState.IDLE:
            self._review_ready = False
            self._response_window._queue_request()
        elif self._review_ready and self._state is InteractionState.COOLDOWN:
            QTimer.singleShot(100, self._submit_review)

    def _start_voice_processing(self, profile, audio_wav, request_id, live_transcript=None) -> None:
        self._pending_live_audio = None
        kwargs = {"streaming_launch": self._streaming_launch} if self._streaming_launch is not None else {}
        worker = _ProcessWorker(
            self._service, profile, audio_wav, request_id, live_transcript, self._voice_model_overrides, **kwargs,
        )
        self._process_worker = worker
        worker.completed.connect(self._on_request_completed)
        worker.failed.connect(self._on_request_failed)
        worker.finished.connect(lambda current=worker: self._release_process_worker(current))
        worker.finished.connect(self._settings_window.refresh_token_usage)
        worker.finished.connect(worker.deleteLater)
        worker.start()

    @Slot(str)
    def _on_live_progress(self, event: str) -> None:
        if self.sender() is self._live_worker:
            self._record_diagnostic(event)

    @Slot(str)
    def _on_live_partial(self, text: str) -> None:
        if self.sender() is not self._live_worker or not text.strip():
            return
        self._review_partial = text
        if self._capture_worker is not None and self._state is InteractionState.LISTENING:
            update_endpoint = getattr(self._capture_worker, "set_live_transcript", None)
            if callable(update_endpoint):
                update_endpoint(text)
        if self._floating_voice and self._state in (InteractionState.LISTENING, InteractionState.PROCESSING):
            self._quick_input.set_voice_transcript(text)
        elif self._review_voice or self._state is InteractionState.LISTENING:
            self._response_window.set_voice_transcript(text)
        elif not self._review_voice and self._active_request_id and self._state is InteractionState.PROCESSING:
            self._response_window.update_live_voice_transcript(self._active_request_id, text)
        if self._state is InteractionState.LISTENING and not self._finishing_recording:
            if not self._spoken_pointer_captured and is_pointer_question(text):
                capture = getattr(type(self._service), "capture_spoken_pointer_target", None)
                if callable(capture):
                    self._spoken_pointer_captured = True
                    self._spoken_pointer_target = capture(self._service)
            self._consider_streaming_launch(text)

    def _consider_streaming_launch(self, text: str) -> None:
        self._launch_timer.stop()
        self._launch_candidate = None
        capture = self._capture_worker
        if capture is None:
            return
        if self._streaming_launch is not None or self._selected_region is not None:
            return
        if self._review_voice and not self._dictation_editor().can_send_dictation():
            return
        resolve = getattr(type(self._service), "resolve_streaming_launch", None)
        if callable(resolve) and (candidate := resolve(self._service, text)) is not None:
            self._launch_candidate = candidate
            if candidate[2]:
                self._commit_streaming_launch()
            else:
                self._launch_timer.start()

    def _commit_stable_launch(self) -> None:
        if self._state is not InteractionState.LISTENING or self._finishing_recording:
            return
        if getattr(self._capture_worker, "speech_active", False) is True:
            self._launch_timer.start()
            return
        self._commit_streaming_launch()

    def _commit_streaming_launch(self) -> None:
        if (
            self._state is not InteractionState.LISTENING or self._finishing_recording
            or self._selected_region is not None or self._streaming_launch is not None
            or self._launch_candidate is None or self._active_profile is None or not self._active_request_id
            or (self._review_voice and not self._dictation_editor().can_send_dictation())
        ):
            return
        prefix, command, _has_continuation = self._launch_candidate
        profile, request_id = self._active_profile, self._active_request_id
        result = Future()
        self._streaming_launch = (prefix, result)
        self._launch_job = result
        self._launch_cancel = request_cancel = Event()
        self._response_window.begin_activity(request_id)

        def execute() -> None:
            try:
                def cancelled():
                    return request_cancel.is_set() or bool(self._cancel_event and self._cancel_event.is_set())

                result.set_result(self._service.start_streaming_launch(profile, request_id, command, cancelled))
            except Exception as exc:
                result.set_exception(exc)

        Thread(target=execute, name="munshi-streaming-launch", daemon=True).start()

    @Slot(object)
    def _on_live_usage(self, usage) -> None:
        if self.sender() is not self._live_worker or not self._active_request_id or not isinstance(usage, dict):
            return
        profile = self._active_profile
        if profile is None:
            return
        provider = profile.transcription_provider or profile.provider
        try:
            self._diagnostics.record_usage(self._active_request_id, "transcription", profile.transcription_model, usage, provider=provider.value)
        except OSError:
            logging.getLogger(__name__).warning("Could not record live transcription usage")

    @Slot(str)
    def _on_live_completed(self, text: str) -> None:
        if self.sender() is not self._live_worker:
            return
        if self._state is InteractionState.CANCELLING:
            self._pending_live_audio = None
            self._show_processing_cancelled()
        elif self._pending_live_audio is not None:
            profile, audio_wav, request_id = self._pending_live_audio
            if not self._review_voice and self._handle_voice_control(text):
                self._response_window.discard_live_voice(request_id)
                self._finish_cycle()
                return
            if self._review_voice:
                if text.strip() or not self._capture_detected_speech:
                    self._finish_voice_review(text)
                else:
                    self._start_review_transcription(profile, audio_wav)
                return
            if not text.strip() and not self._capture_detected_speech:
                self._pending_live_audio = None
                self._on_no_speech()
                return
            if text.strip():
                if not self._capture_detected_speech:
                    self._response_window.begin_activity(request_id, audio_wav=audio_wav)
                self._response_window.update_live_voice_transcript(request_id, text)
            self._start_voice_processing(profile, audio_wav, request_id, text if text.strip() else None)

    @Slot(str)
    def _on_live_failed(self, message: str) -> None:
        if self.sender() is not self._live_worker:
            return
        self._live_failed = True
        self._record_diagnostic("realtime_transcription_fallback")
        if self._state is InteractionState.CANCELLING:
            self._pending_live_audio = None
            self._show_processing_cancelled()
        elif self._pending_live_audio is not None:
            profile, audio_wav, request_id = self._pending_live_audio
            if self._review_voice:
                self._start_review_transcription(profile, audio_wav)
                return
            if not self._capture_detected_speech:
                self._pending_live_audio = None
                self._response_window._in_app_toast.show_message(
                    translate("Live transcription unavailable. Check your connection and try again."),
                    dark=self._response_window._dark,
                )
                self._on_no_speech()
                return
            self._response_window._in_app_toast.show_message(translate(message), dark=self._response_window._dark)
            self._start_voice_processing(profile, audio_wav, request_id)

    def _release_live_worker(self, worker, request_id, profile) -> None:
        if request_id and not worker.reported_usage:
            provider = profile.transcription_provider or profile.provider
            try:
                self._diagnostics.record_usage(request_id, "transcription", profile.transcription_model, {}, provider=provider.value)
            except OSError:
                logging.getLogger(__name__).warning("Could not record live transcription usage")
        if self._live_worker is not worker:
            return
        self._live_worker = None
        if self._pending_live_audio is not None and self._state is InteractionState.CANCELLING:
            self._pending_live_audio = None
            self._show_processing_cancelled()

    def _on_request_completed(self, answer: VoiceAnswer) -> None:
        if self._state is InteractionState.CANCELLING or (
            self._state is InteractionState.PROCESSING
            and self._cancel_event is not None
            and self._cancel_event.is_set()
        ):
            self._show_processing_cancelled()
            return
        if self._state is not InteractionState.PROCESSING:
            return
        self.companion_activity.emit(
            self._active_request_id or "",
            {
                "type": "companion_event",
                "event": "task_failed" if answer.failure_stage else "task_completed",
            },
        )
        self._record_diagnostic("request_completed")
        window = self._response_window
        floating_reply = self._floating_text_running or (
            answer.input_mode == "voice" and (
                self._voice_shortcut_from_tray or not window.isVisible() or window.isMinimized()
            )
        )
        self._response_window.show_answer(answer, present=not floating_reply)
        if answer.screen_answer_style is not None and not answer.failure_stage:
            self.screen_answer_requested.emit(answer.answer, answer.screen_answer_style, window.current_reply_location())
        elif floating_reply:
            self.floating_reply_requested.emit(translate(answer.answer), window.current_reply_location())
        if answer.needs_clarification and not floating_reply:
            self.clarification_requested.emit(answer.answer)
        if not answer.failure_stage:
            self.reply_received.emit(translate(answer.answer))
        self._finish_cycle()

    def _on_no_speech(self) -> None:
        if self._live_worker is not None:
            self._live_worker.cancel()
        if self._review_voice and self._review_partial.strip():
            composer = self._quick_input if self._floating_voice else self._response_window
            composer.finish_voice_transcript(self._review_partial)
        self._response_window.discard_live_voice(self._active_request_id)
        self._response_window.dismiss_voice_capture()
        self._record_diagnostic("no_speech_detected")
        self._finish_cycle()

    def _on_recording_cancelled(self) -> None:
        if self._live_worker is not None:
            self._live_worker.cancel()
        self._response_window.discard_live_voice(self._active_request_id)
        self._response_window.dismiss_voice_capture()
        self._record_diagnostic("request_cancelled", stage="microphone")
        self._finish_cycle()

    def _show_processing_cancelled(self) -> None:
        self._record_diagnostic("request_cancelled", stage="processing")
        self._show_voice_notice(
            "Request cancelled",
            "The request stopped after the current operation.",
            self._current_diagnostics_directory(),
        )
        self._finish_cycle()

    def _on_request_failed(self, message: str) -> None:
        self._response_window.dismiss_voice_capture()
        if (
            self._state in (InteractionState.PROCESSING, InteractionState.CANCELLING)
            and self._cancel_event is not None
            and self._cancel_event.is_set()
        ):
            self._auto_run_queue = False
            self._show_processing_cancelled()
            return
        self._record_diagnostic("request_failed", message=message)
        self.companion_activity.emit(
            self._active_request_id or "",
            {
                "type": "companion_event",
                "event": "task_failed",
            },
        )
        diagnostic_path = self._current_diagnostics_directory()
        if self._state is InteractionState.CANCELLING:
            self._show_voice_notice(
                "Request cancelled",
                "The microphone did not open. Use your activation gesture to try again.",
                diagnostic_path,
            )
            self._finish_cycle()
            return
        self._show_voice_notice("Request failed", message, diagnostic_path)
        self._finish_cycle()

    def _show_voice_notice(self, title, message, diagnostics_directory=None, *, floating=False) -> None:
        if (floating or self._floating_voice) and self._quick_input is not None:
            self._quick_input.show_voice_notice(message)
        elif diagnostics_directory is not None:
            self._response_window.show_notice(title, message, diagnostics_directory)
        else:
            self._response_window.show_notice(title, message)

    def _record_diagnostic(self, event: str, **details: object) -> None:
        """Append metadata without allowing a log write failure to crash the UI thread."""
        if self._active_request_id is None:
            return
        try:
            self._diagnostics.record_event(self._active_request_id, event, **details)
        except OSError:
            logging.getLogger(__name__).warning("Could not write request diagnostics")

    def _current_diagnostics_directory(self) -> str | None:
        """Return the active request folder for the response window."""
        if self._active_request_id is None:
            return None
        try:
            path = self._diagnostics.request_directory(self._active_request_id)
            return str(path) if path is not None else None
        except OSError:
            return None

    def _finish_cycle(self) -> None:
        """End the persistent cursor session only after the request flow has resolved."""
        if self._live_worker is not None and self._live_worker.isRunning():
            self._live_worker.cancel()
        if self._voice_region_selector is not None:
            self._voice_region_selector.cancel()
        self._selected_region = None
        self._selected_region_window = None
        self._response_window.clear_approval_card()
        self._response_window.finish_activity(self._active_request_id)
        self._response_window.dismiss_voice_capture()
        self._finishing_recording = False
        remaining_steering = ()
        if self._steering_inbox is not None:
            remaining_steering = self._steering_inbox.take_all()
            for text in remaining_steering:
                self._queued_text_requests.append((uuid4().hex, text))
            if remaining_steering and not (self._cancel_event and self._cancel_event.is_set()):
                self._auto_run_queue = True
        self._wake_audio = b""
        self._floating_text_running = False
        self._spoken_request = None
        self._voice_endpoint = None
        self._review_send_pending = False
        self._streaming_launch = None
        self._launch_candidate = None
        self._spoken_pointer_captured = False
        self._spoken_pointer_target = None
        self._launch_timer.stop()
        floating = self._floating_voice
        self._floating_voice = False
        if floating:
            self._review_voice = False
        self._state = InteractionState.COOLDOWN
        self._sync_request_ui()
        if not floating:
            self._cursor_session.end_session()
        QTimer.singleShot(self._COOLDOWN_MILLISECONDS, self._return_to_idle)

    def _return_to_idle(self) -> None:
        if self._state is InteractionState.COOLDOWN:
            if (
                (self._process_worker is not None and self._process_worker.isRunning())
                or (self._launch_job is not None and not self._launch_job.done())
            ):
                QTimer.singleShot(100, self._return_to_idle)
                return
            self._launch_job = None
            self._state = InteractionState.IDLE
            self._settings_window.set_text_request_enabled(True)
            self._sync_request_ui()
            if self._auto_run_queue:
                self._run_next_text(self._active_profile)

    def _release_prepare_worker(self, worker: _PrepareWorker) -> None:
        if self._prepare_worker is worker:
            self._prepare_worker = None

    def _release_capture_worker(self, worker: object) -> None:
        if self._capture_worker is worker:
            self._capture_worker = None

    def _release_process_worker(self, worker: _ProcessWorker | _TextProcessWorker) -> None:
        if self._process_worker is worker:
            self._process_worker = None
