"""Exercise local branch routing and invalid-plan handling."""

import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from pydantic import BaseModel

from desktop_agent.application.conditional_plan_executor import (
    ConditionalPlanError,
    ConditionalPlanExecutor,
)
from desktop_agent.application.tool_registry import RecognizeWindowTextInput, ToolDefinition, ToolRegistry
from desktop_agent.application.window_tool_session import WindowToolSession, window_tool_session
from desktop_agent.domain.conditional_plan import (
    ConditionalPlan,
    ConditionalPlanStep,
    ConditionOperator,
    PlanBranch,
    PlanCondition,
)


class Input(BaseModel):
    pass


class Result(BaseModel):
    x: int
    y: int


class Completion(BaseModel):
    completed: bool


class ConditionalPlanTests(unittest.TestCase):
    def setUp(self):
        self.registry = ToolRegistry()
        self.registry.register(
            ToolDefinition(
                "measure",
                "Read values",
                Input,
                Result,
                lambda _args, _context: Result(x=3, y=2),
                conditional_plan_safe=True,
            )
        )
        self.registry.register(
            ToolDefinition(
                "finish",
                "Complete",
                Input,
                Completion,
                lambda _args, _context: Completion(completed=True),
                conditional_plan_safe=True,
                completes_task=True,
            )
        )
        self.executor = ConditionalPlanExecutor()

    def test_target_window_ocr_waits_for_a_uia_attempt(self):
        recognize = Mock(return_value=Result(x=1, y=2))
        self.registry.register(ToolDefinition(
            "recognize_window_text", "OCR", RecognizeWindowTextInput, Result,
            recognize, conditional_plan_safe=True,
        ))
        self.registry.register(ToolDefinition(
            "find_accessible_control", "UIA", Input, Result,
            Mock(return_value=Result(x=0, y=0)), conditional_plan_safe=True,
        ))
        session = WindowToolSession(Mock(), select_accessible_control=Mock())
        self.addCleanup(session.close)
        identity = (7, 8)
        window_id = session.register(identity)
        token = window_tool_session.set(session)
        self.addCleanup(window_tool_session.reset, token)
        context = SimpleNamespace(plan=SimpleNamespace(needs_desktop=False, teaching_mode=False))
        plan = ConditionalPlan("scan", (
            ConditionalPlanStep(
                "scan", "recognize_window_text", {"window_id": window_id, "query": "Search"},
                (), "visual_fallback",
            ),
        ))
        result = self.executor.execute(plan, self.registry, execution_context=context)
        self.assertEqual(result.reason, "uia_preflight_required")
        recognize.assert_not_called()

        session.uia_preflight_windows.add(identity)
        self.executor.execute(plan, self.registry, execution_context=context)
        recognize.assert_called_once()

    def test_numeric_result_comparison_routes_locally(self):
        plan = ConditionalPlan(
            "read",
            (
                ConditionalPlanStep(
                    "read",
                    "measure",
                    {},
                    (
                        PlanBranch(
                            PlanCondition(
                                "read",
                                "result.x",
                                ConditionOperator.GT,
                                value_reference="read.result.y",
                            ),
                            "finish",
                        ),
                    ),
                    "visual_fallback",
                ),
                ConditionalPlanStep("finish", "finish", {}, (), "complete"),
            ),
        )
        result = self.executor.execute(plan, self.registry)
        self.assertEqual(result.disposition, "complete")
        self.assertEqual(result.history[0]["next_step"], "finish")

    def test_failed_action_does_not_follow_default_success_route(self):
        self.registry.register(
            ToolDefinition(
                "fail",
                "Fail",
                Input,
                Result,
                lambda _args, _context: (_ for _ in ()).throw(RuntimeError()),
                conditional_plan_safe=True,
            )
        )
        plan = ConditionalPlan(
            "fail",
            (
                ConditionalPlanStep("fail", "fail", {}, (), "finish"),
                ConditionalPlanStep("finish", "finish", {}, (), "complete"),
            ),
        )
        result = self.executor.execute(plan, self.registry)
        self.assertEqual(result.disposition, "visual_fallback")
        self.assertEqual(len(result.history), 1)

    def test_forward_reference_is_rejected(self):
        plan = ConditionalPlan(
            "read",
            (
                ConditionalPlanStep(
                    "read",
                    "measure",
                    {},
                    (
                        PlanBranch(
                            PlanCondition("later", "result.x", ConditionOperator.IS_TRUE),
                            "visual_fallback",
                        ),
                    ),
                    "visual_fallback",
                ),
            ),
        )
        with self.assertRaises(ConditionalPlanError):
            self.executor.validate(plan, self.registry)

    def test_user_limit_caps_model_execution_budget(self):
        plan = ConditionalPlan(
            "read", (ConditionalPlanStep("read", "measure", {}, (), "read"),), max_executions=50
        )
        result = self.executor.execute(plan, self.registry, execution_limit=2)
        self.assertEqual(result.reason, "plan_execution_limit_reached")
        self.assertEqual(len(result.history), 2)

    def test_user_interruption_stops_before_next_tool_call(self):
        from types import SimpleNamespace

        from desktop_agent.application.errors import UserInterruptedPointerMove

        checks = []

        def check():
            checks.append(1)
            if len(checks) == 2:
                raise UserInterruptedPointerMove("Escape")

        plan = ConditionalPlan("read", (ConditionalPlanStep("read", "measure", {}, (), "read"),))
        with self.assertRaises(UserInterruptedPointerMove):
            self.executor.execute(
                plan, self.registry, execution_context=SimpleNamespace(check_interruption=check)
            )
        self.assertEqual(len(checks), 2)
