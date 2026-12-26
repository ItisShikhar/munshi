"""Hidden app dialogs stay near tray UI, visible app dialogs stay in-app."""
import os
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QPoint, QTimer
from PySide6.QtWidgets import QApplication, QLineEdit, QPlainTextEdit, QWidget
from PySide6.QtGui import QColor, QImage
from PySide6.QtTest import QTest
from desktop_agent.ui.compact_dialog import (
    AppMessageBox, CompactDialogContent, CompactTrayDialog, configure_dialogs, edit_dialog_text, show_compact_dialog,
)
from desktop_agent.ui.full_access_dialog import confirm_full_access
from desktop_agent.ui.modal_overlay import ModalOverlay

app = QApplication.instance() or QApplication([])


class DialogRoutingTests(unittest.TestCase):
    def setUp(self):
        self.window = QWidget()
        self.window._dark = False
        self.window.resize(800, 600)
        self.bar = QWidget()
        self.bar.setGeometry(100, 100, 310, 60)
        self.bar.show()
        configure_dialogs(self.window, self.bar)
        self.seen = []

    def tearDown(self):
        self.window.close()
        self.bar.close()
        app._munshi_dialog_window = None
        app._munshi_dialog_anchors = ()
        app.processEvents()

    def close_tray_dialog(self):
        dialogs = [w for w in app.topLevelWidgets() if isinstance(w, CompactTrayDialog) and w.isVisible()]
        self.seen.extend(dialogs)
        for dialog in dialogs:
            self.assertFalse(self.window.isVisible() and not self.window.isMinimized())
            self.assertEqual(dialog.content.dark, False)
            self.assertEqual(dialog.x(), self.bar.frameGeometry().left())
            self.assertGreater(dialog.y(), self.bar.frameGeometry().bottom())
            dialog.reject()

    def test_hidden_notice_uses_bar_anchor_and_keeps_app_hidden(self):
        QTimer.singleShot(0, self.close_tray_dialog)
        AppMessageBox.warning(self.window, 'Warning', 'Test')
        self.assertEqual(len(self.seen), 1)
        self.assertFalse(self.window.isVisible())

    def test_minimized_full_access_stays_standalone(self):
        self.window.showMinimized()
        QTimer.singleShot(0, self.close_tray_dialog)
        self.assertFalse(confirm_full_access(self.window))
        self.assertEqual(len(self.seen), 1)
        self.assertTrue(self.window.isMinimized())

    def test_visible_app_uses_overlay_even_when_parent_is_bar(self):
        self.window.show()
        def close_overlay():
            overlay = self.window.findChild(ModalOverlay)
            self.seen.append(overlay)
            if overlay is not None:
                overlay.done(True)
        with patch('desktop_agent.ui.modal_overlay.reduce_motion', return_value=True):
            QTimer.singleShot(0, close_overlay)
            self.assertTrue(show_compact_dialog(self.bar, 'Notice', 'Test'))
        self.assertIsInstance(self.seen[0], ModalOverlay)
        self.assertFalse(self.seen[0].isWindow())

    def test_question_cancel_does_not_confirm(self):
        QTimer.singleShot(0, self.close_tray_dialog)
        result = AppMessageBox.question(self.window, 'Delete', 'Delete this conversation?')
        self.assertEqual(result, AppMessageBox.StandardButton.No)

    def test_editor_returns_user_changes(self):
        self.window.show()
        def edit_and_save():
            overlay = self.window.findChild(ModalOverlay)
            editor = overlay.findChild(QPlainTextEdit)
            editor.setPlainText('Updated draft')
            overlay._content.confirm.click()
        with patch('desktop_agent.ui.modal_overlay.reduce_motion', return_value=True):
            QTimer.singleShot(0, edit_and_save)
            text, accepted = edit_dialog_text(self.window, 'Edit', 'Message', 'Original draft')
        self.assertTrue(accepted)
        self.assertEqual(text, 'Updated draft')

    def test_about_uses_in_app_overlay(self):
        from desktop_agent.ui.response_window import ResponseWindow
        window = ResponseWindow()
        configure_dialogs(window, self.bar)
        window.show()
        seen = []
        def accept_about():
            overlay = window.findChild(ModalOverlay)
            seen.append(overlay)
            if overlay is not None:
                overlay._content.finished.emit(True)
        with patch('desktop_agent.ui.modal_overlay.reduce_motion', return_value=True):
            QTimer.singleShot(0, accept_about)
            window._show_about()
        self.assertIsInstance(seen[0], ModalOverlay)
        window.close()

    def test_close_hover_is_red_and_corners_stay_transparent(self):
        from desktop_agent.ui.theme import feature_color
        for dark in (False, True):
            content = CompactDialogContent('Test', 'Message', dark=dark)
            dialog = CompactTrayDialog(content)
            dialog.show()
            app.processEvents()
            button = content.close_button
            QTest.mouseMove(button, button.rect().center())
            app.processEvents()
            image = dialog.grab().toImage()
            self.assertEqual(image.pixelColor(0, 0).alpha(), 0)
            self.assertEqual(image.pixelColor(image.width() - 1, 0).alpha(), 0)
            ratio = image.devicePixelRatio()
            probe = button.mapTo(dialog, QPoint(4, button.height() // 2))
            color = image.pixelColor(round(probe.x() * ratio), round(probe.y() * ratio))
            self.assertEqual(color.name(), QColor(feature_color('close_hover', dark)).name())
            dialog.close()

    def test_continue_focus_and_press_do_not_draw_white_border(self):
        for dark in (False, True):
            content = CompactDialogContent('Continue?', 'Message', dark=dark, confirm_text='Continue')
            dialog = CompactTrayDialog(content, initial_focus=content.confirm)
            dialog.show()
            app.processEvents()
            for pressed in (False, True):
                content.confirm.setDown(pressed)
                app.processEvents()
                image = content.confirm.grab().toImage()
                # The top middle would be white with the old focus border.
                pixel = image.pixelColor(image.width() // 2, 0)
                self.assertNotEqual(pixel.name(), '#ededed')
                self.assertNotEqual(pixel.name(), '#ffffff')
            dialog.close()

    def test_hidden_key_prompt_validates_before_saving_and_keeps_app_hidden(self):
        from desktop_agent.domain.providers import Provider
        from desktop_agent.ui.request_key_prompt import prompt_for_request_keys
        settings = Mock()
        seen = []
        def fill_key():
            dialog = next(w for w in app.topLevelWidgets() if isinstance(w, CompactTrayDialog) and w.isVisible())
            seen.append(dialog)
            self.assertFalse(dialog.content.confirm.isEnabled())
            field = dialog.content.findChild(QLineEdit)
            field.setText('test-only-placeholder-key')
            self.assertTrue(dialog.content.confirm.isEnabled())
            dialog.content.confirm.click()
        QTimer.singleShot(0, fill_key)
        self.assertTrue(prompt_for_request_keys(
            self.window, settings, (Provider.OPENROUTER,), voice=False, floating=False,
        ))
        settings.save_api_key.assert_called_once_with(Provider.OPENROUTER, 'test-only-placeholder-key')
        self.assertFalse(self.window.isVisible())
        self.assertEqual(len(seen), 1)

    def test_visible_key_prompt_uses_overlay_even_from_floating_bar(self):
        from desktop_agent.domain.providers import Provider
        from desktop_agent.ui.request_key_prompt import prompt_for_request_keys
        self.window.show()
        floating = Mock()
        settings = Mock()
        def cancel_prompt():
            overlay = self.window.findChild(ModalOverlay)
            overlay._content.cancel.click()
        with patch('desktop_agent.ui.modal_overlay.reduce_motion', return_value=True):
            QTimer.singleShot(0, cancel_prompt)
            self.assertFalse(prompt_for_request_keys(
                self.window, settings, (Provider.OPENROUTER,), voice=False,
                floating=True, quick_input=floating,
            ))
        floating.exec_panel.assert_not_called()
        settings.save_api_key.assert_not_called()

    def test_key_save_failure_keeps_dialog_open_for_retry(self):
        from desktop_agent.application.errors import SettingsError
        from desktop_agent.domain.providers import Provider
        from desktop_agent.ui.request_key_prompt import prompt_for_request_keys
        settings = Mock()
        settings.save_api_key.side_effect = [SettingsError('test'), None]
        def save_and_retry():
            dialog = next(w for w in app.topLevelWidgets() if isinstance(w, CompactTrayDialog) and w.isVisible())
            field = dialog.content.findChild(QLineEdit)
            field.setText('test-only-placeholder-key')
            dialog.content.confirm.click()
            self.assertTrue(dialog.isVisible())
            self.assertEqual(field.text(), 'test-only-placeholder-key')
            dialog.content.confirm.click()
        QTimer.singleShot(0, save_and_retry)
        self.assertTrue(prompt_for_request_keys(
            self.window, settings, (Provider.OPENROUTER,), voice=False, floating=False,
        ))
        self.assertEqual(settings.save_api_key.call_count, 2)

    def test_screenshot_viewer_uses_shared_in_app_dialog(self):
        from desktop_agent.ui.activity_screenshot import ActivityScreenshotStack
        image = QImage(100, 80, QImage.Format.Format_RGB32)
        image.fill(QColor('#123456'))
        data = QByteArray()
        buffer = QBuffer(data)
        buffer.open(QIODevice.OpenModeFlag.WriteOnly)
        image.save(buffer, 'PNG')
        self.window.show()
        stack = ActivityScreenshotStack(None, parent=self.window)
        seen = []
        def close_viewer():
            overlay = self.window.findChild(ModalOverlay)
            seen.append(overlay)
            overlay._content.confirm.click()
        with patch('desktop_agent.ui.modal_overlay.reduce_motion', return_value=True):
            QTimer.singleShot(0, close_viewer)
            stack._open_capture((bytes(data), 'Test image'))
        self.assertIsInstance(seen[0], ModalOverlay)
        self.assertIsNone(stack._preview_dialog)


if __name__ == '__main__':
    unittest.main()
