"""Voice transcripts reach the live chat before the final answer."""
import os
import io
import struct
import tempfile
import unittest
import wave
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtGui import QTextCursor
from PySide6.QtWidgets import QApplication, QLabel, QPushButton

from desktop_agent.infrastructure.conversation_history import ConversationHistory
from desktop_agent.infrastructure.voice_request_diagnostics import LocalVoiceRequestDiagnostics
from desktop_agent.ui.response_window import ResponseWindow
from desktop_agent.ui.recorded_waveform import RecordedWaveform, waveform_peaks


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
