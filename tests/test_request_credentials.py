"""Credential setup retains requests and starts them only after a successful save."""

import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from desktop_agent.application.settings_service import SettingsService
from desktop_agent.domain.providers import Provider
from desktop_agent.domain.voice_request import RequestTarget
from desktop_agent.ui.voice_request_controller import VoiceRequestController


class RequestCredentialTests(unittest.TestCase):
    def setUp(self):
        self.service = Mock()
        self.target = RequestTarget((42, 7), None)
        self.service.capture_request_target.return_value = self.target
        self.response = Mock(_hidden_to_tray=False)
        self.window = Mock()
        self.window.microphone_test_is_running.return_value = False
        self.settings = Mock()
        self.settings.missing_request_keys.return_value = (Provider.OPENROUTER,)
        self.diagnostics = Mock()
        self.controller = VoiceRequestController(
            service=self.service,
            cursor_session=Mock(),
            response_window=self.response,
            settings_window=self.window,
            diagnostics=self.diagnostics,
            pointer_input=Mock(position=Mock(return_value=(10, 20))),
            audio_capture_worker_factory=Mock(),
            settings_service=self.settings,
        )
        self.controller._start_text_request = Mock(return_value=True)

    @patch("desktop_agent.ui.voice_request_controller.prompt_for_request_keys", return_value=True)
    def test_typed_request_resumes_once_with_original_text_target_and_selection(self, prompt):
        for floating in (False, True):
            with self.subTest(floating=floating):
                text = "Explain this\nKeep this line break."
                selection = object()
                self.controller._draft_selection = selection
                self.controller.handle_text_request(text, floating=floating)
                prompt.assert_called_once_with(
                    self.response, self.settings, (Provider.OPENROUTER,), voice=False, floating=floating, quick_input=None, keep_bar_open=False,
                )
                self.controller._start_text_request.assert_called_once_with(text, self.target, selection, {})
                self.assertEqual(self.controller._queued_text_requests, [])
                prompt.reset_mock()
                self.controller._start_text_request.reset_mock()

    @patch("desktop_agent.ui.voice_request_controller.prompt_for_request_keys", return_value=False)
    def test_cancel_preserves_the_typed_request_without_starting_a_worker(self, prompt):
        self.controller.handle_text_request("Keep me")
        self.controller._start_text_request.assert_not_called()
        self.assertEqual(self.controller._queued_text_requests[0][1], "Keep me")
        prompt.return_value = True
        self.controller.handle_activation()
        self.controller._start_text_request.assert_called_once_with("Keep me", self.target, None, {})

    @patch("desktop_agent.ui.voice_request_controller._PrepareWorker")
    @patch("desktop_agent.ui.voice_request_controller.prompt_for_request_keys", return_value=True)
    def test_voice_shortcut_resumes_only_after_keys_and_keeps_the_tray_hidden(self, prompt, worker):
        providers = (Provider.OPENROUTER, Provider.OPENAI)
        self.settings.missing_request_keys.return_value = providers
        self.response._hidden_to_tray = True

        def save_keys(*args, **kwargs):
            worker.assert_not_called()
            self.diagnostics.begin_request.assert_not_called()
            return True

        prompt.side_effect = save_keys
        self.controller.handle_activation()
        prompt.assert_called_once_with(
            self.response, self.settings, providers, voice=True, floating=True, quick_input=None, keep_bar_open=False,
        )
        worker.assert_called_once_with(self.service, {}, self.target)
        worker.return_value.start.assert_called_once()
        self.assertTrue(self.controller._voice_shortcut_from_tray)
        self.response.restore_from_tray.assert_not_called()

    def test_text_does_not_require_voice_key_and_development_keys_count(self):
        repository = Mock()
        repository.load.return_value = SimpleNamespace(
            selected_provider=Provider.OPENROUTER, transcription_provider=Provider.OPENAI,
        )
        runtime = Mock()
        runtime.get.side_effect = {Provider.OPENROUTER: "mock-key", Provider.OPENAI: None}.get
        secure = Mock()
        service = SettingsService(repository, secure, Mock(), runtime_secret_store=runtime)
        self.assertEqual(service.missing_request_keys(voice=False), ())
        self.assertEqual(service.missing_request_keys(voice=True), (Provider.OPENAI,))
        service.save_api_key(Provider.OPENAI, "  mock-voice-key  ")
        secure.set.assert_called_once_with(Provider.OPENAI, "mock-voice-key")
