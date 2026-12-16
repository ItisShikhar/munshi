"""Adapt typed local observations to OpenAI programmatic tool calls."""

import json
from time import perf_counter

from desktop_agent.application.tool_registry import ToolRegistry

# These tools return JSON, do not change the desktop, and have regular direct
# call paths. Their request scopes and platform checks still apply.
OBSERVATION_TOOLS = {
    "list_windows",
    "get_window",
    "list_displays",
    "recognize_window_text",
}

PROGRAM_GUIDANCE = (
    "For related read-only observations, you may use Programmatic Tool Calling. "
    "Call only functions that allow programmatic calls and check status before using result. "
    "Return compact evidence from the program. Then use the required direct planner tool "
    "to return the normal response. Do not issue a direct call while a program is pending."
)


class ProgramObservations:
    def __init__(
        self,
        registry: ToolRegistry,
        *,
        visual,
        window_id,
        snapshot_id,
        record,
        tool_choice_explanations_enabled=True,
    ):
        self.registry = registry
        self.visual = visual
        self.window_id = window_id
        self.snapshot_id = snapshot_id
        self.record = record
        self.tool_choice_explanations_enabled = tool_choice_explanations_enabled
        self.eligible = {}
        self.outputs = {}
        self.ocr = None

    def configure(self, tools):
        for tool in tools:
            name = tool.get("name")
            if tool.get("type") != "function" or name not in OBSERVATION_TOOLS:
                continue
            if self.visual and name == "recognize_window_text" and not self.window_id:
                continue
            definition = self.registry.get_definition(name)
            if (
                definition is None
                or not definition.planning_safe
                or definition.invalidates_snapshots
                or not self.registry.is_available(name)
            ):
                continue
            self.eligible[name] = definition
            schema = definition.output_model.model_json_schema()
            definitions = schema.pop("$defs", {})
            tool["allowed_callers"] = ["direct", "programmatic"]
            tool["output_schema"] = {
                "type": "object",
                "properties": {
                    "status": {"type": "string", "enum": ["ok", "error"]},
                    "result": {"anyOf": [schema, {"type": "null"}]},
                    "error": {"type": ["string", "null"]},
                },
                "required": ["status", "result", "error"],
                "additionalProperties": False,
            }
            if definitions:
                tool["output_schema"]["$defs"] = definitions
        if self.eligible:
            tools.append({"type": "programmatic_tool_calling"})

    def execute(self, call):
        started = perf_counter()
        name, call_id, caller = call["name"], call["call_id"], call["caller"]
        signature = (name, call["arguments"], caller)
        previous = self.outputs.get(call_id)
        if previous:
            if previous[0] != signature:
                raise ValueError("openai_program_call_id_conflict")
            return previous[1]
        try:
            if name not in self.eligible:
                raise ValueError("tool_not_available_to_program")
            arguments = json.loads(call["arguments"])
            if not isinstance(arguments, dict):
                raise ValueError("invalid_arguments")
            explanation = arguments.pop("tool_choice_explanation", None)
            if (
                self.tool_choice_explanations_enabled
                and isinstance(explanation, str)
                and explanation.strip()
            ):
                self.record(
                    "planner_tool_choice_explained",
                    tool=name,
                    explanation=explanation[:500],
                )
            if self.visual and name == "recognize_window_text":
                if arguments.get("window_id") != self.window_id:
                    raise ValueError("ocr_window_not_in_current_view")
                arguments["snapshot_id"] = self.snapshot_id
            observed = self.registry.call(name, arguments)
            result = {
                "status": "ok",
                "result": observed.model_dump(mode="json"),
                "error": None,
            }
        except Exception as error:
            result = {"status": "error", "result": None, "error": type(error).__name__}
        if name == "recognize_window_text":
            self.ocr = {
                "status": result["status"],
                "matches": len(result["result"]["matches"]) if result["status"] == "ok" else 0,
            }
        self.record(
            "openai_program_tool_completed",
            tool=name,
            status=result["status"],
            duration_ms=round((perf_counter() - started) * 1000),
        )
        item = {
            "type": "function_call_output",
            "call_id": call_id,
            "caller": caller,
            "output": json.dumps(result, ensure_ascii=False, separators=(",", ":")),
        }
        self.outputs[call_id] = (signature, item)
        return item
