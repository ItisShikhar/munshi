"""Exact text references preserve user content and reject ambiguous spans."""
import ctypes
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from desktop_agent.application.input_checks import text_already_present
from desktop_agent.application.voice_request_service import VoiceRequestService
from desktop_agent.application.sequence_tools import SequenceContext, register_sequence_actions
from desktop_agent.application.tool_registry import ToolDefinition, ToolRegistry, register_text_input
from desktop_agent.application.window_tool_session import window_tool_session
from desktop_agent.domain.desktop_action import RequestIntent, RequestPlan
from desktop_agent.domain.text_reference import UserTextReference, resolve_user_text
from desktop_agent.domain.screen_capture import CapturedScreen
from desktop_agent.infrastructure.providers.langchain_action_planner import LangChainActionPlanner
from pydantic import BaseModel
from desktop_agent.platform.windows.text_input import WindowsTextInput, WindowsTextInputError


class TextReferenceTests(unittest.TestCase):
    def test_typed_request_preserves_outer_whitespace(self):
        diagnostics = Mock()
        service = VoiceRequestService(settings_repository=Mock(), secret_store=Mock(), transcriber=Mock(), diagnostics=diagnostics, desktop_action_handler=Mock())
        request = "Write this:\n  Indented\n\n"
        with patch.object(service, "_process_request", return_value=None) as process:
            service.process_text(Mock(), request, "request")
        self.assertEqual(process.call_args.kwargs["transcript"], request)
        diagnostics.save_transcript.assert_called_once_with("request", request)

    def test_existing_text_comparison_preserves_case_and_spacing(self):
        self.assertTrue(text_already_present("update", "A\nB", "A\nB"))
        self.assertFalse(text_already_present("update", "A B", "A\nB"))
        self.assertFalse(text_already_present("update", "ABC", "abc"))

    def test_reference_preserves_multiline_whitespace_unicode_and_tab(self):
        content = "Dear Alex,\n\n  Café ☕\t你好\nBest, Sam"
        request = "Put this in Notepad:\n" + content + "\nThanks."
        ref = UserTextReference(start="Dear Alex,", end="Best, Sam")
        self.assertEqual(ref.resolve(request), content)
        self.assertEqual(resolve_user_text(None, ref.model_dump(), request), content)

    def test_reference_rejects_missing_ambiguous_overlapping_and_reversed_anchors(self):
        cases = [("abc abc end", "abc", "end"), ("aaa end", "aa", "end"),
                 ("end then start", "start", "end"), ("different", "missing", "end")]
        for request, start, end in cases:
            with self.subTest(request=request), self.assertRaises(ValueError):
                UserTextReference(start=start, end=end).resolve(request)
        with self.assertRaises(ValueError):
            resolve_user_text("literal", {"start": "literal", "end": "literal"}, "literal")

    def test_initial_planner_resolves_short_reference_to_exact_text(self):
        class Empty(BaseModel):
            pass
        registry = ToolRegistry()
        registry.register(ToolDefinition("inspect", "Inspect", Empty, Empty, lambda *_: Empty(), planning_safe=True, conditional_plan_safe=True))
        planner = LangChainActionPlanner()
        planner.set_tool_registry(registry)
        content = "Start here\nabc\tdef\nFinish here"
        request = "Please type: " + content
        response = SimpleNamespace(tool_calls=[{"name": "submit_task_plan", "args": {
            "execution_strategy": "hybrid", "target_description": "Type text in Notepad",
            "success_message": "Done", "text_reference": {"start": "Start here", "end": "Finish here"},
            "local_plan": {"ocr_strategy": "ocr_first", "steps": [{"step_id": "inspect", "tool_name": "inspect", "arguments": "{}", "otherwise": "visual_fallback"}]},
        }}], invalid_tool_calls=[], response_metadata={}, usage_metadata={})
        with patch.object(planner, "_model", return_value=object()), patch.object(planner, "_bind_tools", return_value=object()), patch.object(planner, "_invoke", return_value=response):
            plan = planner.plan_request(request, "key", "model")
        self.assertEqual(plan.prepared_text, content)
        self.assertEqual(plan.original_request, request)

    def test_planner_repairs_missing_hybrid_success_message(self):
        class Empty(BaseModel):
            pass
        registry = ToolRegistry()
        registry.register(ToolDefinition("inspect", "Inspect", Empty, Empty, lambda *_: Empty(), planning_safe=True, conditional_plan_safe=True))
        planner = LangChainActionPlanner()
        planner.set_tool_registry(registry)
        args = {"execution_strategy": "hybrid", "target_description": "Read the document",
                "success_message": None,
                "local_plan": {"ocr_strategy": "ocr_first", "steps": [{"step_id": "inspect", "tool_name": "inspect", "arguments": "{}", "otherwise": "visual_fallback"}]}}
        def response(value):
            return SimpleNamespace(tool_calls=[{"name": "submit_task_plan", "id": "call-1", "args": value}],
                                   invalid_tool_calls=[], response_metadata={}, usage_metadata={})
        with patch.object(planner, "_model", return_value=object()), patch.object(planner, "_bind_tools", return_value=object()), patch.object(planner, "_invoke", side_effect=[response(args), response({**args, "success_message": "Done"})]) as invoke:
            plan = planner.plan_request("Inspect the document", "key", "model")
        self.assertEqual(plan.success_message, "Done")
        self.assertEqual(invoke.call_count, 2)

    def test_visual_planner_resolves_reference_without_repeating_text(self):
        content = "Start here\nabc\tdef\nFinish here"
        request = "Please type: " + content
        response = SimpleNamespace(tool_calls=[{"name": "type_user_text", "args": {
            "text": None, "text_reference": {"start": "Start here", "end": "Finish here"},
            "field_description": "Notepad text field", "wait_before_next_screenshot_seconds": 1,
            "grounding_method": "visual_only", "visual_only_reason": "focused_field_locally_verified",
        }}])
        screen = CapturedScreen("target", "test.png", b"image", "image/png", 100, 100, screen_bounds=(0, 0, 100, 100))
        planner = LangChainActionPlanner()
        with patch.object(planner, "_model", return_value=object()), patch.object(planner, "_bind_tools", return_value=object()), patch.object(planner, "_invoke", return_value=response):
            proposal = planner._propose_visual_target_once(request, "Type text", (), (screen,), "key", "model", allow_text_input=True)
        self.assertEqual(proposal.text_to_type, content)

    def test_visual_click_then_type_resolves_reference(self):
        content = "Start here\nabc\tdef\nFinish here"
        request = "Please type: " + content
        args = {"screen_index": 0, "box_1000": [10, 10, 400, 200], "confidence": 0.9,
                "description": "Notepad field", "risk": "navigation", "target_kind": "text_input",
                "action_kind": "click", "ui_state": "The editor is visible", "expected_change": "The editor gains focus",
                "wait_before_next_screenshot_seconds": 1, "grounding_method": "visual_only",
                "visual_only_reason": "ocr_unavailable", "click_then_type": None,
                "click_then_text_reference": {"start": "Start here", "end": "Finish here"}, "target_matches_goal": "yes"}
        response = SimpleNamespace(tool_calls=[{"name": "pointer_action", "args": args}])
        screen = CapturedScreen("target", "test.png", b"image", "image/png", 100, 100, screen_bounds=(0, 0, 100, 100))
        planner = LangChainActionPlanner()
        with patch.object(planner, "_model", return_value=object()), patch.object(planner, "_bind_tools", return_value=object()), patch.object(planner, "_invoke", return_value=response):
            proposal = planner._propose_visual_target_once(request, "Type text", (), (screen,), "key", "model", allow_text_input=True)
        self.assertEqual(proposal.click_then_type, content)

    def test_local_sequence_uses_original_not_corrected_request(self):
        content = "Dear Alex,\n  colour\tblue\nBest, Sam"
        original = "Write: " + content
        plan = RequestPlan(intent=RequestIntent.GUIDE, original_request=original)
        identity, bounds = (10, 20), (0, 0, 400, 300)
        observer = Mock()
        observer.foreground_identity.return_value = identity
        observer.window_bounds_for_identity.return_value = bounds
        observer.focused_text_control_at_point.return_value = {"value": ""}
        keyboard = Mock()
        keyboard.type_text.side_effect = lambda text, **_kwargs: len(text)
        registry = ToolRegistry()
        register_text_input(registry, keyboard)
        register_sequence_actions(registry, SimpleNamespace(_observer=observer))
        ctx = SequenceContext(transcript="Write corrected spelling", plan=plan, request_id="r", animate=False, use_native_cursor=True, point=(10, 10), identity=identity, bounds=bounds)
        session = SimpleNamespace(resolve=lambda _id: identity, snapshots=Mock())
        token = window_tool_session.set(session)
        try:
            result = registry.call("sequence_type_text", {"window_id": "window-1", "text_reference": {"start": "Dear Alex,", "end": "Best, Sam"}, "mode": "update"}, execution_context=ctx)
            self.assertEqual(result.characters_sent, len(content))
            self.assertEqual(keyboard.type_text.call_args.args[0], content)
            with self.assertRaises(ValueError):
                registry.call("sequence_type_text", {"window_id": "window-1", "text_reference": {"start": "missing", "end": "Sam"}, "mode": "update"}, execution_context=ctx)
            self.assertEqual(keyboard.type_text.call_count, 1)
        finally:
            window_tool_session.reset(token)

    def test_partial_surrogate_input_is_never_reported_as_safe_to_retry(self):
        keyboard = WindowsTextInput.__new__(WindowsTextInput)
        keyboard._send_input = Mock(side_effect=[2, 0])
        keyboard._position_caret = Mock()
        keyboard._action_approval = None
        with patch("desktop_agent.platform.windows.text_input.ctypes.get_last_error", return_value=5):
            with self.assertRaises(WindowsTextInputError) as caught:
                keyboard.type_text("😀")
        self.assertEqual(caught.exception.characters_sent, 0)
        self.assertTrue(caught.exception.input_may_be_partial)

    def test_keyboard_emits_exact_utf16_for_newlines_tabs_and_surrogate_pairs(self):
        keyboard = WindowsTextInput.__new__(WindowsTextInput)
        units = []
        def send(count, inputs, _size):
            units.append(inputs[0].ki.wScan)
            return count
        keyboard._send_input = send
        keyboard._position_caret = Mock()
        keyboard._action_approval = None
        keyboard._action_feedback = None
        text = "A\n\tB😀\r\n"
        expected = text.encode("utf-16-le")
        with patch("desktop_agent.platform.windows.text_input.time.sleep"):
            self.assertEqual(keyboard.type_text(text), len(text))
        actual = b"".join(int(unit).to_bytes(2, "little") for unit in units)
        self.assertEqual(actual, expected)
        with self.assertRaises(ValueError):
            keyboard.type_text("bad\x00control")


if __name__ == "__main__":
    unittest.main()
