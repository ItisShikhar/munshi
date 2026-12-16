import os
import unittest
from threading import Event

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from desktop_agent.application.action_approval_gate import ActionApprovalGate
from desktop_agent.application.errors import UserInterruptedPointerMove
from desktop_agent.domain.settings import AppSettings


class ActionApprovalGateTests(unittest.TestCase):
    def test_default_requires_approval_and_restores_focus(self):
        self.assertEqual(AppSettings().approval_mode, "ask")
        calls = []
        gate = ActionApprovalGate(
            lambda: "ask",
            lambda title, detail, event: (calls.append((title, detail)) or True, 42),
            Event(),
            restore_focus=lambda identity: calls.append(identity) or True,
        )
        gate.require("Click", "Button")
        self.assertEqual(calls, [("Click", "Button"), 42])

    def test_full_access_skips_approval(self):
        def unexpected(*args):
            self.fail("Unexpected approval prompt")

        ActionApprovalGate(lambda: "autonomous", unexpected, Event()).require("Click", "Button")

    def test_denial_or_failure_stops_request(self):
        for failure in ("denied", "prompt", "focus"):
            with self.subTest(failure=failure):
                cancelled = Event()

                def ask(*args, failure=failure):
                    if failure == "prompt":
                        raise RuntimeError("no dialog")
                    return failure != "denied", 42

                gate = ActionApprovalGate(
                    lambda: "ask", ask, cancelled, restore_focus=lambda _: False
                )
                with self.assertRaises(UserInterruptedPointerMove):
                    gate.require("Type text", "hello")
                self.assertTrue(cancelled.is_set())
                with self.assertRaises(UserInterruptedPointerMove):
                    gate.require("Click", "Button")

    def test_denial_prevents_keyboard_input(self):
        from desktop_agent.platform.windows.text_input import WindowsTextInput

        keyboard = WindowsTextInput.__new__(WindowsTextInput)
        cancelled = Event()
        gate = ActionApprovalGate(lambda: "ask", lambda *args: (False, None), cancelled)
        keyboard.set_action_approval(gate.require)
        with self.assertRaises(UserInterruptedPointerMove):
            keyboard.press_keys(["ENTER"])
        self.assertTrue(cancelled.is_set())
