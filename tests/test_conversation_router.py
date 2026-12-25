"""Decision routing keeps conversational requests out of desktop planning."""

import unittest
from unittest.mock import Mock, patch

from desktop_agent.application.conversation_router import ConversationRoute, ConversationRouter
from desktop_agent.domain.settings import AppSettings


class ConversationRouterTests(unittest.TestCase):
    def make_router(self, choice, probability):
        settings = AppSettings()
        repository = Mock()
        repository.load.return_value = settings
        decisions = Mock()
        decisions.is_available.return_value = True
        decisions.return_value = {
            "route": {
                "choice": choice,
                "probabilities": {
                    "conversation": probability if choice == "conversation" else 1 - probability,
                    "desktop": probability if choice == "desktop" else 1 - probability,
                },
            }
        }
        planner = Mock()
        planner._invoke.return_value.content = "Hello! I can hear you."
        return ConversationRouter(decisions, repository, planner), decisions, planner

    def test_conversation_returns_answer_without_tools(self):
        router, decisions, planner = self.make_router("conversation", 0.99)
        self.assertEqual(router.answer_if_conversational("Hello, testing", "key", "model"), "Hello! I can hear you.")
        self.assertEqual(decisions.call_args.kwargs["stage"], "request_route")
        messages = planner._invoke.call_args.args[1]
        self.assertEqual(messages[-1], ("human", "Hello, testing"))
        self.assertNotIn("tools", planner._invoke.call_args.kwargs)

    def test_conversation_can_hand_off_original_request_to_desktop(self):
        router, _, planner = self.make_router("conversation", 0.61)
        planner._invoke.return_value.tool_calls = [
            {"name": "desktop_handoff", "args": {}},
        ]

        result = router.answer_if_conversational("draw a dog", "key", "model")

        self.assertIs(result, ConversationRoute.DESKTOP_HANDOFF)
        tools = planner._model.return_value.bind_tools.call_args.args[0]
        self.assertEqual(
            {tool["function"]["name"] for tool in tools},
            {"desktop_handoff", "draw_screen_answer"},
        )
        self.assertEqual(planner._invoke.call_args.args[1][-1], ("human", "draw a dog"))

    def test_desktop_and_uncertain_requests_use_planner(self):
        for choice, probability in (("desktop", 0.99), ("conversation", 0.51)):
            with self.subTest(choice=choice, probability=probability):
                router, _, planner = self.make_router(choice, probability)
                self.assertIsNone(router.answer_if_conversational("Open my file", "key", "model"))
                planner._invoke.assert_not_called()

    def test_graph_conversation_skips_desktop_planner(self):
        from desktop_agent.agent.voice_graph import build_voice_request_graph

        diagnostics = Mock()
        handler = Mock()
        router = Mock()
        router.answer_if_conversational.return_value = "Hello!"
        graph = build_voice_request_graph(
            diagnostics=diagnostics, request_id="test", transcriber=Mock(),
            api_key="key", model_id="model", transcription_model="speech",
            desktop_action_handler=handler, expected_foreground_identity=None,
            pointer_animation_enabled=False, use_native_cursor=True,
            conversation_router=router,
        )
        result = graph.invoke({"transcript": "Hello, testing"})
        self.assertEqual(result["answer"], "Hello!")
        handler.plan_request.assert_not_called()
        handler.handle_desktop_request.assert_not_called()
        diagnostics.save_answer.assert_called_once_with("test", "Hello!")

    def test_graph_selected_screen_always_uses_desktop_path(self):
        from desktop_agent.agent.voice_graph import build_voice_request_graph
        from desktop_agent.domain.desktop_action import RequestIntent, RequestPlan

        diagnostics = Mock()
        handler = Mock()
        handler.plan_request.return_value = RequestPlan(intent=RequestIntent.CLARIFY, message="What should I do?")
        router = Mock()
        graph = build_voice_request_graph(
            diagnostics=diagnostics, request_id="test", transcriber=Mock(),
            api_key="key", model_id="model", transcription_model="speech",
            desktop_action_handler=handler, expected_foreground_identity=None,
            pointer_animation_enabled=False, use_native_cursor=True,
            conversation_router=router, selected_region=(1, 2, 10, 20),
        )
        graph.invoke({"transcript": "What is this?"})
        router.answer_if_conversational.assert_not_called()
        handler.plan_request.assert_called_once()

    def test_decision_failure_falls_back_to_desktop(self):
        router, decisions, planner = self.make_router("conversation", 0.99)
        decisions.side_effect = OSError()
        self.assertIsNone(router.answer_if_conversational("Open my file", "key", "model"))
        planner._invoke.assert_not_called()
