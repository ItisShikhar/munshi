import os
import sys
import types
import unittest
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QComboBox, QDialog, QPushButton
from desktop_agent.ui.approval_menu import ApprovalMenu, ApprovalModeComboBox
from desktop_agent.ui.response_window import ResponseWindow
from desktop_agent.ui.settings_window import SettingsWindow
from desktop_agent.ui.full_access_dialog import confirm_full_access
from desktop_agent.ui.modal_overlay import ModalOverlay

app = QApplication.instance() or QApplication([])


class ApprovalTests(unittest.TestCase):
    def test_dialog_accept_and_reject(self):
        parent = QDialog()
        parent.resize(800, 600)
        parent.show()
        for result in (False, True):
            def close_dialog():
                overlay = parent.findChild(ModalOverlay)
                self.assertIsNotNone(overlay)
                self.assertFalse(overlay.isWindow())
                overlay.done(result)
            QTimer.singleShot(250, close_dialog)
            self.assertEqual(confirm_full_access(parent), result)
            app.processEvents()
        parent.close()

    def test_reduce_motion_and_escape_cancel(self):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest
        parent = QDialog()
        parent.resize(800, 600)
        parent.show()

        def press_escape():
            overlay = parent.findChild(ModalOverlay)
            self.assertIsNotNone(overlay)
            self.assertEqual(overlay._animation.state(), overlay._animation.State.Stopped)
            QTest.keyClick(overlay, Qt.Key.Key_Escape)

        with patch('desktop_agent.ui.modal_overlay.reduce_motion', return_value=True):
            QTimer.singleShot(0, press_escape)
            self.assertFalse(confirm_full_access(parent))
        parent.close()
    def test_settings_uses_shared_menu_and_only_emits_after_confirmation(self):
        parent = QDialog()
        combo = ApprovalModeComboBox()
        combo.setParent(parent)
        combo.addItem("Ask", "ask")
        combo.addItem("Full", "autonomous")
        parent.show()
        events = []
        combo.mode_selected.connect(events.append)
        self.assertIsInstance(combo.approval_menu, ApprovalMenu)
        for answer in (False, True):
            combo.approval_menu.configure("ask", True)
            full = next(button for button in combo.approval_menu.findChildren(QPushButton, "approvalOption")
                        if button.accessibleName() == "Auto Approve")
            with patch("desktop_agent.ui.full_access_dialog.confirm_full_access", return_value=answer), patch(
                "desktop_agent.ui.approval_menu.QTimer.singleShot", side_effect=lambda _delay, callback: callback()
            ):
                full.click()
            self.assertEqual(combo.currentData(), "ask")
            self.assertEqual(events, ["autonomous"] if answer else [])
        parent.close()

    def test_settings_keyboard_cannot_bypass_confirmation(self):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest
        combo = ApprovalModeComboBox()
        combo.addItem("Ask", "ask")
        combo.addItem("Full", "autonomous")
        with patch.object(combo, "showPopup") as show_menu:
            QTest.keyClick(combo, Qt.Key.Key_Down)
            QTest.keyClick(combo, Qt.Key.Key_End)
            QTest.keyClick(combo, Qt.Key.Key_F)
        self.assertEqual(show_menu.call_count, 2)
        self.assertEqual(combo.currentData(), "ask")
        combo.close()

    def test_composer_requires_confirmation(self):
        window = ResponseWindow()
        events = []
        window.approval_mode_selected.connect(events.append)
        self.assertEqual(window.approval_mode_button.text(), "Auto Approve")
        window.set_approval_mode('ask')
        ask_style = window.approval_mode_button.styleSheet()
        options = window.approval_menu.findChildren(QPushButton, 'approvalOption')
        full = next(button for button in options if button.accessibleName() == 'Auto Approve')
        with patch('desktop_agent.ui.full_access_dialog.confirm_full_access', return_value=False):
            full.click()
            app.processEvents()
        self.assertEqual(events, [])
        with patch('desktop_agent.ui.full_access_dialog.confirm_full_access', return_value=True):
            full.click()
            app.processEvents()
        self.assertEqual(events, ['autonomous'])
        window.set_approval_mode('autonomous')
        self.assertEqual(window.approval_mode_button.text(), "Auto Approve")
        self.assertEqual(window.approval_mode_button.styleSheet(), ask_style)
        window.close()


if __name__ == '__main__':
    unittest.main()
