"""Help links use the configured repository and remain safe while unset."""
import os
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication
from desktop_agent.ui.response_window import ResponseWindow


class HelpLinkTests(unittest.TestCase):
    def test_actions_are_disabled_until_repository_is_configured(self):
        app = QApplication.instance() or QApplication([])
        with patch("desktop_agent.product_metadata.REPOSITORY_URL", ""):
            window = ResponseWindow()
            try:
                actions = {action.property("languageSource"): action for action in window.findChildren(__import__('PySide6.QtGui', fromlist=['QAction']).QAction)}
                for name in ("View source code", "Report an issue", "Request a feature"):
                    self.assertFalse(actions[name].isEnabled())
                    self.assertTrue(actions[name].toolTip())
            finally:
                window.close()
                app.processEvents()

    def test_source_and_issues_open_the_configured_repository(self):
        app = QApplication.instance() or QApplication([])
        with patch("desktop_agent.product_metadata.REPOSITORY_URL", "https://github.com/example/munshi/"):
            window = ResponseWindow()
            try:
                actions = {action.property("languageSource"): action for action in window.findChildren(__import__('PySide6.QtGui', fromlist=['QAction']).QAction)}
                with patch("desktop_agent.ui.response_window.QDesktopServices.openUrl", return_value=True) as open_url:
                    for name in ("View source code", "Report an issue", "Request a feature"):
                        self.assertTrue(actions[name].isEnabled())
                        actions[name].trigger()
                self.assertEqual([call.args[0].toString() for call in open_url.call_args_list], [
                    "https://github.com/example/munshi",
                    "https://github.com/example/munshi/issues/new",
                    "https://github.com/example/munshi/issues/new",
                ])
            finally:
                window.close()
                app.processEvents()


if __name__ == "__main__":
    unittest.main()
