"""Desktop text limits are consistent through schemas and Windows input."""
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from pydantic import ValidationError
from desktop_agent.application.sequence_tools import SequenceTextInput
from desktop_agent.application.system_ui_tools import SequenceSystemTextInput
from desktop_agent.application.tool_registry import ToolRegistry, TypeTextInput, register_text_input
from desktop_agent.domain.text_limits import MAX_DESKTOP_TEXT_CHARACTERS, MAX_REQUEST_CHARACTERS
from desktop_agent.infrastructure.providers.langchain_action_planner import _RequestPlanningResponse
from desktop_agent.infrastructure.providers.strict_tool_schemas import strict_tool_definitions
from desktop_agent.infrastructure.providers.tool_signatures import signatures, tool_signature_entries
from desktop_agent.platform.windows.text_input import WindowsTextInput, WindowsTextInputError


class DesktopTextLimitTests(unittest.TestCase):
    def test_schema_limits_are_shared_and_reject_oversized_values(self):
        limit = MAX_DESKTOP_TEXT_CHARACTERS
        models = (TypeTextInput, SequenceTextInput, SequenceSystemTextInput)
        for model in models:
            schema = model.model_json_schema()
            text_schema = schema["properties"]["text"]
            if "anyOf" in text_schema:
                text_schema = next(item for item in text_schema["anyOf"] if item.get("type") == "string")
            self.assertEqual(text_schema["maxLength"], limit)
        self.assertEqual(_RequestPlanningResponse.model_json_schema()["properties"]["corrected_request"]["anyOf"][0]["maxLength"], MAX_REQUEST_CHARACTERS)
        self.assertEqual(len(TypeTextInput(text="x" * limit, mode="update").text), limit)
        with self.assertRaises(ValidationError):
            TypeTextInput(text="x" * (limit + 1), mode="update")

    def test_assembled_bound_tool_does_not_duplicate_description_or_arguments(self):
        registry = ToolRegistry()
        register_text_input(registry, Mock())
        definition = registry.get_definition("type_text")
        tool = SimpleNamespace(name=definition.name, description=definition.description, args_schema=definition.input_model)
        bound = strict_tool_definitions([tool])
        local = signatures(tool_signature_entries([definition], callable_tools=[tool]))
        self.assertEqual(bound[0]["function"]["description"], definition.description)
        self.assertNotIn(definition.description, local)
        self.assertIn("arguments in callable schema", local)
        self.assertNotIn("text:string", local)

    def test_windows_input_sends_more_than_old_limit_and_reports_partial_failure(self):
        keyboard = WindowsTextInput.__new__(WindowsTextInput)
        keyboard._send_input = Mock(side_effect=lambda count, *_: count)
        keyboard._position_caret = Mock()
        keyboard._action_feedback = Mock()
        keyboard._action_approval = None
        with patch("desktop_agent.platform.windows.text_input.time.sleep"), patch("desktop_agent.platform.windows.text_input.time.monotonic", return_value=1.0):
            self.assertEqual(keyboard.type_text("x" * 300), 300)
        self.assertEqual(keyboard._send_input.call_count, 300)
        self.assertEqual(keyboard._action_feedback.call_count, 2)
        keyboard._send_input = Mock(side_effect=[2] * 150 + [0])
        with patch("desktop_agent.platform.windows.text_input.time.sleep"), patch("desktop_agent.platform.windows.text_input.ctypes.get_last_error", return_value=5):
            with self.assertRaises(WindowsTextInputError) as failure:
                keyboard.type_text("x" * 300)
        self.assertEqual(failure.exception.characters_sent, 150)
        with self.assertRaises(ValueError):
            keyboard.type_text("x" * (MAX_DESKTOP_TEXT_CHARACTERS + 1))


if __name__ == "__main__":
    unittest.main()
