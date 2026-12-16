import os
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication
from desktop_agent.application.conversation_store import HistoryStorageError
from desktop_agent.ui.response_window import ResponseWindow

app = QApplication.instance() or QApplication([])


class History:
    def __init__(self):
        self.fail = True

    def list_conversations(self):
        if self.fail:
            raise HistoryStorageError("database is locked")
        return [("one", "Saved conversation", "2026")]

    def current_id(self):
        return None

    def messages_with_timestamps(self, conversation_id):
        return []


class HistoryDisplayTests(unittest.TestCase):
    def test_failed_startup_is_visible_and_expand_retries(self):
        history = History()
        window = ResponseWindow(history)
        with patch.object(window, "show_notice") as notice, patch.object(
            window, "_display_current_conversation"
        ) as display:
            window.show_conversations()
            notice.assert_called_once()
            display.assert_not_called()
            self.assertTrue(window.empty_conversations_label.isHidden())
        history.fail = False
        window.conversations_toggle.setChecked(False)
        window.conversations_toggle.setChecked(True)
        self.assertEqual(window.conversation_list.count(), 1)
        self.assertTrue(window.empty_conversations_label.isHidden())
        window.close()


if __name__ == "__main__":
    unittest.main()
