import os
import unittest
from threading import Event
from unittest.mock import Mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from desktop_agent.agent.voice_graph import build_voice_request_graph
from desktop_agent.application.request_steering import SteeringInbox, SteeringPending
from desktop_agent.domain.desktop_action import RequestIntent, RequestPlan
from desktop_agent.domain.interaction import InteractionState
from desktop_agent.ui.voice_request_controller import VoiceRequestController


class RequestSteeringTests(unittest.TestCase):
    def test_steering_replans_with_prior_task_progress(self):
        inbox = SteeringInbox()
        handler = Mock()
        plan = RequestPlan(intent=RequestIntent.GUIDE, target_description="Open a menu")
        handler.plan_request.return_value = plan

        def act(**_kwargs):
            if handler.handle_desktop_request.call_count == 1:
                inbox.put("Use the scientific mode")
                raise SteeringPending(("Opened Calculator",))
            return "Scientific mode opened", None

        handler.handle_desktop_request.side_effect = act
        graph = build_voice_request_graph(
            diagnostics=Mock(),
            request_id="test",
            transcriber=Mock(),
            api_key="key",
            model_id="model",
            transcription_model="speech",
            desktop_action_handler=handler,
            expected_foreground_identity=None,
            pointer_animation_enabled=False,
            use_native_cursor=True,
            steering_inbox=inbox,
        )
        result = graph.invoke({"transcript": "Open Calculator"}, config={"recursion_limit": 5})
        self.assertEqual(result["answer"], "Scientific mode opened")
        self.assertIn("User update: Use the scientific mode", result["transcript"])
        self.assertEqual(handler.plan_request.call_count, 2)
        request = handler.plan_request.call_args.args[0]
        self.assertIn("User update: Use the scientific mode", request)
        self.assertFalse(inbox.pending())

    def test_queue_edit_steer_delete_and_stop(self):
        app = QApplication.instance() or QApplication([])
        inbox = SteeringInbox()
        response, settings = Mock(), Mock()
        controller = VoiceRequestController(
            service=Mock(),
            cursor_session=Mock(),
            response_window=response,
            settings_window=settings,
            diagnostics=Mock(),
            pointer_input=Mock(),
            audio_capture_worker_factory=Mock(),
            cancel_event=Event(),
            steering_inbox=inbox,
        )
        controller._state = InteractionState.PROCESSING
        controller.handle_text_request("First")
        controller.handle_text_request("Second")
        first, second = controller._queued_text_requests
        controller._edit_queued_request(first[0], "Revised")
        controller._steer_queued_request(first[0])
        self.assertEqual(inbox.take_all(), ("Revised",))
        self.assertEqual(controller._queued_text_requests, [second])
        controller._delete_queued_request(second[0])
        self.assertFalse(controller._queued_text_requests)
        controller.handle_cancel_activation()
        self.assertTrue(controller._cancel_event.is_set())
        self.assertEqual(controller._state, InteractionState.CANCELLING)
        app.processEvents()
