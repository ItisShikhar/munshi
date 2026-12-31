"""Early local launch and finalized continuation share a single voice request."""

import os
import unittest
from threading import Event
from unittest.mock import Mock, patch

from PySide6.QtCore import QObject, QRect, Signal
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from desktop_agent.application.desktop_action_service import DesktopActionService
from desktop_agent.application.usage_context import conversation_history_context, request_id_context
from desktop_agent.application.voice_request_service import VoiceRequestService
from desktop_agent.domain.desktop_action import RequestIntent, RequestPlan
from desktop_agent.domain.interaction import InteractionState
from desktop_agent.domain.settings import AppSettings
from desktop_agent.domain.streaming_voice import is_pointer_question, remaining_speech
from desktop_agent.domain.voice_request import VoiceRequestProfile
from desktop_agent.platform.windows.wake_listener import wake_command
from desktop_agent.ui.quick_input import QuickInput
from desktop_agent.ui.reply_reader import ReplyReader, reply_pages
from desktop_agent.ui.response_window import ResponseWindow
from desktop_agent.ui.voice_request_controller import VoiceRequestController


class LiveTranscript(QObject):
    partial = Signal(str)
    completed = Signal(str)
    has_connection = True

    def isRunning(self):
        return True

    def finish(self):
        pass

    def cancel(self):
        pass


class StreamingVoiceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    @patch("desktop_agent.agent.voice_graph.predict_local_intent", return_value=None)
    def test_local_launch_while_listening_then_plan_only_the_remainder(self, _intent):
        from langgraph.graph import StateGraph

        self.assertIsNotNone(StateGraph)
        approvals = []
        planned = []
        native = os.environ.get("MUNSHI_TEST_NATIVE_CHROME") == "1"
        if native:
            from desktop_agent.platform.windows.application_catalog import WindowsApplicationCatalog
            from desktop_agent.platform.windows.window_manager import WindowsWindowManager

            manager = WindowsWindowManager()
            manager.replace_application_catalog(WindowsApplicationCatalog(write_snapshot=False))
            self.assertEqual(manager.resolve_catalog_application_name("Chrome"), "Google Chrome")
            manager.set_action_approval(lambda action, name: approvals.append((action, name)))
        else:
            manager = Mock()
            manager.has_catalog_launch_match.side_effect = lambda name: name.casefold() == "chrome"
            manager.open_catalog_application.side_effect = lambda _name: (
                approvals.append(("Launch application", "Google Chrome")) or "Google Chrome"
            )

        class Desktop:
            _window_manager = manager
            resolve_explicit_local_command = DesktopActionService.resolve_explicit_local_command
            execute_explicit_local_command = DesktopActionService.execute_explicit_local_command

            def capture_foreground_identity(self):
                return (1, 1)

            def plan_request(self, transcript, *_args, **_kwargs):
                planned.append((transcript, request_id_context.get(), conversation_history_context.get()))
                return RequestPlan(intent=RequestIntent.CLARIFY, message="Continuation reached the test planner")

        settings = AppSettings()
        provider = settings.selected_provider
        voice_provider = settings.transcription_provider or provider
        profile = VoiceRequestProfile(
            settings.model_for(provider), settings.transcription_model_for(voice_provider),
            provider=provider, transcription_provider=voice_provider,
            pointer_animation_enabled=settings.pointer_animation_enabled,
            use_native_cursor=settings.use_native_cursor,
            screenshot_foreground_retry_count=settings.automation_limits.foreground_activation_retries,
        )
        diagnostics = Mock()
        diagnostics.request_directory.return_value = None
        cancel = Event()
        service = VoiceRequestService(
            settings_repository=Mock(load=Mock(return_value=settings)),
            secret_store=Mock(get=Mock(return_value="test key")),
            transcriber=Mock(), transcribers={voice_provider: Mock()}, diagnostics=diagnostics,
            desktop_action_handler=Desktop(), cancel_requested=cancel.is_set,
        )
        window = ResponseWindow()
        window._exit_requested = True
        bar = QuickInput(window)
        self.addCleanup(window.close)
        self.addCleanup(bar.close)
        controller = VoiceRequestController(
            service=service, cursor_session=Mock(), response_window=window, settings_window=Mock(),
            diagnostics=diagnostics, pointer_input=Mock(), audio_capture_worker_factory=Mock(),
            cancel_event=cancel, quick_input=bar,
        )
        capture = Mock(speech_detected=True, speech_active=False)
        controller._capture_worker = capture
        controller._active_profile = profile
        controller._active_request_id = "streaming-voice-test"
        controller._state = InteractionState.LISTENING
        controller._floating_voice = controller._review_voice = True
        bar.begin_voice_dictation()
        controller._sync_request_ui()
        live = LiveTranscript()
        controller._live_worker = live
        live.partial.connect(controller._on_live_partial)
        live.completed.connect(controller._on_live_completed)
        live.partial.emit("what if...")
        QTest.qWait(600)
        self.assertIsNone(controller._launch_job)
        capture.set_live_transcript.assert_called_with("what if...")

        live.partial.emit("open Chrome")
        for _ in range(30):
            QTest.qWait(100)
            if controller._launch_job is not None and controller._launch_job.done():
                break
        self.assertIsNotNone(controller._launch_job)
        self.assertEqual(controller._launch_job.result(timeout=3), "Opening Google Chrome.")
        self.assertIs(controller._state, InteractionState.LISTENING)
        capture.finish.assert_not_called()

        live.partial.emit("open Chrome and find a Rust tutorial")
        controller._on_audio_captured(b"synthetic audio")
        live.completed.emit("open Chrome and find a Rust tutorial")
        for _ in range(300):
            QTest.qWait(100)
            if controller._process_worker is None:
                break
        self.assertEqual(planned, [
            ("find a Rust tutorial", "streaming-voice-test", (
                ("user", "open Chrome"), ("assistant", "Opening Google Chrome."),
            )),
        ], diagnostics.method_calls)
        self.assertEqual(approvals, [("Launch application", "Google Chrome")])
        diagnostics.save_transcript.assert_called_with("streaming-voice-test", "open Chrome and find a Rust tutorial")

    def test_revision_and_pointer_cues(self):
        self.assertEqual(remaining_speech("Open chrome. And then search", "open Chrome"), "search")
        self.assertIsNone(remaining_speech("Open Chromium", "open Chrome"))
        self.assertIsNone(remaining_speech("Open Chrome Remote Desktop", "open Chrome"))
        for text in ("What does this mean?", "¿Qué significa esto?", "यह क्या है", "これは何", "이게 뭐"):
            self.assertTrue(is_pointer_question(text), text)

    def test_wake_prefix_and_markdown_reader_pages(self):
        self.assertEqual(wake_command("Hey Munshi, open Chrome"), (True, "open Chrome"))
        self.assertEqual(wake_command("Did you say Hey Munshi?"), (False, ""))
        table = "| A | B |\n|---|---|\n| one | two |"
        fenced = chr(96) * 3 + "js\nconst one = 1;\n\nconst two = 2;\n" + chr(96) * 3
        self.assertEqual(reply_pages("Intro\n\n" + table + "\n\n" + fenced, target=4), ["Intro", table, fenced])
        reader = ReplyReader(("Long intro. " * 70) + "\n\n" + table, dark=True, anchor=QRect(50, 50, 100, 25))
        self.addCleanup(reader.close)
        reader.show()
        self.assertTrue(reader._next.isEnabled())
        reader._next.click()
        self.assertIn("<table", reader._browser.toHtml())
        self.assertTrue(reader._previous.isEnabled())
        self.assertFalse(reader._next.isEnabled())
