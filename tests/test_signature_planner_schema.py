"""Exercise compact planner bindings and the unchanged local validator."""

import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from desktop_agent.application.conditional_plan_executor import (
    ConditionalPlanError,
    ConditionalPlanExecutor,
)
from desktop_agent.application.tool_registry import ToolDefinition, ToolRegistry
from desktop_agent.domain.conditional_plan import ConditionalPlan, ConditionalPlanStep
from desktop_agent.infrastructure.providers.langchain_action_planner import (
    LangChainActionPlanner,
    _ConditionalPlanResponse,
    _RequestPlanningResponse,
)


class SearchInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    query: str = Field(min_length=1, description="Copy the visible label exactly.")
    languages: list[str] = Field(default_factory=list)


class SearchResult(BaseModel):
    text: str


class SequenceInput(BaseModel):
    plan: _ConditionalPlanResponse


class SignaturePlannerSchemaTests(unittest.TestCase):
    def setUp(self):
        self.registry = ToolRegistry()
        self.registry.register(
            ToolDefinition(
                "search",
                "Find a label",
                SearchInput,
                SearchResult,
                lambda args, _context: SearchResult(text=args.query),
                conditional_plan_safe=True,
            )
        )
        self.planner = LangChainActionPlanner()
        self.planner.set_tool_registry(self.registry)

    def test_both_planners_bind_compact_graph_and_local_validation_remains(self):
        for name, model in (
            ("submit_task_plan", _RequestPlanningResponse),
            ("local_action_sequence", SequenceInput),
        ):
            with self.subTest(name=name):
                client = Mock()
                self.planner._bind_tools(
                    client,
                    [SimpleNamespace(name=name, description="", args_schema=model)],
                    tool_choice="required",
                )
                function = client.bind_tools.call_args.args[0][0]["function"]
                props = function["parameters"]["properties"]
                self.assertTrue(function["strict"])
                self.assertEqual(set(function["parameters"]["required"]), set(props))

                def check_objects(schema):
                    if not isinstance(schema, dict):
                        return
                    if schema.get("type") == "object":
                        self.assertEqual(schema.get("additionalProperties"), False)
                        self.assertEqual(
                            set(schema.get("required", [])), set(schema.get("properties", {}))
                        )
                    for prop in schema.get("properties", {}).values():
                        check_objects(prop)
                    check_objects(schema.get("items"))
                    for option in schema.get("anyOf", []):
                        check_objects(option)

                check_objects(function["parameters"])
                graph = (
                    props["local_plan"]["anyOf"][0] if name == "submit_task_plan" else props["plan"]
                )
                step = graph["properties"]["steps"]["items"]
                self.assertEqual(set(graph["required"]), set(graph["properties"]))
                self.assertNotIn("start_step", graph["properties"])
                self.assertIn("branches", step["required"])
                condition = step["properties"]["branches"]["items"]["properties"]["condition"]
                self.assertEqual(set(condition["required"]), set(condition["properties"]))
                self.assertEqual(step["properties"]["tool_name"]["enum"], ["search"])
                self.assertEqual(step["properties"]["arguments"]["type"], "string")

        good = ConditionalPlan(
            "find",
            (
                ConditionalPlanStep(
                    "find",
                    "search",
                    {"query": "About"},
                    (),
                    "visual_fallback",
                ),
            ),
        )
        ConditionalPlanExecutor().validate(good, self.registry)
        self.assertEqual(
            ConditionalPlanExecutor().execute(good, self.registry).last_result["result"]["text"],
            "About",
        )
        bad = ConditionalPlan(
            "find",
            (
                ConditionalPlanStep(
                    "find",
                    "search",
                    {"query": 3},
                    (),
                    "visual_fallback",
                ),
            ),
        )
        with self.assertRaises(ConditionalPlanError):
            ConditionalPlanExecutor().validate(bad, self.registry)

    def test_malformed_encoded_plan_arguments_remain_invalid_for_local_repair(self):
        from desktop_agent.application.errors import ActionPlanningError

        response = SimpleNamespace(
            tool_calls=[
                {
                    "name": "local_action_sequence",
                    "args": {
                        "plan": {
                            "ocr_strategy": "ocr_first",
                            "steps": [
                                {
                                    "step_id": "find",
                                    "tool_name": "search",
                                    "arguments": "not json",
                                    "otherwise": "done",
                                }
                            ],
                        }
                    },
                }
            ],
            invalid_tool_calls=[],
            response_metadata={},
            usage_metadata={},
        )
        args = self.planner._tool_calls(response, ActionPlanningError)[0]["args"]
        with self.assertRaises(ValidationError):
            _ConditionalPlanResponse.model_validate(args["plan"])
