"""Voice transcripts reach the live chat before the final answer."""
import os
import io
import struct
import tempfile
import unittest
import wave
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QMimeData, QObject, QPoint, Qt, Signal
from PySide6.QtGui import QColor, QCursor, QFont, QPalette, QTextCursor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QPushButton

from desktop_agent.domain.interaction import InteractionState
from desktop_agent.domain.providers import Provider
from desktop_agent.infrastructure.conversation_history import ConversationHistory
from desktop_agent.infrastructure.voice_request_diagnostics import LocalVoiceRequestDiagnostics
from desktop_agent.ui.design_tokens import SPACING
from desktop_agent.ui.quick_input import QuickInput
from desktop_agent.ui.response_window import ResponseWindow
from desktop_agent.ui.recorded_waveform import RecordedWaveform, waveform_peaks
from desktop_agent.ui.theme import feature_color
from desktop_agent.ui.voice_request_controller import VoiceRequestController


class _PartialTranscript(QObject):
    partial = Signal(str)


def sample_recording():
    data = io.BytesIO()
    with wave.open(data, "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(16000)
        audio.writeframes(struct.pack("<800h", *([0, 4000, -12000, 2000] * 200)))
    return data.getvalue()


class VoiceTranscriptUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    @staticmethod
    def visible_messages(window):
        result = []
        for index in range(window.message_layout.count()):
            widget = window.message_layout.itemAt(index).widget()
            if widget is not None:
                result.extend(label.text() for label in widget.findChildren(QLabel, "userMessage"))
        return result

    def test_voice_transcript_appears_before_answer_without_opening_window_or_duplication(self):
        with tempfile.TemporaryDirectory() as directory:
            history = ConversationHistory(Path(directory) / "history.sqlite3")
            window = ResponseWindow(history)
            window.begin_activity("voice-1")
            conversation = history.current_id()
            self.assertEqual(history.messages(conversation), [])
            self.assertEqual(self.visible_messages(window), [])
            window.append_activity("voice-1", {"type": "transcript", "text": "Open Calculator"})
            self.assertEqual(self.visible_messages(window), ["Open Calculator"])
            self.assertFalse(window.isVisible())
            self.assertEqual(history.messages(conversation), [])
            history.append_turn(conversation, "Open Calculator", "Done")
            window._render_messages(history.messages_with_timestamps(conversation))
            self.assertEqual(self.visible_messages(window), ["Open Calculator"])
            window._exit_requested = True
            window.close()

    def test_transcript_is_published_when_diagnostics_are_disabled(self):
        with tempfile.TemporaryDirectory() as directory:
            diagnostics = LocalVoiceRequestDiagnostics(Path(directory), enabled=False)
            events = []
            diagnostics.set_activity_listener(lambda request_id, payload: events.append((request_id, payload)))
            request_id = diagnostics.begin_request()
            self.assertIsNone(diagnostics.save_transcript(request_id, "Hello"))
            self.assertIn((request_id, {"type": "transcript", "text": "Hello"}), events)
            self.assertEqual(list(Path(directory).iterdir()), [])
            diagnostics.close()

    def test_typed_transcript_event_does_not_duplicate_the_message(self):
        window = ResponseWindow()
        window.begin_activity("text-1", "Already typed")
        window.append_activity("text-1", {"type": "transcript", "text": "Already typed"})
        self.assertEqual(self.visible_messages(window), ["Already typed"])
        window._exit_requested = True
        window.close()

    def test_recording_bubble_precedes_transcript_and_has_no_playback(self):
        with tempfile.TemporaryDirectory() as directory:
            history = ConversationHistory(Path(directory) / "history.sqlite3")
            window = ResponseWindow(history)
            recording = sample_recording()
            self.assertTrue(waveform_peaks(recording))
            window.begin_activity("voice-2", audio_wav=recording)
            conversation = history.current_id()
            self.assertEqual(history.messages(conversation), [])
            self.assertEqual(self.visible_messages(window), ["Transcribing..."])
            rows = [window.message_layout.itemAt(i).widget() for i in range(window.message_layout.count())]
            voice_row = next(row for row in rows if row and row.findChild(RecordedWaveform))
            waveform = voice_row.findChild(RecordedWaveform)
            self.assertFalse(waveform.findChildren(QPushButton))
            window.append_activity("voice-2", {"type": "transcript", "text": "Open Calculator"})
            self.assertEqual(self.visible_messages(window), ["Open Calculator"])
            rows = [window.message_layout.itemAt(i).widget() for i in range(window.message_layout.count())]
            self.assertTrue(any(row and row.findChild(RecordedWaveform) for row in rows))
            self.assertFalse(window.isVisible())
            self.assertEqual(history.messages(conversation), [])
            history.append_turn(conversation, "Open Calculator", "Done")
            window._render_messages(history.messages_with_timestamps(conversation))
            self.assertEqual(self.visible_messages(window), ["Open Calculator"])
            window._exit_requested = True
            window.close()

    def test_recording_is_saved_only_with_local_diagnostics_enabled(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            recording = sample_recording()
            diagnostics = LocalVoiceRequestDiagnostics(root, enabled=True)
            request_id = diagnostics.begin_request()
            self.assertTrue(diagnostics.queue_audio_recording(request_id, recording))
            diagnostics.record_event(request_id, "request_completed")
            diagnostics.close()
            self.assertEqual((root / request_id / "audio.wav").read_bytes(), recording)
            disabled_root = root / "disabled"
            disabled_root.mkdir()
            disabled = LocalVoiceRequestDiagnostics(disabled_root, enabled=False)
            disabled_id = disabled.begin_request()
            self.assertFalse(disabled.queue_audio_recording(disabled_id, recording))
            disabled.close()
            self.assertEqual(list(disabled_root.iterdir()), [])

    def test_live_updates_replace_partial_text_and_discard_without_history(self):
        with tempfile.TemporaryDirectory() as directory:
            history = ConversationHistory(Path(directory) / "history.sqlite3")
            window = ResponseWindow(history)
            window.update_live_voice_transcript("live-1", "Open")
            window.update_live_voice_transcript("live-1", "Open Calculator")
            self.assertEqual(self.visible_messages(window), ["Open Calculator"])
            window.begin_activity("live-1", audio_wav=sample_recording())
            self.assertEqual(self.visible_messages(window), ["Open Calculator"])
            window.append_activity("live-1", {"type": "transcript", "text": "Open the Calculator"})
            self.assertEqual(self.visible_messages(window), ["Open the Calculator"])
            window.discard_live_voice("live-1")
            self.assertEqual(self.visible_messages(window), [])
            self.assertEqual(history.list_conversations(), [])
            window._exit_requested = True
            window.close()

    def test_partial_transcript_remains_visible_while_finishing(self):
        window = ResponseWindow()
        window.request_input.setPlainText("Existing draft")
        window.set_task_active(True, recording=True)
        window.set_voice_transcript("Hello testing")
        window.set_task_active(False, recording=False, finishing_recording=True)
        self.assertEqual(window.request_input.toPlainText(), "Existing draft Hello testing")
        self.assertFalse(window.request_input.isReadOnly())
        window.set_task_active(False)
        self.assertFalse(window.request_input.isReadOnly())
        window._exit_requested = True
        window.close()

    @patch("desktop_agent.ui.voice_request_controller._ReviewTranscriptionWorker")
    @patch("desktop_agent.ui.voice_request_controller._PrepareWorker")
    def test_bar_mic_keeps_dictation_in_place_without_activating_chat(self, prepare, review):
        window = ResponseWindow()
        window._exit_requested = True
        self.addCleanup(window.close)
        window.set_microphone_available(True)
        window.request_input.setPlainText("Keep this chat draft")
        window.resize(700, 500)
        window.show()
        bar = QuickInput(window)
        self.addCleanup(bar.close)
        bar.editor.setPlainText("Please")
        bar.show_input()
        self.app.processEvents()
        original_geometry = window.geometry()
        dock_position = bar.pos()
        bar_size = bar.size()
        dock_center = bar.x() + bar.width() / 2
        cursor_position = QCursor.pos()

        settings = Mock()
        settings.microphone_test_is_running.return_value = False
        diagnostics = Mock()
        diagnostics.begin_request.return_value = "floating-voice"
        capture = Mock()
        cursor_session = Mock()
        controller = VoiceRequestController(
            service=Mock(), cursor_session=cursor_session, response_window=window,
            settings_window=settings, diagnostics=diagnostics,
            pointer_input=Mock(position=Mock(return_value=(0, 0))),
            audio_capture_worker_factory=Mock(return_value=capture), quick_input=bar,
        )
        bar.microphone_requested.connect(controller.handle_floating_microphone_request)
        submitted = []
        bar.text_submitted.connect(submitted.append)

        with patch.object(window, "show_voice_capture", wraps=window.show_voice_capture) as show_chat:
            bar._mic.click()
            self.assertTrue(bar.isVisible())
            prepare.return_value.start.assert_called_once()
            profile = SimpleNamespace(provider=Provider.OPENAI, model_id="model", audio_input_device=None)
            controller._on_request_prepared(profile)
            controller._on_microphone_ready()
            show_chat.assert_not_called()

        self.assertEqual(bar._mic.accessibleName(), "Stop dictation")
        self.assertEqual(bar._mic.property("munshiTooltip"), "Stop dictation")
        self.assertEqual(bar._mic.property("munshiTooltipShortcut"), "Esc")
        self.assertFalse(bar._mic.icon().isNull())
        capture.set_manual_finish.assert_called_once_with(False)
        partial = _PartialTranscript()
        partial.partial.connect(controller._on_live_partial)
        controller._live_worker = partial
        partial.partial.emit("draft a short")
        partial.partial.emit("draft a short email about tomorrow's meeting " * 4)
        partial.partial.emit("")
        self.assertTrue(bar.editor.toPlainText().startswith("Please draft a short email"))
        bar._width_animation.setCurrentTime(bar._width_animation.duration())
        self.app.processEvents()
        self.assertTrue(bar.editor.toPlainText().startswith("Please draft a short email"))
        self.assertGreater(bar.height(), bar_size.height())
        self.assertGreater(bar.width(), bar_size.width())
        self.assertEqual(bar.y(), dock_position.y())
        self.assertAlmostEqual(bar.x() + bar.width() / 2, dock_center, delta=0.5)
        self.assertTrue(bar._send.isEnabled())
        bar.editor.setFocus()
        QTest.keyClick(bar.editor, Qt.Key.Key_Escape)
        capture.finish.assert_called_once()
        self.assertFalse(bar._send.isEnabled())
        self.assertTrue(bar.isVisible())
        self.assertFalse(bar._mic.isEnabled())
        partial.partial.emit("")
        self.assertTrue(bar.editor.toPlainText().startswith("Please draft a short email"))
        self.assertEqual(bar.editor.placeholderText(), "")

        controller._live_worker = None
        audio = sample_recording()
        controller._on_audio_captured(audio)
        review.assert_called_once_with(controller._service, profile, audio)
        controller._finish_voice_review("draft a short email about tomorrow's meeting")
        self.app.processEvents()
        self.assertEqual(bar.editor.toPlainText(), "Please draft a short email about tomorrow's meeting")
        self.assertEqual(bar._mic.accessibleName(), "Ask with voice")
        self.assertEqual(bar._mic.property("munshiTooltip"), "Ask with voice")
        self.assertTrue(bar._send.isEnabled())
        self.assertTrue(bar._send.isVisible())
        self.assertTrue(bar.isVisible())
        self.assertEqual(bar.y(), dock_position.y())
        self.assertAlmostEqual(bar.x() + bar.width() / 2, dock_center, delta=0.5)
        self.assertEqual(window.request_input.toPlainText(), "Keep this chat draft")
        self.assertEqual(window.geometry(), original_geometry)
        self.assertTrue(window.isVisible())
        self.assertFalse(window.isActiveWindow())
        self.assertEqual(QCursor.pos(), cursor_position)
        self.assertEqual(submitted, [])
        self.assertEqual(cursor_session.mock_calls, [])

    def test_bar_send_finishes_dictation_and_submits_final_words_once(self):
        for draft, transcription_failed in (("", False), ("Please ", False), ("", True)):
            with self.subTest(draft=draft, transcription_failed=transcription_failed):
                window = ResponseWindow()
                window._exit_requested = True
                self.addCleanup(window.close)
                bar = QuickInput(window)
                self.addCleanup(bar.close)
                bar.editor.setPlainText(draft)
                bar.show_input(activate=False)
                controller = VoiceRequestController(
                    service=Mock(), cursor_session=Mock(), response_window=window,
                    settings_window=Mock(), diagnostics=Mock(), pointer_input=Mock(),
                    audio_capture_worker_factory=Mock(), quick_input=bar,
                )
                bar.dictation_send_requested.connect(controller.handle_floating_dictation_send)
                typed_submit = Mock()
                bar.text_submitted.connect(typed_submit)
                controller._start_review_transcription = Mock()
                controller._start_voice_processing = Mock()
                profile = SimpleNamespace(provider=Provider.OPENAI)
                controller._active_profile = profile
                controller._active_request_id = "voice-request"
                controller._capture_worker = Mock(speech_detected=True)
                controller._floating_voice = True
                controller._review_voice = True
                controller._state = InteractionState.LISTENING
                bar.begin_voice_dictation()
                controller._sync_request_ui()
                self.assertFalse(bar._send.isEnabled())

                partial = _PartialTranscript()
                partial.partial.connect(controller._on_live_partial)
                controller._live_worker = partial
                partial.partial.emit("open the")
                controller._live_worker = None
                self.assertTrue(bar._send.isEnabled())
                self.assertTrue(bar._send.isVisible())

                QTest.mouseClick(bar._send, Qt.MouseButton.LeftButton)
                QTest.mouseClick(bar._send, Qt.MouseButton.LeftButton)
                controller._capture_worker.finish.assert_called_once()
                self.assertFalse(bar._send.isEnabled())
                self.assertEqual(bar.editor.toPlainText(), draft + "open the")
                audio = sample_recording()
                controller._on_audio_captured(audio)
                controller._start_voice_processing.assert_not_called()
                typed_submit.assert_not_called()

                if transcription_failed:
                    controller._review_transcription_failed("Could not transcribe")
                    self.assertEqual(bar.editor.toPlainText(), "open the")
                    self.assertTrue(bar._send.isEnabled())
                    controller._start_voice_processing.assert_not_called()
                else:
                    controller._finish_voice_review("open the Calculator")
                    controller._start_voice_processing.assert_called_once_with(
                        profile, audio, "voice-request", draft + "open the Calculator",
                    )
                    self.assertEqual(bar.editor.toPlainText(), "")
                    self.assertTrue(bar._spinner.isVisible())
                    self.assertTrue(controller._floating_text_running)
                self.assertFalse(window.isVisible())

    def test_silence_sends_finalized_dictation_in_either_composer(self):
        for floating, draft in ((True, ""), (False, ""), (True, "Keep this draft")):
            with self.subTest(floating=floating, draft=draft):
                window = ResponseWindow()
                window._exit_requested = True
                bar = QuickInput(window)
                self.addCleanup(window.close)
                self.addCleanup(bar.close)
                controller = VoiceRequestController(
                    service=Mock(), cursor_session=Mock(), response_window=window,
                    settings_window=Mock(), diagnostics=Mock(), pointer_input=Mock(),
                    audio_capture_worker_factory=Mock(), quick_input=bar,
                )
                controller._start_review_transcription = Mock()
                controller._start_voice_processing = Mock()
                profile = SimpleNamespace(provider=Provider.OPENAI)
                controller._active_profile = profile
                controller._active_request_id = "voice-request"
                controller._floating_voice = floating
                controller._review_voice = True
                controller._state = InteractionState.LISTENING

                composer = bar if floating else window
                editor = bar.editor if floating else window.request_input
                editor.setPlainText(draft)
                if floating:
                    bar.begin_voice_dictation()
                controller._sync_request_ui()
                composer.set_voice_transcript("Open Calc")
                audio = sample_recording()
                controller._on_audio_captured(audio)
                self.assertTrue(editor.toPlainText().endswith("Open Calc"))
                self.assertEqual(editor.placeholderText(), "")
                controller._start_voice_processing.assert_not_called()
                controller._finish_voice_review("Open Calculator")

                if draft:
                    controller._start_voice_processing.assert_not_called()
                    self.assertEqual(editor.toPlainText(), "Keep this draft Open Calculator")
                else:
                    controller._start_voice_processing.assert_called_once_with(
                        profile, audio, "voice-request", "Open Calculator",
                    )
                    self.assertFalse(editor.toPlainText())
                    self.assertEqual(controller._floating_text_running, floating)
                    self.assertEqual(self.visible_messages(window), ["Open Calculator"])

    def test_bar_send_appears_with_a_draft_and_preserves_multiline_shortcuts(self):
        window = ResponseWindow()
        window._exit_requested = True
        self.addCleanup(window.close)
        bar = QuickInput(window)
        self.addCleanup(bar.close)
        submitted = []
        bar.text_submitted.connect(submitted.append)
        bar.show_input()

        self.assertTrue(bar._send.isHidden())
        QTest.keyClicks(bar.editor, "  ")
        self.assertTrue(bar._send.isHidden())
        QTest.keyClick(bar.editor, Qt.Key.Key_Return)
        self.assertEqual(submitted, [])
        bar.editor.clear()
        QTest.keyClicks(bar.editor, "First line")
        self.assertTrue(bar._send.isVisible())
        self.assertEqual(bar._send.property("munshiTooltip"), "Send message")
        QTest.keyClick(bar.editor, Qt.Key.Key_Return, Qt.KeyboardModifier.ShiftModifier)
        QTest.keyClicks(bar.editor, "Second line")
        self.assertEqual(bar.editor.toPlainText(), "First line\nSecond line")
        self.assertEqual(submitted, [])

        bar.set_text_pending(True)
        self.assertTrue(bar._send.isHidden())
        self.assertTrue(bar._spinner.isVisible())
        bar.set_text_pending(False)
        self.assertTrue(bar._send.isVisible())
        QTest.keyClick(bar.editor, Qt.Key.Key_Return)
        self.assertEqual(submitted, ["First line\nSecond line"])
        bar.show_input()
        self.assertTrue(bar._send.isHidden())

    @patch("desktop_agent.ui.quick_input.reduce_motion", return_value=False)
    def test_bar_opens_compact_and_expands_on_text_field_focus(self, _reduce_motion):
        window = ResponseWindow()
        window._exit_requested = True
        self.addCleanup(window.close)
        bar = QuickInput(window)
        self.addCleanup(bar.close)
        bar.show_input(activate=False)
        self.app.processEvents()
        self.assertEqual(bar.editor.placeholderText(), "Control your computer")
        self.assertEqual(bar._mic.property("munshiTooltipShortcut"), "Double-tap Left Ctrl")
        self.assertEqual(bar.width(), SPACING.quick_input_idle_width)

        bar.show_input()
        QTest.qWait(30)
        bar._close.setFocus()
        QTest.qWait(30)
        animation = bar._width_animation
        animation.setCurrentTime(animation.duration())
        self.assertEqual(bar.width(), SPACING.quick_input_idle_width)
        QTest.mouseClick(bar.editor.viewport(), Qt.MouseButton.LeftButton)
        self.assertTrue(bar.editor.hasFocus())
        self.app.processEvents()
        animation.setCurrentTime(animation.duration() // 2)
        self.assertGreater(bar.width(), SPACING.quick_input_idle_width)
        self.assertLess(bar.width(), SPACING.quick_input_width)
        animation.setCurrentTime(animation.duration())
        self.assertEqual(bar.width(), SPACING.quick_input_width)

        bar._close.setFocus()
        self.app.processEvents()
        animation.setCurrentTime(animation.duration())
        self.assertEqual(bar.width(), SPACING.quick_input_idle_width)

    @patch("desktop_agent.ui.quick_input.reduce_motion", return_value=False)
    def test_bar_buttons_work_without_resizing_on_mouse_press(self, _reduce_motion):
        window = ResponseWindow()
        window._exit_requested = True
        window._microphone_available = True
        self.addCleanup(window.close)
        bar = QuickInput(window)
        self.addCleanup(bar.close)
        voice_requests = []
        bar.microphone_requested.connect(lambda: voice_requests.append(bar.width()))
        bar.show_input(activate=False)
        bar.activateWindow()
        QTest.qWait(30)

        for button in (bar._mic, bar._close):
            with self.subTest(button=button.accessibleName()):
                self.assertEqual(bar.width(), SPACING.quick_input_idle_width)
                self.assertFalse(bar.editor.hasFocus())
                QTest.mousePress(button, Qt.MouseButton.LeftButton)
                QTest.qWait(40)
                self.assertEqual(bar.width(), SPACING.quick_input_idle_width)
                QTest.mouseRelease(button, Qt.MouseButton.LeftButton)

        self.assertEqual(voice_requests, [SPACING.quick_input_idle_width])
        self.assertFalse(bar.isVisible())

    @patch("desktop_agent.ui.quick_input.reduce_motion", return_value=False)
    def test_bar_expands_before_wrapping_and_shrinks_for_short_text(self, _reduce_motion):
        window = ResponseWindow()
        window._exit_requested = True
        self.addCleanup(window.close)
        bar = QuickInput(window)
        self.addCleanup(bar.close)
        bar.show_input()
        self.app.processEvents()

        QTest.qWait(30)
        bar._width_animation.setCurrentTime(bar._width_animation.duration())
        self.app.processEvents()
        self.assertEqual(bar.width(), SPACING.quick_input_width)
        docked = bar.pos()
        base_height = bar.height()
        center = bar.x() + bar.width() / 2
        bar.editor.setPlainText("A draft long enough to wrap at the normal width. " * 3)
        self.assertEqual(bar.height(), base_height)
        animation = bar._width_animation
        animation.setCurrentTime(animation.duration() // 2)
        self.assertGreater(bar.width(), SPACING.quick_input_width)
        self.assertLess(bar.width(), SPACING.quick_input_expanded_width)
        self.assertAlmostEqual(bar.x() + bar.width() / 2, center, delta=0.5)
        animation.setCurrentTime(animation.duration())
        self.app.processEvents()
        self.assertEqual(bar.width(), SPACING.quick_input_expanded_width)
        growth_per_side = (SPACING.quick_input_expanded_width - SPACING.quick_input_width) // 2
        self.assertEqual(bar.x(), docked.x() - growth_per_side)
        self.assertEqual(bar.y(), docked.y())
        self.assertGreater(bar.height(), base_height)

        bar.editor.setPlainText("Short draft")
        self.assertEqual(bar.width(), SPACING.quick_input_expanded_width)
        animation.setCurrentTime(animation.duration() // 2)
        self.assertGreater(bar.width(), SPACING.quick_input_width)
        self.assertLess(bar.width(), SPACING.quick_input_expanded_width)
        self.assertAlmostEqual(bar.x() + bar.width() / 2, center, delta=0.5)
        animation.setCurrentTime(animation.duration())
        self.app.processEvents()
        self.assertEqual(bar.width(), SPACING.quick_input_width)
        self.assertEqual(bar.height(), base_height)
        self.assertEqual(bar.pos(), docked)
        self.assertLess(bar.editor.geometry().right(), bar._controls.geometry().left())

        bounds = bar._dock_area(bar._dock_screen)
        for edge_x in (bounds.left(), bounds.right() + 1 - bar.width()):
            with self.subTest(edge_x=edge_x):
                bar._dock(bar._dock_screen, edge_x)
                bar.editor.setPlainText("Long draft " * 10)
                animation.setCurrentTime(animation.duration())
                self.app.processEvents()
                self.assertTrue(bounds.contains(bar.geometry()))
                bar.editor.clear()
                animation.setCurrentTime(animation.duration())
                self.app.processEvents()
                self.assertEqual(bar.x(), edge_x)

    @patch("desktop_agent.ui.quick_input.reduce_motion", return_value=False)
    def test_bar_keeps_first_line_visible_during_growth(self, _reduce_motion):
        window = ResponseWindow()
        window._exit_requested = True
        self.addCleanup(window.close)
        bar = QuickInput(window)
        self.addCleanup(bar.close)
        bar.show_input()
        self.app.processEvents()

        animation = bar._width_animation
        scrollbar = bar.editor.verticalScrollBar()
        for manual_break in (True, False):
            with self.subTest(manual_break=manual_break):
                bar.editor.clear()
                animation.setCurrentTime(animation.duration())
                self.app.processEvents()
                one_line_height = bar.height()
                QTest.keyClicks(bar.editor, "First line")
                if manual_break:
                    QTest.keyClick(bar.editor, Qt.Key.Key_Return, Qt.KeyboardModifier.ShiftModifier)
                    QTest.keyClicks(bar.editor, "Second line")
                else:
                    QTest.keyClicks(bar.editor, " followed by enough text to wrap onto another line.")
                self.assertEqual(scrollbar.value(), scrollbar.minimum())
                animation.setCurrentTime(animation.duration() // 2)
                self.app.processEvents()
                self.assertEqual(scrollbar.value(), scrollbar.minimum())
                animation.setCurrentTime(animation.duration())
                self.app.processEvents()
                self.assertEqual(scrollbar.value(), scrollbar.minimum())

                self.assertGreater(bar.height(), one_line_height)
                self.assertEqual(bar.editor.x(), SPACING.quick_input_left_padding)
                self.assertEqual(bar.width() - bar.editor.geometry().right() - 1, SPACING.quick_input_left_padding)
                self.assertLess(bar.editor.geometry().bottom(), bar._controls.geometry().top())
                self.assertTrue(bar._send.isVisible())
                self.assertTrue(bar._mic.isVisible())
                self.assertTrue(bar._close.isVisible())
                viewport = bar.editor.viewport().rect()
                first_line = QTextCursor(bar.editor.document())
                self.assertTrue(viewport.contains(bar.editor.cursorRect(first_line).center()))
                self.assertTrue(viewport.contains(bar.editor.cursorRect().center()))

    @patch("desktop_agent.ui.quick_input.reduce_motion", return_value=False)
    def test_bar_keeps_the_last_wrapped_row_visible_below_the_height_limit(self, _reduce_motion):
        window = ResponseWindow()
        window._exit_requested = True
        self.addCleanup(window.close)
        bar = QuickInput(window)
        self.addCleanup(bar.close)
        bar.show_input()
        self.app.processEvents()
        editor = bar.editor
        prefix = "edfergergerg\n"
        word = "edferfergergerg"

        for count in (19, 44, 19, 44):
            editor.setPlainText(prefix + word * count + "gy")
            bar._width_animation.setCurrentTime(bar._width_animation.duration())
            editor.moveCursor(QTextCursor.MoveOperation.End)
            QTest.qWait(30)
            self.assertFalse(bar._draft_can_scroll)
            self.assertTrue(editor.viewport().rect().contains(editor.cursorRect()))

    @patch("desktop_agent.ui.quick_input.reduce_motion", return_value=False)
    def test_bar_keeps_last_row_visible_after_repeated_paste(self, _reduce_motion):
        window = ResponseWindow()
        window._exit_requested = True
        self.addCleanup(window.close)
        bar = QuickInput(window)
        self.addCleanup(bar.close)
        bar.show_input()
        QTest.qWait(30)
        bounds = bar._dock_area(bar._dock_screen)
        bounds.setHeight(218)
        mime = QMimeData()
        mime.setText("edfergergerg" * 5 + " ")
        editor = bar.editor
        with patch.object(bar, "_dock_area", return_value=bounds):
            for _ in range(16):
                editor.insertFromMimeData(mime)
                bar._width_animation.setCurrentTime(bar._width_animation.duration())
                QTest.qWait(20)
                self.assertTrue(editor.viewport().rect().contains(editor.cursorRect()))
            self.assertTrue(bar._draft_can_scroll)
            self.assertEqual(bar.height(), bounds.height())
            self.assertFalse(editor.horizontalScrollBar().isVisible())

    @patch("desktop_agent.ui.quick_input.reduce_motion", return_value=True)
    def test_bar_grows_using_actual_line_heights_with_mixed_scripts(self, _reduce_motion):
        window = ResponseWindow()
        window._exit_requested = True
        self.addCleanup(window.close)
        bar = QuickInput(window)
        self.addCleanup(bar.close)
        bar.show_input()
        font = QFont("Segoe UI")
        font.setPixelSize(13)
        editor = bar.editor
        editor.setFont(font)
        bounds = bar._dock_area(bar._dock_screen)
        bounds.setHeight(550)
        mime = QMimeData()
        mime.setText("Long line with 日本語 हिन्दी café and more text. ")

        with patch.object(bar, "_dock_area", return_value=bounds):
            for _ in range(34):
                editor.insertFromMimeData(mime)
                QTest.qWait(20)
                self.assertTrue(editor.viewport().rect().contains(editor.cursorRect()))
            self.assertTrue(bar._draft_can_scroll)
            self.assertEqual(bar.height(), bounds.height())

    @patch("desktop_agent.ui.quick_input.reduce_motion", return_value=False)
    def test_grabbing_bar_freezes_width_and_preserves_pointer_offset(self, _reduce_motion):
        window = ResponseWindow()
        window._exit_requested = True
        self.addCleanup(window.close)
        bar = QuickInput(window)
        self.addCleanup(bar.close)
        bar.show_input(activate=False)
        bar.editor.setPlainText("A wrapped draft " * 10)
        animation = bar._width_animation
        animation.setCurrentTime(animation.duration() // 2)
        self.assertGreater(bar.width(), SPACING.quick_input_idle_width)
        self.assertLess(bar.width(), SPACING.quick_input_expanded_width)

        original = bar.geometry()
        point = bar.mapToGlobal(QPoint(10, 2))
        bar._begin_drag(point)
        bar.editor.clear()
        QTest.qWait(30)
        self.assertEqual(bar.pos(), original.topLeft())
        self.assertEqual(bar.width(), original.width())
        self.assertEqual(animation.state(), animation.State.Stopped)

        moved = point + QPoint(25, 0)
        bar._drag_to(moved)
        self.assertEqual(bar.x(), original.x() + 25)
        self.assertEqual(bar.width(), original.width())

    def test_bar_tint_and_outline_brighten_when_the_textbox_has_focus(self):
        window = ResponseWindow()
        window._exit_requested = True
        self.addCleanup(window.close)
        bar = QuickInput(window)
        self.addCleanup(bar.close)

        for dark in (True, False):
            with self.subTest(dark=dark):
                window._dark = dark
                bar.show_input()
                self.app.processEvents()
                bar._close.setFocus()
                self.app.processEvents()
                self.assertFalse(bar.editor.hasFocus())
                idle = bar.grab().toImage()
                QTest.mouseClick(bar.editor.viewport(), Qt.MouseButton.LeftButton)
                self.app.processEvents()
                self.assertTrue(bar.editor.hasFocus())
                focused = bar.grab().toImage()
                for x, y in ((18, 8), (idle.width() // 2, 0)):
                    self.assertGreater(focused.pixelColor(x, y).lightness(), idle.pixelColor(x, y).lightness())

    @patch("desktop_agent.ui.quick_input.reduce_motion", return_value=True)
    def test_bar_caps_long_drafts_at_the_screen_edge_and_can_scroll(self, _reduce_motion):
        window = ResponseWindow()
        window._exit_requested = True
        self.addCleanup(window.close)
        bar = QuickInput(window)
        self.addCleanup(bar.close)
        bar.show_input()
        scrollbar = bar.editor.verticalScrollBar()
        self.assertFalse(scrollbar.isVisible())
        bar.editor.setPlainText("Line of text\n" * 250 + "Last line with descenders: gyp")
        self.app.processEvents()
        self.assertTrue(scrollbar.isVisible())
        self.assertEqual(scrollbar.width(), 6)
        bounds = bar._dock_area(bar._dock_screen)
        self.assertEqual(bar.geometry().bottom(), bounds.bottom())
        self.assertLess(bar.editor.geometry().bottom(), bar._controls.geometry().top())
        self.assertEqual(bar._controls.geometry().bottom(), bar.height() - SPACING.quick_input_padding - 1)
        self.assertGreater(bar.editor.height(), 5 * bar.editor.fontMetrics().lineSpacing())
        bar.editor.moveCursor(QTextCursor.MoveOperation.End)
        self.assertGreater(bar.editor.verticalScrollBar().value(), 0)
        viewport = bar.editor.viewport().rect()
        self.assertEqual((viewport.height() - 1) % bar.editor.fontMetrics().height(), 0)
        self.assertTrue(viewport.contains(bar.editor.cursorRect()))

        bar.editor.insertPlainText("\nAppended last line: gyp")
        self.app.processEvents()
        self.assertTrue(bar.editor.viewport().rect().contains(bar.editor.cursorRect()))
        scrollbar = bar.editor.verticalScrollBar()
        for value, edge_opacity in (
            (scrollbar.minimum(), (255, 0)),
            ((scrollbar.minimum() + scrollbar.maximum()) // 2, (0, 0)),
            (scrollbar.maximum(), (0, 255)),
        ):
            scrollbar.setValue(value)
            self.app.processEvents()
            self.assertEqual(scrollbar.value(), value)
            self.assertTrue(bar._editor_fade.isEnabled())
            stops = bar._editor_fade.opacityMask().gradient().stops()
            self.assertEqual((stops[0][1].alpha(), stops[-1][1].alpha()), edge_opacity)

        for dark in (True, False):
            window._dark = dark
            bar.show_input()
            selection = bar.editor.palette().color(QPalette.ColorRole.Highlight)
            self.assertEqual(selection, QColor(feature_color("quick_input_selection", dark)))
            self.assertTrue(scrollbar.isVisible())

        bar.editor.setPlainText("Short draft")
        self.app.processEvents()
        self.assertFalse(scrollbar.isVisible())
        self.assertFalse(bar._editor_fade.isEnabled())

    def test_text_request_stops_from_the_send_button(self):
        window = ResponseWindow()
        self.addCleanup(window.close)
        window._exit_requested = True
        window.set_microphone_available(True)
        window.set_busy_behavior_provider(lambda: "queue")
        submitted, queued, stopped = [], [], []

        def start(text):
            submitted.append(text)
            window.set_task_active(True)

        def stop():
            stopped.append(True)
            window.set_task_active(False, stopping=True)

        window.immediate_text_submitted.connect(start)
        window.text_request_submitted.connect(queued.append)
        window.stop_requested.connect(stop)

        window.request_input.setPlainText("Find Downloads")
        window.queue_button.click()
        self.assertEqual(submitted, ["Find Downloads"])
        self.assertEqual(window.queue_button.objectName(), "stopRequestButton")
        self.assertEqual(window.queue_button.accessibleName(), "Stop current task")
        self.assertEqual(window.microphone_button.objectName(), "microphoneButton")
        self.assertFalse(window.microphone_button.isEnabled())

        window.request_input.setPlainText("Find my latest download too")
        self.assertEqual(window.queue_button.accessibleName(), "Send message")
        window.queue_button.click()
        self.assertEqual(queued, ["Find my latest download too"])
        self.assertEqual(window.queue_button.accessibleName(), "Stop current task")

        window.queue_button.click()
        self.assertEqual(stopped, [True])
        self.assertEqual(window.queue_button.accessibleName(), "Stopping current task")
        self.assertFalse(window.queue_button.isEnabled())
        window.set_task_active(False)
        self.assertEqual(window.queue_button.accessibleName(), "Send message")
        self.assertTrue(window.microphone_button.isEnabled())

    def test_recording_keeps_composer_height_and_restores_existing_draft(self):
        window = ResponseWindow()
        window.resize(1000, 700)
        window.show()
        self.app.processEvents()
        window.request_input.setPlainText("An unsent draft")
        original_height = window.composer_stack.composer.height()
        window.set_task_active(True, recording=True)
        self.app.processEvents()
        self.assertEqual(window.composer_stack.composer.height(), original_height)
        self.assertFalse(window.request_input.isHidden())
        self.assertFalse(window.voice_waveform.isHidden())
        self.assertFalse(window.microphone_button.isHidden())
        self.assertEqual(window.microphone_button.objectName(), "stopRequestButton")
        self.assertTrue(window.queue_button.isHidden())
        self.assertTrue(window.approval_mode_button.isHidden())
        self.assertTrue(window.screen_area_button.isHidden())
        self.assertFalse(window.request_input.isReadOnly())
        window.set_voice_transcript("Open calculator")
        self.assertEqual(window.request_input.toPlainText(), "An unsent draft Open calculator")
        window._queue_request()
        self.assertEqual(window.request_input.toPlainText(), "An unsent draft Open calculator")
        window.set_task_active(True, recording=False)
        self.assertEqual(window.request_input.toPlainText(), "An unsent draft")
        self.assertFalse(window.request_input.isReadOnly())
        self.assertFalse(window.queue_button.isHidden())
        window._exit_requested = True
        window.close()

    def test_contextual_revisions_update_untouched_words_after_manual_edit(self):
        window = ResponseWindow()
        editor = window.request_input
        window.set_task_active(True, recording=True)
        window.set_voice_transcript("Open the calender and show today")
        cursor = editor.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        cursor.movePosition(QTextCursor.MoveOperation.PreviousWord, QTextCursor.MoveMode.KeepAnchor)
        editor.setTextCursor(cursor)
        editor.insertPlainText("tomorrow")
        window.set_voice_transcript("Open the calendar and show today at noon")
        self.assertEqual(editor.toPlainText(), "Open the calendar and show tomorrow at noon")
        window.set_task_active(False, finishing_recording=True)
        window.finish_voice_transcript("Open the calendar and show today at noon.")
        self.assertEqual(editor.toPlainText(), "Open the calendar and show tomorrow at noon.")
        window._exit_requested = True
        window.close()

    def test_dictation_keeps_a_caret_and_accepts_typing_after_stop(self):
        window = ResponseWindow()
        editor = window.request_input
        window.set_task_active(True, recording=True)
        window.set_voice_transcript("The calculator")
        self.assertFalse(editor.textCursor().hasSelection())
        self.assertEqual(editor.textCursor().position(), len("The calculator"))
        window.set_voice_transcript("The calculator without shortcuts")
        self.assertFalse(editor.textCursor().hasSelection())
        window.set_task_active(False, finishing_recording=True)
        editor.insertPlainText(" please")
        window.finish_voice_transcript("Calculator without shortcuts")
        window.set_task_active(False)
        self.assertFalse(editor.textCursor().hasSelection())
        for character in " now":
            editor.insertPlainText(character)
        self.assertEqual(editor.toPlainText(), "Calculator without shortcuts please now")
        window._exit_requested = True
        window.close()

    def test_manual_edits_survive_live_and_final_dictation(self):
        window = ResponseWindow()
        editor = window.request_input
        window.set_task_active(True, recording=True)
        editor.insertPlainText("Please")
        window.set_voice_transcript("open paint")
        cursor = editor.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        cursor.movePosition(QTextCursor.MoveOperation.PreviousWord, QTextCursor.MoveMode.KeepAnchor)
        editor.setTextCursor(cursor)
        editor.insertPlainText("Calculator")

        window.set_voice_transcript("open paint and show history")
        window.set_task_active(False, finishing_recording=True)
        window.finish_voice_transcript("open paint and show history")
        window.set_task_active(False)

        self.assertEqual(editor.toPlainText(), "Please open Calculator and show history")
        window._exit_requested = True
        window.close()

    def test_screen_area_icon_has_state_specific_custom_tooltip(self):
        window = ResponseWindow()
        button = window.screen_area_button
        self.assertEqual(button.text(), "")
        self.assertFalse(button.icon().isNull())
        self.assertEqual(button.property("munshiTooltip"), "Select screen area")
        window.set_screen_area_selected(True)
        self.assertEqual(button.text(), "")
        self.assertEqual(button.property("munshiTooltip"), "Remove selected area")
        self.assertEqual(button.accessibleName(), "Remove selected area")
        window._exit_requested = True
        window.close()


if __name__ == "__main__":
    unittest.main()
