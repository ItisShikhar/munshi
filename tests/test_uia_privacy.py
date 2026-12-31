"""Regression tests for UIA exports and native editor input preflight."""

import json
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from desktop_agent.application.errors import ActionTargetChanged
from desktop_agent.application.screenshot_action_grounder import ScreenshotActionGrounder
from desktop_agent.domain.desktop_action import ControlTarget, TextEditMode
from desktop_agent.domain.sensitive_text import redact_payload, redact_secrets
from desktop_agent.platform.windows.ui_automation import WindowsUIAutomation


class UIAMetadataPrivacyTests(unittest.TestCase):
    def test_control_tree_exports_ancestor_role_without_reading_its_name(self):
        class ContentPane:
            control_type = "Pane"
            process_id = 8

            @property
            def name(self):
                raise AssertionError("The accessibility parent name contains document content")

        observer = WindowsUIAutomation()
        control = ControlTarget("button", "Open dialog", "Button", "", True, (0, 0, 12, 12), process_id=8)
        observer.observe_foreground = Mock(return_value=SimpleNamespace(controls=(control,)))
        wrapper = SimpleNamespace(element_info=SimpleNamespace(parent=ContentPane()))
        observer._current_controls[control.target_id] = (wrapper, control, (1, 8))

        self.assertEqual(observer.observe_control_tree((1, 8), "Open dialog"), [(control, "Pane")])

    def test_document_and_scintilla_names_are_excluded(self):
        observer = WindowsUIAutomation()
        for role, class_name in [("Document", ""), ("Pane", "Scintilla"), ("Edit", "")]:
            with self.subTest(role=role, class_name=class_name):
                parent = SimpleNamespace(control_type=role, class_name=class_name, parent=None)
                child = SimpleNamespace(control_type="Text", class_name="", parent=parent)
                self.assertEqual(observer._diagnostic_uia_labels(child), ("", ""))

    def test_redacts_credential_in_structured_and_serialized_payload(self):
        dummy = "sk-or-v1-" + "x" * 64
        payload = {"label": f"configuration {dummy}", "OPEN_ROUTER_API_SECRET": "dummy-without-prefix"}
        encoded = json.dumps(payload)
        self.assertNotIn(dummy, redact_secrets(encoded))
        self.assertNotIn("dummy-without-prefix", redact_secrets(encoded))
        self.assertEqual(json.loads(redact_secrets(encoded)), redact_payload(payload))


class NativeTypingPreflightTests(unittest.TestCase):
    def test_same_editor_window_does_not_authorize_typing_into_a_different_tab(self):
        initial = {"native_handle": 1, "native_document": 2, "document_length": 0}
        later = {**initial, "native_document": 3}
        read_focus = Mock(side_effect=[initial, later])
        def typing_service(text, *, mode, preflight):
            preflight()
            self.fail("No keys should be sent after focus changes during approval")

        target = SimpleNamespace(_text_input=SimpleNamespace(type_text=typing_service))
        with self.assertRaises(ActionTargetChanged):
            ScreenshotActionGrounder._dispatch_focused_text(
                target, "example", TextEditMode.UPDATE, initial, read_focus, lambda: True,
            )

    def test_update_does_not_overwrite_nonempty_document(self):
        initial = {"native_handle": 1, "native_document": 2, "document_length": 3}
        target = SimpleNamespace(_text_input=Mock())
        with self.assertRaises(ActionTargetChanged):
            ScreenshotActionGrounder._dispatch_focused_text(
                target, "example", TextEditMode.UPDATE, initial, lambda: initial, lambda: True,
            )
        target._text_input.type_text.assert_not_called()
