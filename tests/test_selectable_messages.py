"""Conversation and activity text remains selectable and copyable."""
import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QPlainTextEdit, QVBoxLayout, QWidget

from desktop_agent.ui.response_window import ResponseWindow, _SelectableLabel


class SelectableMessageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_select_all_and_copy_preserve_unicode(self):
        label = _SelectableLabel("Hello 😀 and café")
        label.show()
        label.setFocus()
        QTest.keyClick(label, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
        QTest.keyClick(label, Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(self.app.clipboard().text(), label.text())
        label.close()

    def test_request_response_and_activity_use_selectable_text(self):
        window = ResponseWindow()
        window._render_messages((("user", "Request"), ("assistant", "Response")))
        for name in ("userMessage", "assistantMessage"):
            label = window.findChild(QLabel, name)
            self.assertIsNotNone(label)
            self.assertTrue(label.textInteractionFlags() & Qt.TextInteractionFlag.TextSelectableByMouse)
            self.assertTrue(label.textInteractionFlags() & Qt.TextInteractionFlag.TextSelectableByKeyboard)
        container = QWidget()
        layout = QVBoxLayout(container)
        window._append_activity_row(layout, {"type": "companion_message", "text": "Working on it"})
        self.assertIsInstance(layout.itemAt(0).widget(), _SelectableLabel)
        window._append_activity_row(layout, {"type": "event", "event": "planner_tool_choice_explained", "explanation": "Inspecting"})
        explanation = layout.itemAt(1).widget().findChild(_SelectableLabel)
        self.assertIsNotNone(explanation)
        self.assertEqual(explanation.text(), "Inspecting")
        self.assertTrue(explanation.textInteractionFlags() & Qt.TextInteractionFlag.TextSelectableByMouse)
        self.assertTrue(explanation.textInteractionFlags() & Qt.TextInteractionFlag.TextSelectableByKeyboard)
        window._append_activity_row(layout, {"type": "model_response", "content": "x" * 13000})
        detail = container.findChild(QPlainTextEdit)
        self.assertIn("x" * 13000, detail.toPlainText())
        window._exit_requested = True
        window.close()
