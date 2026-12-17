"""Voice transcripts reach the live chat before the final answer."""
import os
import io
import struct
import tempfile
import unittest
import wave
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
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


if __name__ == "__main__":
    unittest.main()
