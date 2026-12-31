"""Voice requests should respect thinking pauses and manual finishing."""

import unittest
from contextlib import nullcontext
from unittest.mock import MagicMock, Mock, patch

import numpy as np

from desktop_agent.platform.windows.audio_capture import AudioCaptureWorker
from desktop_agent.domain.interaction import InteractionState
from desktop_agent.domain.speech_endpoint import Endpoint, SpeechEndpoint, permits_automatic_send
from desktop_agent.ui.voice_request_controller import VoiceRequestController


class VoiceEndpointingTests(unittest.TestCase):
    def capture(self, manual, partial="", resume_at=0, fade=True):
        worker = AudioCaptureWorker()
        worker.set_manual_finish(manual)
        clock = [0.0]
        reads = [0]

        class Stream:
            def read(self, count):
                reads[0] += 1
                clock[0] += 0.1
                if reads[0] == 1:
                    worker.set_live_transcript(partial)
                if reads[0] == 220:
                    worker.finish()
                spoke = reads[0] <= 12 or resume_at and resume_at <= reads[0] < resume_at + 10
                if resume_at and reads[0] == resume_at + 9:
                    worker.set_live_transcript(partial + " Tuesday.")
                level = (1100 if fade and 10 <= reads[0] <= 12 else 2400) if spoke else 0
                return np.full((count, 1), level, dtype=np.int16)

        with patch("desktop_agent.platform.windows.audio_capture.open_microphone_stream", return_value=nullcontext((Stream().read, 16000))), \
             patch("desktop_agent.platform.windows.audio_capture.resolve_input_device_index", return_value=0), \
             patch("desktop_agent.platform.windows.audio_capture.supported_input_sample_rate", return_value=16000), \
             patch("desktop_agent.platform.windows.audio_capture.time.monotonic", side_effect=lambda: clock[0]), \
             patch("desktop_agent.domain.speech_endpoint.monotonic", side_effect=lambda: clock[0]):
            result = worker._record_utterance()
        return reads[0], result, worker.endpoint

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

    def test_stable_end_of_sentence_finishes_after_a_conservative_pause(self):
        reads, audio, decision = self.capture(manual=False, partial="Explain that alert.")
        self.assertGreaterEqual(reads, 70)
        self.assertLess(reads, 75)
        self.assertIs(decision, Endpoint.SEND)
        self.assertIsNotNone(audio)

    def test_new_speech_after_a_thinking_pause_stays_in_the_same_recording(self):
        reads, audio, decision = self.capture(manual=False, partial="I should schedule that for", resume_at=61)
        self.assertGreater(reads, 121)
        self.assertIs(decision, Endpoint.SEND)
        self.assertIsNotNone(audio)

    def test_ambiguous_partial_stops_as_a_draft(self):
        reads, audio, decision = self.capture(manual=False, partial="I should schedule that for", fade=False)
        self.assertGreaterEqual(reads, 91)
        self.assertIs(decision, Endpoint.REVIEW)
        self.assertIsNotNone(audio)

    def test_batch_transcription_must_confirm_the_endpoint(self):
        _reads, audio, decision = self.capture(manual=False)
        self.assertIs(decision, Endpoint.CHECK_FINAL)
        self.assertIsNotNone(audio)

    def test_late_transcript_revision_delays_a_plausible_endpoint(self):
        detector = SpeechEndpoint()
        self.assertIsNone(detector.observe(0.0, voiced=True, level=2000))
        self.assertIsNone(detector.observe(1.6, voiced=False, level=0))
        detector.update_transcript("Call the front desk.", now=5.8)
        self.assertIsNone(detector.observe(6.05, voiced=False, level=0))
        self.assertIs(detector.observe(8.1, voiced=False, level=0), Endpoint.SEND)

    def test_partial_with_a_period_still_waits_through_a_long_thinking_pause(self):
        detector = SpeechEndpoint()
        for index in range(30):
            detector.observe(index / 25, voiced=True, level=800 if index > 26 else 2000)
        detector.observe(1.25, voiced=False, level=0)
        detector.update_transcript("I might want to.", now=1.7)
        self.assertIsNone(detector.observe(6.35, voiced=False, level=0))
        self.assertIsNone(detector.observe(6.36, voiced=True, level=2200))

    def test_old_punctuation_cannot_commit_new_speech(self):
        detector = SpeechEndpoint()
        detector.observe(0.0, voiced=True, level=2000)
        detector.observe(1.0, voiced=False, level=0)
        detector.update_transcript("Start with that.", now=1.1)
        detector.observe(2.5, voiced=True, level=2000)
        detector.observe(3.0, voiced=False, level=0)
        self.assertIsNone(detector.observe(9.5, voiced=False, level=0))
        self.assertIs(detector.observe(11.1, voiced=False, level=0), Endpoint.CHECK_FINAL)

    def test_uncertain_audio_or_revised_text_does_not_submit(self):
        partial = "Show me the result."
        self.assertFalse(permits_automatic_send(Endpoint.REVIEW, partial, partial))
        self.assertFalse(permits_automatic_send(Endpoint.CHECK_FINAL, "Can you tell me", partial))
        self.assertFalse(permits_automatic_send(Endpoint.SEND, "Show me the result for", partial))
        self.assertFalse(permits_automatic_send(Endpoint.SEND, "", partial))
        self.assertTrue(permits_automatic_send(Endpoint.SEND, "Show me the result", partial))
        self.assertTrue(permits_automatic_send(Endpoint.CHECK_FINAL, "Show me the result.", ""))

    def test_composer_waits_for_stop_even_after_silence(self):
        reads, audio, decision = self.capture(manual=True, partial="Explain that alert.")
        self.assertEqual(reads, 220)
        self.assertIsNone(decision)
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
