"""The home-screen shortcut reflects the real configured activation gesture."""
import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication, QLabel
from PySide6.QtTest import QTest
from desktop_agent.i18n import set_language
from desktop_agent.ui.response_window import ResponseWindow


class ActivationHintTests(unittest.TestCase):
    def test_live_shortcut_availability_and_localization(self):
        app = QApplication.instance() or QApplication([])
        state = {"gesture": "double-left-ctrl"}
        set_language("en")
        window = ResponseWindow(appearance_provider=lambda: "light")
        try:
            window.set_activation_gesture_provider(lambda: state["gesture"])
            window._render_messages([])
            window.resize(900, 700)
            window.show()
            QTest.qWait(50)
            hint = window._empty_activation_hint
            self.assertEqual(hint.accessibleName(), "Double-tap Left Ctrl to talk to Munshi from anywhere.")
            self.assertFalse(hint.key.isHidden())
            self.assertGreaterEqual(hint.after.width(), hint.after.fontMetrics().horizontalAdvance(hint.after.text()))
            self.assertIsNone(window.findChild(QLabel, "emptyDescription"))
            state["gesture"] = "hold-left-ctrl"
            window.refresh_activation_gesture()
            self.assertEqual(hint.accessibleName(), "Hold Left Ctrl to talk to Munshi from anywhere.")
            state["gesture"] = "disabled"
            window.refresh_activation_gesture()
            self.assertTrue(hint.key.isHidden())
            self.assertEqual(hint.accessibleName(), "Voice shortcut unavailable. Check Settings.")
            window.set_microphone_available(False)
            self.assertEqual(hint.accessibleName(), "Voice input is unavailable on this device.")
            window.set_microphone_available(True)
            state["gesture"] = "double-left-ctrl"
            for language in ("en", "es", "fr", "hi", "ja", "ko"):
                set_language(language)
                window.retranslate_interface()
                self.assertNotIn("{key}", hint.accessibleName())
                self.assertIn(hint.key.text(), hint.accessibleName())
                self.assertFalse(hint.key.isHidden())
        finally:
            set_language("system")
            window.close()
            app.processEvents()


if __name__ == "__main__":
    unittest.main()
