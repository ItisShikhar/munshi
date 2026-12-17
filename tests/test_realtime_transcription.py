"""Realtime wire protocols and audio resampling without provider calls."""

import asyncio
import json
import unittest
from unittest.mock import MagicMock, Mock, patch

import numpy as np
from PySide6.QtCore import QObject, Signal

from desktop_agent.domain.providers import Provider
from desktop_agent.domain.settings import AppSettings
from desktop_agent.domain.desktop_action import RequestIntent, RequestPlan
from desktop_agent.domain.interaction import InteractionState
from desktop_agent.domain.voice_request import VoiceRequestProfile
from desktop_agent.application.voice_request_service import VoiceRequestService
from desktop_agent.ui.voice_request_controller import VoiceRequestController
from desktop_agent.infrastructure.providers.realtime_transcription import (
    RealtimeTranscriptionWorker,
    StreamingResampler,
)


class RealtimeTranscriptionTests(unittest.IsolatedAsyncioTestCase):
    def test_resampling_preserves_duration_across_chunk_boundaries(self):
        for input_rate in (16000, 44100, 48000):
            for output_rate in (16000, 24000):
                converter = StreamingResampler(input_rate, output_rate)
                source = np.arange(input_rate, dtype=np.int16)
                parts = [converter.convert(chunk.tobytes()) for chunk in np.array_split(source, 137)]
                count = sum(len(part) // 2 for part in parts)
                self.assertLessEqual(abs(count - output_rate), 2)

    async def run_session(self, provider, model):
        received = asyncio.Queue()
        sent = []
        lifecycle = []
        openai = provider is Provider.OPENAI

        class Socket:
            def __await__(self):
                async def connect():
                    return self
                return connect().__await__()

            async def close(self):
                lifecycle.append("closed")

            async def send(self, data):
                event = json.loads(data)
                sent.append(event)
                kind = event.get("type", event.get("message_type"))
                if kind in ("input_audio_buffer.append", "input_audio_chunk") and not event.get("commit"):
                    if openai:
                        await received.put({"type": "conversation.item.input_audio_transcription.delta", "item_id": "one", "delta": "Hello"})
                    else:
                        await received.put({"message_type": "partial_transcript", "text": "Hello"})
                if kind == "input_audio_buffer.commit":
                    await received.put({"type": "conversation.item.input_audio_transcription.completed", "item_id": "one", "transcript": "Hello there"})
                    await received.put({"type": "input_audio_buffer.committed", "item_id": "one"})
                elif event.get("commit"):
                    await received.put({"message_type": "committed_transcript", "text": "Hello there"})

            def __aiter__(self):
                return self

            async def __anext__(self):
                return json.dumps(await received.get())

        worker = RealtimeTranscriptionWorker(provider, model, "secret")
        worker.completed.connect(lambda _text: lifecycle.append("completed"))
        for _ in range(3):
            worker.push_audio(np.ones(4800, dtype="<i2").tobytes(), 48000)
        worker.finish()
        with patch("websockets.asyncio.client.connect", return_value=Socket()) as connect:
            result = await asyncio.wait_for(worker._run_session(), 3)
        self.assertEqual(result, "Hello there")
        self.assertEqual(lifecycle, ["completed", "closed"])
        self.assertIn("Authorization", connect.call_args.kwargs["additional_headers"])
        return sent, connect.call_args.args[0]

    async def test_transient_connection_timeout_is_retried(self):
        worker = RealtimeTranscriptionWorker(Provider.OPENROUTER, "elevenlabs/scribe-v3-live", "secret")
        worker.cancel()

        class Socket:
            async def close(self):
                pass

            def __aiter__(self):
                return self

            async def __anext__(self):
                await asyncio.sleep(30)

        calls = []

        async def connect(*_args, **_kwargs):
            calls.append(1)
            if len(calls) == 1:
                raise TimeoutError()
            return Socket()

        # A cancellation deliberately prevents a retry.
        with patch("websockets.asyncio.client.connect", side_effect=connect):
            with self.assertRaises(TimeoutError):
                await worker._run_session()
        self.assertEqual(len(calls), 1)

        worker = RealtimeTranscriptionWorker(Provider.OPENROUTER, "elevenlabs/scribe-v3-live", "secret")
        worker._queue.put_nowait(worker._CANCEL)
        calls.clear()
        with patch("websockets.asyncio.client.connect", side_effect=connect):
            self.assertIsNone(await worker._run_session())
        self.assertEqual(len(calls), 2)

    async def test_openai_session_and_out_of_order_completion(self):
        sent, url = await self.run_session(Provider.OPENAI, "gpt-live-transcribe")
        self.assertIn("intent=transcription", url)
        self.assertEqual(sent[0]["session"]["audio"]["input"]["format"]["rate"], 24000)
        self.assertEqual(sent[-1]["type"], "input_audio_buffer.commit")

    async def test_openrouter_scribe_native_protocol(self):
        sent, url = await self.run_session(Provider.OPENROUTER, "elevenlabs/scribe-v3-live")
        self.assertIn("scribe-v3-live", url)
        self.assertEqual(len(sent), 2)  # One packet for queued audio, then commit.
        self.assertTrue(sent[-1]["commit"])
        self.assertEqual(sent[-1]["sample_rate"], 16000)

    def test_independent_provider_uses_live_result_without_second_transcription(self):
        settings = AppSettings.from_persisted_payload({}).model_copy(update={
            "transcription_provider": Provider.OPENAI,
            "openai_transcription_model": "gpt-live-transcribe",
        })
        repository = Mock()
        repository.load.return_value = settings
        secrets = Mock()
        secrets.get.side_effect = lambda provider: {Provider.OPENAI: "speech-key", Provider.OPENROUTER: "planner-key"}[provider]
        transcriber = Mock()
        handler = Mock()
        handler.plan_request.return_value = RequestPlan(intent=RequestIntent.CLARIFY, message="What next?")
        service = VoiceRequestService(
            settings_repository=repository, secret_store=secrets, transcriber=transcriber,
            transcribers={Provider.OPENAI: transcriber, Provider.OPENROUTER: Mock()},
            diagnostics=Mock(), desktop_action_handler=handler,
        )
        profile = service.prepare()
        self.assertEqual(profile.provider, Provider.OPENROUTER)
        self.assertEqual(profile.transcription_provider, Provider.OPENAI)
        answer = service.process(profile, b"audio", "request", live_transcript="Open calculator")
        self.assertEqual(answer.transcript, "Open calculator")
        self.assertEqual(answer.input_mode, "voice")
        transcriber.transcribe.assert_not_called()

    def test_live_failure_uses_same_provider_batch_fallback(self):
        settings = AppSettings.from_persisted_payload({}).model_copy(update={
            "transcription_provider": Provider.OPENAI,
            "openai_transcription_model": "gpt-live-transcribe",
        })
        repository = Mock()
        repository.load.return_value = settings
        secrets = Mock()
        secrets.get.side_effect = lambda provider: {Provider.OPENAI: "speech-key", Provider.OPENROUTER: "planner-key"}[provider]
        transcriber = Mock()
        transcriber.transcribe.return_value = "Open calculator"
        handler = Mock()
        handler.plan_request.return_value = RequestPlan(intent=RequestIntent.CLARIFY, message="What next?")
        service = VoiceRequestService(
            settings_repository=repository, secret_store=secrets, transcriber=transcriber,
            transcribers={Provider.OPENAI: transcriber, Provider.OPENROUTER: Mock()},
            diagnostics=Mock(), desktop_action_handler=handler,
        )
        service.process(service.prepare(), b"audio", "request")
        transcriber.transcribe.assert_called_once_with(b"audio", "speech-key", "gpt-transcribe")

    def test_controller_streams_then_routes_only_final_text(self):
        class Live(QObject):
            partial = Signal(str)
            completed = Signal(str)
            failed = Signal(str)

            def isRunning(self):
                return True

            def finish(self):
                self.finished_requested = True

        response = MagicMock()
        response.append_activity = lambda *_args: None
        controller = VoiceRequestController(
            service=Mock(), cursor_session=Mock(), response_window=response,
            settings_window=MagicMock(), diagnostics=Mock(), pointer_input=Mock(),
            audio_capture_worker_factory=Mock(),
        )
        controller._sync_request_ui = Mock()
        controller._record_diagnostic = Mock()
        controller._start_voice_processing = Mock()
        controller._active_request_id = "request"
        controller._active_profile = VoiceRequestProfile("model", "speech")
        controller._state = InteractionState.LISTENING
        live = Live()
        controller._live_worker = live
        live.partial.connect(controller._on_live_partial)
        live.completed.connect(controller._on_live_completed)
        live.partial.emit("Open")
        response.set_voice_transcript.assert_called_with("Open")
        controller._on_audio_captured(b"audio")
        self.assertTrue(live.finished_requested)
        controller._start_voice_processing.assert_not_called()
        live.completed.emit("Open Calculator")
        controller._start_voice_processing.assert_called_once_with(
            controller._active_profile, b"audio", "request", "Open Calculator"
        )

    def test_visible_dictation_finishes_as_review_draft_without_planning(self):
        class Live(QObject):
            completed = Signal(str)

            def isRunning(self):
                return True

            def finish(self):
                pass

        response = MagicMock()
        response.append_activity = lambda *_args: None
        response.request_input.toPlainText.side_effect = ["Open", "Existing draft Open"]
        controller = VoiceRequestController(
            service=Mock(), cursor_session=Mock(), response_window=response,
            settings_window=MagicMock(), diagnostics=Mock(), pointer_input=Mock(),
            audio_capture_worker_factory=Mock(),
        )
        controller._sync_request_ui = Mock()
        controller._record_diagnostic = Mock()
        controller._finish_cycle = Mock()
        controller._start_voice_processing = Mock()
        controller._active_request_id = "request"
        controller._active_profile = VoiceRequestProfile("model", "speech")
        controller._state = InteractionState.LISTENING
        controller._capture_worker = Mock(speech_detected=True)
        controller._review_voice = True
        live = Live()
        controller._live_worker = live
        live.completed.connect(controller._on_live_completed)

        controller._on_audio_captured(b"audio")
        response.begin_activity.assert_not_called()
        live.completed.emit("Open Calculator")
        response.request_input.setPlainText.assert_called_once_with("Existing draft Open Calculator")
        controller._start_voice_processing.assert_not_called()
        self.assertTrue(controller._review_ready)

    def test_stop_uses_recorded_audio_for_quiet_draft_when_live_is_connecting(self):
        response = MagicMock()
        response.append_activity = lambda *_args: None
        controller = VoiceRequestController(
            service=Mock(), cursor_session=Mock(), response_window=response,
            settings_window=MagicMock(), diagnostics=Mock(), pointer_input=Mock(),
            audio_capture_worker_factory=Mock(),
        )
        controller._sync_request_ui = Mock()
        controller._start_review_transcription = Mock()
        controller._start_voice_processing = Mock()
        controller._active_request_id = "request"
        controller._active_profile = VoiceRequestProfile("model", "speech")
        controller._state = InteractionState.LISTENING
        controller._review_voice = True
        controller._capture_worker = Mock(speech_detected=False)
        live = Mock(has_connection=False)
        controller._live_worker = live

        controller._on_audio_captured(b"quiet recording")

        live.cancel.assert_called_once()
        controller._start_review_transcription.assert_called_once_with(
            controller._active_profile, b"quiet recording"
        )
        controller._start_voice_processing.assert_not_called()
        response.begin_activity.assert_not_called()

    def test_shortcut_waits_for_transcription_then_sends_review(self):
        response = MagicMock()
        response.append_activity = lambda *_args: None
        controller = VoiceRequestController(
            service=Mock(), cursor_session=Mock(), response_window=response,
            settings_window=MagicMock(), diagnostics=Mock(), pointer_input=Mock(),
            audio_capture_worker_factory=Mock(),
        )
        controller._review_voice = True
        controller._state = InteractionState.PROCESSING
        controller.handle_activation()
        self.assertTrue(controller._review_send_pending)
        controller._review_voice = False
        controller._review_ready = True
        controller._state = InteractionState.IDLE
        controller.handle_activation()
        response._queue_request.assert_called_once()

    def test_live_transcript_can_confirm_speech_missed_by_local_detection(self):
        class Live(QObject):
            completed = Signal(str)

            def isRunning(self):
                return True

            def finish(self):
                pass

        for transcript in ("testing one two three", ""):
            with self.subTest(transcript=transcript):
                response = MagicMock()
                response.append_activity = lambda *_args: None
                controller = VoiceRequestController(
                    service=Mock(), cursor_session=Mock(), response_window=response,
                    settings_window=MagicMock(), diagnostics=Mock(), pointer_input=Mock(),
                    audio_capture_worker_factory=Mock(),
                )
                controller._sync_request_ui = Mock()
                controller._record_diagnostic = Mock()
                controller._start_voice_processing = Mock()
                controller._on_no_speech = Mock()
                controller._active_request_id = "request"
                controller._active_profile = VoiceRequestProfile("model", "speech")
                controller._state = InteractionState.LISTENING
                controller._capture_worker = Mock(speech_detected=False)
                live = Live()
                controller._live_worker = live
                live.completed.connect(controller._on_live_completed)
                controller._on_audio_captured(b"quiet audio")
                response.begin_activity.assert_not_called()
                live.completed.emit(transcript)
                if transcript:
                    response.begin_activity.assert_called_once_with("request", audio_wav=b"quiet audio")
                    controller._start_voice_processing.assert_called_once_with(
                        controller._active_profile, b"quiet audio", "request", transcript
                    )
                else:
                    controller._on_no_speech.assert_called_once()
                    controller._start_voice_processing.assert_not_called()
