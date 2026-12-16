"""Verify message bubbles follow the width Qt needs to lay out their text."""

import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication

from desktop_agent.ui.response_window import ResponseWindow, _MessageBubble, _UserMessage


class MessageWrappingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.window = ResponseWindow()
        self.window.resize(1100, 800)
        self.window.show()
        self.app.processEvents()

    def tearDown(self):
        self.window._exit_requested = True
        self.window.close()
        self.app.processEvents()

    def test_short_message_fits_without_unnecessary_wrapping(self):
        self.window._render_messages([("user", "fix grammar")])
        self.app.processEvents()
        message = self.window.findChild(_UserMessage)
        bubble = self.window.findChild(_MessageBubble)
        self.assertEqual(bubble.heightForWidth(bubble.width()), bubble.heightForWidth(message.maximumWidth()))
        self.assertEqual(bubble.height(), bubble.heightForWidth(message.maximumWidth()))

    def test_long_message_wraps_within_maximum_width(self):
        self.window._render_messages([("user", "Please fix this sentence. " * 80)])
        self.app.processEvents()
        message = self.window.findChild(_UserMessage)
        bubble = self.window.findChild(_MessageBubble)
        self.assertLessEqual(bubble.width(), message.maximumWidth())
        self.assertGreater(bubble.height(), bubble.fontMetrics().height() * 2)


if __name__ == "__main__":
    unittest.main()
