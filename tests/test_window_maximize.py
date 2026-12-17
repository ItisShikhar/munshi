"""Regression tests for the native Snap-compatible maximize button."""

import os
import sys
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QPoint
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from desktop_agent.ui.response_window import ResponseWindow


class WindowMaximizeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.window = ResponseWindow()
        self.window.show()
        self.app.processEvents()

    def tearDown(self):
        self.window._exit_requested = True
        self.window.close()
        self.app.processEvents()

    def test_client_release_after_caption_press_maximizes_and_restores(self):
        button = self.window._title_bar.controls[1][0]
        point = button.mapToGlobal(button.rect().center())
        with patch('desktop_agent.platform.windows.window_chrome.capture_caption_pointer', return_value=True), \
             patch('desktop_agent.platform.windows.window_chrome.release_caption_pointer'), \
             patch('desktop_agent.ui.response_window.QCursor') as cursor:
            cursor.pos.return_value = point
            self.assertTrue(self.window._handle_native_maximize_mouse(0x00A1, 9))
            self.assertTrue(self.window._handle_native_maximize_mouse(0x0202, 0))
            self.assertTrue(self.window.isMaximized())
            point = button.mapToGlobal(button.rect().center())
            cursor.pos.return_value = point
            self.assertTrue(self.window._handle_native_maximize_mouse(0x00A1, 9))
            self.assertTrue(self.window._handle_native_maximize_mouse(0x0202, 0))
            self.assertFalse(self.window.isMaximized())

    def test_release_outside_and_capture_loss_cancel_click(self):
        button = self.window._title_bar.controls[1][0]
        with patch('desktop_agent.platform.windows.window_chrome.capture_caption_pointer', return_value=True), \
             patch('desktop_agent.platform.windows.window_chrome.release_caption_pointer'), \
             patch('desktop_agent.ui.response_window.QCursor') as cursor:
            cursor.pos.return_value = button.mapToGlobal(QPoint(-50, -50))
            self.window._handle_native_maximize_mouse(0x00A1, 9)
            self.window._handle_native_maximize_mouse(0x0202, 0)
            self.assertFalse(self.window.isMaximized())
            self.window._handle_native_maximize_mouse(0x00A1, 9)
            self.window._handle_native_maximize_mouse(0x0215, 0)
            self.assertFalse(button.isDown())

    def test_translucency_and_maximized_state_are_preserved(self):
        self.assertEqual(
            self.window.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground),
            sys.platform != 'win32',
        )
        self.assertEqual(self.window.windowOpacity(), 1.0)
        self.window._toggle_maximize()
        self.assertTrue(self.window.isMaximized())
        self.window._toggle_maximize()
        self.assertFalse(self.window.isMaximized())

    def test_acrylic_uses_opaque_controls_and_falls_back_to_solid(self):
        with patch('desktop_agent.platform.windows.window_backdrop.enable_acrylic_backdrop', return_value=True):
            self.window._refresh_acrylic_backdrop()
        self.assertTrue(self.window._acrylic_enabled)
        self.assertEqual(self.window.windowOpacity(), 1.0)
        self.assertIn('background: rgba(', self.window.styleSheet())

        with patch('desktop_agent.platform.windows.window_backdrop.enable_acrylic_backdrop', return_value=False):
            self.window._refresh_acrylic_backdrop()
        self.assertFalse(self.window._acrylic_enabled)
        self.assertEqual(self.window.windowOpacity(), 1.0)


if __name__ == '__main__':
    unittest.main()
