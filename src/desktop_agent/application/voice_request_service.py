"""Preflight and execute action-only voice or text requests."""

import time
from dataclasses import replace

from desktop_agent.application.conversation_store import ConversationStore, HistoryStorageError
from desktop_agent.application.errors import SettingsError, VoiceRequestError
from desktop_agent.application.ports import (
    DesktopActionHandler,
    SecretStore,
    SettingsRepository,
    SpeechTranscriber,
    VoiceRequestDiagnostics,
)
from desktop_agent.application.usage_context import provider_request
from desktop_agent.domain.audio_device import AudioInputDevice
from desktop_agent.domain.providers import PROVIDERS, Provider
from desktop_agent.domain.settings import AppSettings
from desktop_agent.domain.text_limits import MAX_REQUEST_CHARACTERS
from desktop_agent.domain.voice_request import RequestTarget, VoiceAnswer, VoiceRequestProfile
from desktop_agent.i18n import translate


class VoiceRequestService:
    """Coordinate settings, credentials, and the LangGraph action request run."""

    def __init__(
        self,
        *,
        settings_repository: SettingsRepository,
        secret_store: SecretStore,
        transcriber: SpeechTranscriber,
        transcribers: dict[Provider, SpeechTranscriber] | None = None,
        diagnostics: VoiceRequestDiagnostics,
        desktop_action_handler: DesktopActionHandler,
        cancel_requested=None,
        conversation_router=None,
        conversation_history: ConversationStore | None = None,
        steering_inbox=None,
    ) -> None:
        self._settings_repository = settings_repository
        self._secret_store = secret_store
        self._transcribers = transcribers or {Provider.OPENROUTER: transcriber}
        self._diagnostics = diagnostics
        self._desktop_action_handler = desktop_action_handler
        self._cancel_requested = cancel_requested
        self._conversation_router = conversation_router
        self._conversation_history = conversation_history
        self._steering_inbox = steering_inbox

    def capture_selection_window(self, rectangle):
        x1, y1, x2, y2 = rectangle
        capture = getattr(self._desktop_action_handler, "capture_window_at", None)
        return capture(((x1 + x2) // 2, (y1 + y2) // 2)) if callable(capture) else None

    def create_live_transcription_worker(self, profile: VoiceRequestProfile):
        provider = profile.transcription_provider or profile.provider
        supported = {
            Provider.OPENAI: {"gpt-live-transcribe"},
            Provider.OPENROUTER: {"elevenlabs/scribe-v3-live", "elevenlabs/scribe-v2-realtime"},
        }
        try:
            key = self._secret_store.get(provider)
        except SettingsError:
            raise VoiceRequestError("Windows secure storage is unavailable.") from None
        if not key:
            raise VoiceRequestError(f"Save an {provider.display_name} API key in Settings first.")
        if profile.transcription_model not in supported.get(provider, set()):
            return None
        from desktop_agent.infrastructure.providers.realtime_transcription import RealtimeTranscriptionWorker

        return RealtimeTranscriptionWorker(provider, profile.transcription_model, key)

    def capture_selection(self, rectangle):
        window = self.capture_selection_window(rectangle)
        capture = getattr(self._desktop_action_handler, "capture_selection_evidence", None)
        if window is None or not callable(capture):
            return None, None
        context, images = capture(window, rectangle)
        return (window, (context, images)) if context is not None and images else (None, None)

    def capture_request_target(self) -> RequestTarget:
        capture_pointer_window = getattr(type(self._desktop_action_handler), "capture_pointer_window", None)
        return RequestTarget(
            self._desktop_action_handler.capture_foreground_identity(),
            capture_pointer_window(self._desktop_action_handler) if callable(capture_pointer_window) else None,
        )

    def _resolve_local_command(self, text: str, *, warm_only: bool = False):
        from desktop_agent.application.local_intent import predict_local_intent

        semantic = getattr(type(self._desktop_action_handler), "resolve_predicted_launch", None)
        if callable(semantic):
            command = semantic(
                self._desktop_action_handler, text, predict_local_intent(text, warm_only=warm_only),
            )
            if command is not None:
                return command
        resolve = getattr(type(self._desktop_action_handler), "resolve_explicit_local_command", None)
        return resolve(self._desktop_action_handler, text) if callable(resolve) else None

    def capture_spoken_pointer_target(self):
        if self._settings_repository.load().voice_pointer_questions:
            return self.capture_request_target().pointer_window
        return None

    def resolve_streaming_launch(self, text: str):
        from desktop_agent.domain.streaming_voice import early_launch_prefix

        resolve = getattr(type(self._desktop_action_handler), "resolve_explicit_local_command", None)
        if callable(resolve):
            return early_launch_prefix(text, lambda prefix: resolve(self._desktop_action_handler, prefix))
        return None

    def start_streaming_launch(self, profile, request_id, command, cancelled):
        from desktop_agent.application.usage_context import check_request_cancelled, request_id_context

        token = request_id_context.set(request_id)
        try:
            with provider_request(profile.provider, cancelled):
                check_request_cancelled()
                self._diagnostics.record_event(request_id, "streaming_launch_started")
                reply = self._desktop_action_handler.execute_explicit_local_command(command, profile.pointer_window)
                self._diagnostics.record_event(request_id, "streaming_launch_completed")
                return reply
        finally:
            request_id_context.reset(token)

    def can_dispatch_local_text(self, text: str) -> bool:
        return self._resolve_local_command(text, warm_only=True) is not None

    def prepare(self, *, local_text: bool = False) -> VoiceRequestProfile:
        """Validate provider, key, and model capabilities before a request starts."""
        settings = self._settings_repository.load()
        provider = settings.selected_provider
        if provider not in PROVIDERS:
            raise VoiceRequestError(
                "Choose OpenAI or OpenRouter as the provider platform in Settings."
            )

        model_id = settings.model_for(provider)
        if not local_text:
            if not model_id:
                raise VoiceRequestError(
                    f"Choose a {provider.display_name} chat model in Settings first."
                )

            try:
                api_key = self._secret_store.get(provider)
            except SettingsError:
                raise VoiceRequestError(
                    "Windows secure storage is unavailable. Munshi cannot use the saved key."
                ) from None
            if not api_key:
                raise VoiceRequestError(f"Save an {provider.display_name} API key in Settings first.")

            if provider not in self._transcribers:
                raise VoiceRequestError(f"{provider.display_name} audio transcription is unavailable.")

        target = self.capture_request_target()
        return VoiceRequestProfile(
            model_id=model_id,
            transcription_model=settings.transcription_model_for(settings.transcription_provider or provider),
            provider=provider,
            transcription_provider=settings.transcription_provider or provider,
            pointer_animation_enabled=settings.pointer_animation_enabled,
            use_native_cursor=settings.use_native_cursor,
            screenshot_foreground_retry_count=(
                settings.automation_limits.foreground_activation_retries
            ),
            foreground_identity=target.foreground_identity,
            pointer_window=target.pointer_window,
            audio_input_device=(
                AudioInputDevice(
                    index=settings.microphone_device_index,
                    name=settings.microphone_device_name or "",
                    host_api=settings.microphone_host_api or "",
                )
                if settings.microphone_device_index is not None
                else None
            ),
        )

    def transcribe_for_review(self, profile: VoiceRequestProfile, audio_wav: bytes) -> str:
        """Transcribe a recording without invoking the desktop planner."""
        from desktop_agent.infrastructure.audio_preprocessing import boost_quiet_wav

        provider = profile.transcription_provider or profile.provider
        try:
            key = self._secret_store.get(provider)
        except SettingsError:
            raise VoiceRequestError("Windows secure storage is unavailable.") from None
        if not key:
            raise VoiceRequestError(f"Save an {provider.display_name} API key in Settings first.")
        model = profile.transcription_model
        if model in {"gpt-live-transcribe", "elevenlabs/scribe-v3-live", "elevenlabs/scribe-v2-realtime"}:
            model = PROVIDERS[provider].transcription_placeholder
        return self._transcribers[provider].transcribe(boost_quiet_wav(audio_wav), key, model)

    def process(
        self,
        profile: VoiceRequestProfile,
        audio_wav: bytes,
        request_id: str,
        *,
        live_transcript: str | None = None,
        streaming_launch=None,
    ) -> VoiceAnswer:
        """Transcribe audio, then route the request through the client-side agent graph."""
        return self._process_request(
            profile,
            request_id,
            audio_wav=audio_wav,
            transcript=None,
            live_transcript=live_transcript,
            streaming_launch=streaming_launch,
        )

    def process_text(
        self,
        profile: VoiceRequestProfile,
        text: str,
        request_id: str,
    ) -> VoiceAnswer:
        """Send typed text directly to the planner without opening or transcribing a mic."""
        transcript = text
        if not transcript.strip():
            raise VoiceRequestError("Enter a text request before sending it to Munshi.")
        if len(transcript) > MAX_REQUEST_CHARACTERS:
            raise VoiceRequestError(translate("Enter {count:,} characters or fewer.", count=MAX_REQUEST_CHARACTERS))
        self._diagnostics.record_event(
            request_id,
            "text_request_received",
            character_count=len(transcript),
        )
        self._diagnostics.save_transcript(request_id, transcript)
        return self._process_request(
            profile,
            request_id,
            audio_wav=None,
            transcript=transcript,
        )

    def _process_request(
        self,
        profile: VoiceRequestProfile,
        request_id: str,
        *,
        audio_wav: bytes | None,
        transcript: str | None,
        live_transcript: str | None = None,
        streaming_launch=None,
    ) -> VoiceAnswer:
        """Validate current settings and invoke the audio or direct-text graph entry."""
        if (audio_wav is None) == (transcript is None):
            raise ValueError("Provide exactly one audio recording or transcript.")
        if self._steering_inbox is not None:
            self._steering_inbox.begin_request()
        conversation_id = None
        previous_turns = ()
        history_error = None
        if self._conversation_history is not None:
            try:
                conversation_id = self._conversation_history.ensure_current()
                previous_turns = tuple(
                    (role, content[:2000])
                    for role, content in self._conversation_history.messages(
                        conversation_id, limit=12
                    )
                )
            except HistoryStorageError:
                conversation_id = None
                history_error = "Could not load or save conversation history."
        full_transcript = None
        if streaming_launch is not None:
            from desktop_agent.domain.streaming_voice import remaining_speech

            prefix, launch_result = streaming_launch
            full_transcript = live_transcript or prefix
            reply = launch_result.result()
            transcript = remaining_speech(full_transcript, prefix)
            if not transcript:
                self._diagnostics.save_transcript(request_id, full_transcript)
                self._diagnostics.save_answer(request_id, reply)
                return self._answer_for_result(conversation_id, history_error, request_id, audio_wav, {
                    "transcript": full_transcript, "answer": reply,
                })
            previous_turns = (*previous_turns, ("user", prefix), ("assistant", reply))
            profile = replace(
                profile, foreground_identity=self._desktop_action_handler.capture_foreground_identity(),
            )
            self._diagnostics.record_event(request_id, "streaming_continuation_applied")
        local_command = None
        if transcript is not None and profile.selected_region is None and profile.selected_evidence is None:
            local_command = self._resolve_local_command(transcript)
        local_text = local_command is not None
        wait_for_catalog = getattr(
            type(self._desktop_action_handler), "wait_for_application_catalog", None
        )
        if not local_text and callable(wait_for_catalog):
            wait_for_catalog(self._desktop_action_handler, self._cancel_requested)
        settings: AppSettings = self._settings_repository.load()
        if (
            settings.selected_provider is not profile.provider
            or settings.model_for(profile.provider) != profile.model_id
            or (settings.transcription_provider or profile.provider) is not (profile.transcription_provider or profile.provider)
            or settings.transcription_model_for(profile.transcription_provider or profile.provider) != profile.transcription_model
            or settings.pointer_animation_enabled != profile.pointer_animation_enabled
            or settings.use_native_cursor != profile.use_native_cursor
            or settings.automation_limits.foreground_activation_retries
            != profile.screenshot_foreground_retry_count
        ):
            raise VoiceRequestError(
                "Provider settings changed during the request. Use your activation gesture to retry."
            )

        if audio_wav is not None and not settings.voice_pointer_questions and profile.selected_region is None:
            from desktop_agent.domain.streaming_voice import is_pointer_question

            if is_pointer_question(live_transcript or ""):
                profile = replace(profile, pointer_window=None)
        api_key = ""
        if not local_text:
            try:
                api_key = self._secret_store.get(profile.provider)
            except SettingsError:
                raise VoiceRequestError(
                    "Windows secure storage is unavailable. Munshi cannot use the saved key."
                ) from None
            if not api_key:
                raise VoiceRequestError(
                    f"The {profile.provider.display_name} key is missing. Add it in Settings."
                )

        voice_provider = profile.transcription_provider or profile.provider
        voice_key = api_key
        if audio_wav is not None and voice_provider is not profile.provider:
            try:
                voice_key = self._secret_store.get(voice_provider)
            except SettingsError:
                raise VoiceRequestError("Windows secure storage is unavailable.") from None
            if not voice_key:
                raise VoiceRequestError(f"Save an {voice_provider.display_name} API key in Settings first.")

        transcriber = self._transcribers[voice_provider] if audio_wav is not None and live_transcript is None else None
        transcription_model = profile.transcription_model
        if live_transcript is not None:
            class CompletedLiveTranscriber:
                def transcribe(self, _audio, _key, _model):
                    return live_transcript
            transcriber = CompletedLiveTranscriber()
        elif transcription_model in {"gpt-live-transcribe", "elevenlabs/scribe-v3-live", "elevenlabs/scribe-v2-realtime"}:
            transcription_model = PROVIDERS[voice_provider].transcription_placeholder

        try:
            self._diagnostics.record_event(
                request_id,
                "voice_processing_started" if audio_wav is not None else "text_processing_started",
                input_mode="voice" if audio_wav is not None else "text",
                provider=profile.provider.value,
                model_id=profile.model_id,
                **(
                    {
                        "transcription_model": transcription_model,
                        "transcription_provider": voice_provider.value,
                        "transcription_live": live_transcript is not None,
                        "audio_byte_count": len(audio_wav),
                    }
                    if audio_wav is not None
                    else {}
                ),
            )
            graph_import_started = time.perf_counter()
            from desktop_agent.agent.voice_graph import build_voice_request_graph

            self._diagnostics.record_event(
                request_id,
                "agent_graph_module_loaded",
                duration_ms=round((time.perf_counter() - graph_import_started) * 1000),
            )

            graph_started = time.perf_counter()
            graph = build_voice_request_graph(
                diagnostics=self._diagnostics,
                request_id=request_id,
                transcriber=transcriber,
                api_key=api_key,
                transcription_api_key=voice_key,
                model_id=profile.model_id,
                transcription_model=transcription_model,
                desktop_action_handler=self._desktop_action_handler,
                expected_foreground_identity=profile.foreground_identity,
                pointer_window=profile.pointer_window,
                **({"selected_region": profile.selected_region} if profile.selected_region is not None else {}),
                **({"selected_evidence": profile.selected_evidence} if profile.selected_evidence is not None else {}),
                pointer_animation_enabled=profile.pointer_animation_enabled,
                use_native_cursor=profile.use_native_cursor,
                screenshot_foreground_retry_count=profile.screenshot_foreground_retry_count,
                cancel_requested=self._cancel_requested,
                conversation_router=self._conversation_router,
                **({"local_command": local_command} if local_command is not None else {}),
                **({"conversation_history": previous_turns} if previous_turns else {}),
                **({"steering_inbox": self._steering_inbox} if self._steering_inbox else {}),
            )
            self._diagnostics.record_event(
                request_id,
                "agent_graph_built",
                duration_ms=round((time.perf_counter() - graph_started) * 1000),
            )
            graph_input = {"transcript": transcript} if transcript is not None else {"audio_wav": audio_wav}
            factory = getattr(type(self._desktop_action_handler), "create_request_session", None)
            with provider_request(profile.provider, self._cancel_requested):
                if callable(factory):
                    from desktop_agent.application.window_tool_session import window_tool_session

                    session = factory(self._desktop_action_handler, api_key=api_key, model_id=profile.model_id)
                    if profile.selected_region is not None and profile.pointer_window is not None:
                        session.selected_capture_window = profile.pointer_window.identity
                    session_token = window_tool_session.set(session)
                    try:
                        result = graph.invoke(graph_input, config={"recursion_limit": 5})
                    finally:
                        session.close()
                        window_tool_session.reset(session_token)
                else:
                    result = graph.invoke(graph_input, config={"recursion_limit": 5})
        except VoiceRequestError:
            raise
        except Exception as exc:
            try:
                self._diagnostics.record_event(
                    request_id,
                    "request_pipeline_unhandled_exception",
                    exception_type=type(exc).__name__,
                )
            except OSError:
                pass
            from desktop_agent.application.errors import request_error_key

            raise VoiceRequestError(translate(request_error_key(exc))) from None

        if full_transcript is not None:
            self._diagnostics.save_transcript(request_id, full_transcript)
            result["transcript"] = full_transcript
        return self._answer_for_result(conversation_id, history_error, request_id, audio_wav, result)

    def _answer_for_result(self, conversation_id, history_error, request_id, audio_wav, result):
        if conversation_id is not None:
            try:
                self._conversation_history.append_turn(
                    conversation_id, result.get("transcript", ""), result.get("answer", "")
                )
            except HistoryStorageError:
                history_error = "Could not save this conversation."
        diagnostic_path = self._diagnostics.request_directory(request_id)
        return VoiceAnswer(
            transcript=result.get("transcript", ""),
            answer=result.get("answer", ""),
            diagnostics_directory=str(diagnostic_path) if diagnostic_path is not None else None,
            visual_cursor_route=result.get("visual_cursor_route"),
            input_mode="voice" if audio_wav is not None else "text",
            history_error=history_error,
            failure_stage=result.get("failure_stage"),
            screen_answer_style=result.get("screen_answer_style"),
            needs_clarification=getattr(result.get("request_plan"), "intent", None) == "clarify",
            clarification_options=getattr(result.get("request_plan"), "clarification_options", ()),
        )
