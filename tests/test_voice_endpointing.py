"""Voice requests should respect thinking pauses and manual finishing."""

import unittest
from contextlib import nullcontext
from unittest.mock import MagicMock, Mock, patch

import numpy as np

from desktop_agent.platform.windows.audio_capture import AudioCaptureWorker
from desktop_agent.domain.interaction import InteractionState
from desktop_agent.ui.voice_request_controller import VoiceRequestController


class VoiceEndpointingTests(unittest.TestCase):
    def capture(self, manual):
        worker = AudioCaptureWorker()
        worker.set_manual_finish(manual)
        clock = [0.0]
        reads = [0]

        class Stream:
            def read(self, count):
                reads[0] += 1
                clock[0] += 0.1
                if reads[0] == 80:
                    worker.finish()
                level = 2000 if reads[0] <= 12 else 0
                return np.full((count, 1), level, dtype=np.int16)

        with patch("desktop_agent.platform.windows.audio_capture.open_microphone_stream", return_value=nullcontext((Stream().read, 16000))), \
             patch("desktop_agent.platform.windows.audio_capture.resolve_input_device_index", return_value=0), \
             patch("desktop_agent.platform.windows.audio_capture.supported_input_sample_rate", return_value=16000), \
             patch("desktop_agent.platform.windows.audio_capture.time.monotonic", side_effect=lambda: clock[0]):
            result = worker._record_utterance()
        return reads[0], result

    def test_cancelled_request_does_not_invoke_planner_model(self):
        from desktop_agent.application.errors import UserInterruptedPointerMove
        from desktop_agent.application.usage_context import provider_request
        from desktop_agent.domain.providers import Provider
        from desktop_agent.infrastructure.providers.langchain_action_planner import LangChainActionPlanner

        model = Mock()
        planner = LangChainActionPlanner()
        with provider_request(Provider.OPENROUTER, lambda: True):
            with self.assertRaises(UserInterruptedPointerMove):
                planner._invoke(model, [], "request_planning", "model")
        model.invoke.assert_not_called()

    def test_tray_waits_four_seconds_after_speech(self):
        reads, audio = self.capture(manual=False)
        self.assertGreaterEqual(reads, 52)
        self.assertLess(reads, 80)
        self.assertIsNotNone(audio)

    def test_composer_waits_for_stop_even_after_silence(self):
        reads, audio = self.capture(manual=True)
        self.assertEqual(reads, 80)
        self.assertIsNotNone(audio)

    def test_shortcut_finishes_recording_then_cancels_processing(self):
        response = MagicMock()
        response.append_activity = lambda *_args: None
        cancellation = Mock()
        controller = VoiceRequestController(
            service=Mock(), cursor_session=Mock(), response_window=response,
            settings_window=MagicMock(), diagnostics=Mock(), pointer_input=Mock(),
            audio_capture_worker_factory=Mock(), cancel_event=cancellation,
        )
        controller._sync_request_ui = Mock()
        controller._record_diagnostic = Mock()
        controller._state = InteractionState.LISTENING
        controller._capture_worker = Mock()
        controller.handle_activation()
        controller._capture_worker.finish.assert_called_once()
        controller._capture_worker.cancel.assert_not_called()
        self.assertTrue(controller._finishing_recording)
        controller._state = InteractionState.PROCESSING
        controller.handle_activation()
        cancellation.set.assert_called_once()
        self.assertEqual(controller._state, InteractionState.CANCELLING)

    def test_shortcut_can_cancel_while_recording_is_finishing(self):
        response = MagicMock()
        response.append_activity = lambda *_args: None
        controller = VoiceRequestController(
            service=Mock(), cursor_session=Mock(), response_window=response,
            settings_window=MagicMock(), diagnostics=Mock(), pointer_input=Mock(),
            audio_capture_worker_factory=Mock(),
        )
        controller._sync_request_ui = Mock()
        controller._record_diagnostic = Mock()
        controller._state = InteractionState.LISTENING
        controller._capture_worker = Mock()
        controller.handle_activation()
        controller.handle_activation()
        controller._capture_worker.cancel.assert_called_once()
        self.assertEqual(controller._state, InteractionState.CANCELLING)
        controller._on_recording_cancelled = Mock()
        controller._on_audio_captured(b"already emitted")
        controller._on_recording_cancelled.assert_called_once()
