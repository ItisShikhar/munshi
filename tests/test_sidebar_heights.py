"""Keep sidebar rows consistent through theme and zoom changes."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication
from unittest.mock import patch

from desktop_agent.application.settings_service import SettingsService
from desktop_agent.infrastructure.json_settings_repository import JsonSettingsRepository
from desktop_agent.ui.response_window import ResponseWindow
from desktop_agent.ui.settings_window import SettingsWindow


class SidebarHeightTests(unittest.TestCase):
    def test_conversation_scrollbar_reaches_sidebar_edge_after_resize(self):
        app = QApplication.instance() or QApplication([])
        history = Mock()
        history.list_conversations.return_value = [(str(i), f"Conversation {i}", "2026") for i in range(40)]
        history.current_id.return_value = None
        history.messages_with_timestamps.return_value = []
        window = ResponseWindow(history)
        window.resize(1000, 600)
        window.show()
        window._refresh_conversations()
        try:
            for width in (250, 330):
                window._workspace_sidebar.setFixedWidth(width)
                app.processEvents()
                sidebar = window._workspace_sidebar
                listing = window.conversation_list
                bar = listing.verticalScrollBar()
                self.assertEqual(listing.mapTo(sidebar, listing.rect().topLeft()).x(), 0)
                self.assertEqual(listing.width(), sidebar.width())
                self.assertGreater(bar.maximum(), 0)
                self.assertEqual(bar.mapTo(sidebar, bar.rect().topLeft()).x() + bar.width(), sidebar.width())
        finally:
            window._exit_requested = True
            window.close()

    def test_settings_transition_hides_inactive_page(self):
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as directory:
            secret, audio, diagnostics = Mock(), Mock(), Mock()
            secret.get.return_value = None
            audio.list_available.return_value = []
            diagnostics.usage_totals.side_effect = OSError()
            settings = SettingsWindow(
                SettingsService(JsonSettingsRepository(Path(directory) / "settings.json"), secret, Mock()),
                audio, diagnostics,
            )
            window = ResponseWindow(appearance_provider=lambda: settings.appearance_combo.currentData())
            window.set_settings_view(settings)
            window.show()
            app.processEvents()
            try:
                with patch("desktop_agent.ui.response_window.reduce_motion", return_value=False):
                    for target in (settings, window._workspace_page, settings, window._workspace_page):
                        window._switch_page(target)
                        animation = window._page_transition
                        self.assertIsNotNone(animation)
                        animation.setCurrentTime(animation.duration())
                        app.processEvents()
                        other = settings if target is window._workspace_page else window._workspace_page
                        self.assertTrue(target.isVisible())
                        self.assertFalse(other.isVisible())
                        self.assertIs(window._page_stack.currentWidget(), target)
                        self.assertIsNone(target.graphicsEffect())
            finally:
                window._exit_requested = True
                window.close()

    def test_transition_reuses_destination_snapshot_and_refreshes_after_resize(self):
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as directory:
            secret, audio, diagnostics = Mock(), Mock(), Mock()
            secret.get.return_value = None
            audio.list_available.return_value = []
            diagnostics.usage_totals.side_effect = OSError()
            settings = SettingsWindow(
                SettingsService(JsonSettingsRepository(Path(directory) / "settings.json"), secret, Mock()),
                audio, diagnostics,
            )
            window = ResponseWindow(appearance_provider=lambda: settings.appearance_combo.currentData())
            window.set_settings_view(settings)
            window.resize(900, 650)
            window.show()
            app.processEvents()
            main = window._workspace_page
            try:
                with patch("desktop_agent.ui.response_window.reduce_motion", return_value=False), \
                     patch.object(main, "grab", wraps=main.grab) as main_grab, \
                     patch.object(settings, "grab", wraps=settings.grab) as settings_grab:
                    for target in (settings, main, settings):
                        window._switch_page(target)
                        animation = window._page_transition
                        self.assertIsNotNone(animation)
                        animation.setCurrentTime(animation.duration())
                        app.processEvents()
                    # First visit captures both pages. Each later visit captures only
                    # the page being left, while reusing the destination.
                    self.assertEqual(main_grab.call_count, 2)
                    self.assertEqual(settings_grab.call_count, 2)
                    window.resize(1000, 700)
                    app.processEvents()
                    window._switch_page(main)
                    window._page_transition.setCurrentTime(window._page_transition.duration())
                    self.assertEqual(main_grab.call_count, 3)
            finally:
                window._exit_requested = True
                window.close()

    def test_rows_match_settings_button_after_theme_and_zoom_changes(self):
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as directory:
            secret, audio, diagnostics = Mock(), Mock(), Mock()
            secret.get.return_value = None
            audio.list_available.return_value = []
            diagnostics.usage_totals.side_effect = OSError()
            service = SettingsService(JsonSettingsRepository(Path(directory) / "settings.json"), secret, Mock())
            settings = SettingsWindow(service, audio, diagnostics)
            window = ResponseWindow(appearance_provider=lambda: settings.appearance_combo.currentData())
            window.set_settings_view(settings)
            window.conversation_list.addItem("Example")
            window.show()
            window._page_stack.setCurrentWidget(settings)
            try:
                for theme in ("light", "dark"):
                    settings.appearance_combo.setCurrentIndex(settings.appearance_combo.findData(theme))
                    for zoom in (0.8, 1.0, 1.3):
                        window._set_zoom(zoom)
                        settings._apply_appearance()
                        app.processEvents()
                        expected = window.settings_button.sizeHint().height()
                        self.assertEqual(window.conversation_list.sizeHintForRow(0), expected)
                        for button in settings._settings_navigation.buttons():
                            self.assertEqual(button.minimumHeight(), expected)
                            self.assertEqual(button.maximumHeight(), expected)
            finally:
                window._settings_page = None
                settings.close()
                window.close()


if __name__ == "__main__":
    unittest.main()
