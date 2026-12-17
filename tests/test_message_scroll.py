"""Follow new conversation content until the user scrolls away."""
import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication, QAbstractSlider, QPushButton

from desktop_agent.ui.response_window import ResponseWindow


class MessageScrollTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_scroll_follows_latest_until_user_scrolls_up(self):
        window = ResponseWindow()
        bar = window.message_scroll.verticalScrollBar()
        bar.setRange(0, 100)
        self.app.processEvents()
        self.assertEqual(bar.value(), 100)
        bar.triggerAction(QAbstractSlider.SliderAction.SliderSingleStepSub)
        self.assertFalse(window._follow_latest)
        previous = bar.value()
        bar.setRange(0, 200)
        self.app.processEvents()
        self.assertEqual(bar.value(), previous)
        bar.triggerAction(QAbstractSlider.SliderAction.SliderToMaximum)
        self.assertTrue(window._follow_latest)
        bar.setRange(0, 300)
        self.app.processEvents()
        self.assertEqual(bar.value(), 300)
        window._exit_requested = True
        window.close()

    def test_session_approval_button_returns_session_decision(self):
        window = ResponseWindow()
        choices = []
        window.show_approval_card("Click", "Test action", choices.append)
        buttons = window._approval_card.findChildren(QPushButton)
        session = next(button for button in buttons if button.text() == "Allow all this session")
        session.click()
        self.assertEqual(choices, ["session"])
        window._exit_requested = True
        window.close()
