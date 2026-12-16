"""Voice activation preserves tray visibility and conversation history."""
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from desktop_agent.domain.voice_request import VoiceAnswer
from desktop_agent.infrastructure.conversation_history import ConversationHistory
from desktop_agent.ui.response_window import ResponseWindow
from desktop_agent.ui.system_tray import MunshiSystemTray


class TrayVoiceHistoryTests(unittest.TestCase):
    def test_voice_capture_stays_hidden_and_answer_survives_restore(self):
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as folder:
            history = ConversationHistory(Path(folder) / "history.sqlite3")
            window = ResponseWindow(history)
            window.enable_system_tray(lambda: True)
            window.show()
            QTest.qWait(50)
            window.close()
            self.assertTrue(window._hidden_to_tray)
            self.assertFalse(window.isVisible())
            self.assertFalse(window.show_voice_capture())
            self.assertFalse(window.isVisible())
            window.dismiss_voice_capture()
            conversation = history.ensure_current()
            window.begin_activity("request-1")
            history.append_turn(conversation, "Where is Calculator?", "Open Start.")
            window.show_answer(VoiceAnswer(transcript="Where is Calculator?", answer="Open Start."))
            self.assertFalse(window.isVisible())
            self.assertEqual(history.messages(conversation), [("user", "Where is Calculator?"), ("assistant", "Open Start.")])
            window.restore_from_tray()
            self.assertTrue(window.isVisible())
            self.assertEqual(window.conversation_list.count(), 1)
            self.assertIn("Open Start.", window.answer_text.toPlainText())
            window._exit_requested = True
            window.close()
            app.processEvents()

    def test_tray_voice_action_does_not_restore_window(self):
        window = SimpleNamespace(microphone_requested=Mock(), show_workspace=Mock(), restore_from_tray=Mock())
        tray = SimpleNamespace(_window=window, _refresh_actions=Mock(), voice_action=Mock())
        tray.voice_action.isEnabled.return_value = True
        MunshiSystemTray._ask_with_voice(tray)
        window.microphone_requested.emit.assert_called_once()
        window.restore_from_tray.assert_not_called()
        window.show_workspace.assert_not_called()

    def test_new_chat_selects_separate_session(self):
        with tempfile.TemporaryDirectory() as folder:
            history = ConversationHistory(Path(folder) / "history.sqlite3")
            first = history.ensure_current()
            history.append_turn(first, "Question one", "Answer one")
            second = history.new_conversation()
            history.append_turn(second, "Question two", "Answer two")
            self.assertNotEqual(first, second)
            self.assertEqual(history.messages(first), [("user", "Question one"), ("assistant", "Answer one")])
            self.assertEqual(history.messages(second), [("user", "Question two"), ("assistant", "Answer two")])


if __name__ == "__main__":
    unittest.main()
