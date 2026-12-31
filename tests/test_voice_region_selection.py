"""Cover selection evidence and its interaction with the activation gesture."""

import unittest
import json
from contextlib import nullcontext
from unittest.mock import MagicMock, Mock, patch

from PIL import Image
from PySide6.QtWidgets import QApplication
from pynput import keyboard

from desktop_agent.application.desktop_action_service import DesktopActionService
from desktop_agent.domain.screen_capture import CapturedScreen
from desktop_agent.domain.voice_request import PointerWindowContext
from desktop_agent.platform.windows.hotkey_listener import DoubleLeftCtrlHotkey
from desktop_agent.domain.providers import Provider
from desktop_agent.domain.voice_request import VoiceRequestProfile
from desktop_agent.ui.voice_request_controller import VoiceRequestController, _TextProcessWorker
from desktop_agent.platform.windows.audio_capture import AudioCaptureWorker
from desktop_agent.domain.interaction import InteractionState
from desktop_agent.domain.desktop_action import RequestIntent, RequestPlan
from desktop_agent.agent.voice_graph import build_voice_request_graph


class VoiceRegionSelectionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_drag_does_not_turn_the_next_ctrl_press_into_a_cancel(self):
        hotkey = DoubleLeftCtrlHotkey()
        activations = []
        hotkey.activated.connect(lambda: activations.append(True))
        clock = Mock(monotonic=Mock(side_effect=[1.0, 1.1, 1.2, 1.3, 1.4]))
        with patch('desktop_agent.platform.windows.hotkey_listener.time', clock):
            hotkey._process_press(keyboard.Key.ctrl_l)
            hotkey.mark_pointer_gesture()
            hotkey._process_release(keyboard.Key.ctrl_l)
            hotkey._process_press(keyboard.Key.ctrl_l)
            self.assertEqual(activations, [])
            hotkey._process_release(keyboard.Key.ctrl_l)
            hotkey._process_press(keyboard.Key.ctrl_l)
            self.assertEqual(activations, [True])

    def test_marked_region_is_an_exact_crop_of_the_same_window_capture(self):
        service = object.__new__(DesktopActionService)
        service._window_manager = Mock()
        service._window_manager.agent_window_info.return_value = {'state': 'foreground', 'title': 'Editor'}
        service._screen_capture = Mock()
        service._screen_capture.capture_native_window.return_value = (
            Image.new('RGB', (500, 400), 'white'), (100, 200, 600, 600)
        )
        service._screen_capture.window_capture_bounds.return_value = (100, 200, 600, 600)

        def encode(image, bounds):
            return CapturedScreen('image', 'image.jpg', b'image', 'image/jpeg', *image.size, bounds)

        service._screen_capture.encode_native_image.side_effect = encode
        context, images = service._hovered_window_evidence(
            PointerWindowContext((250, 300), (42, 7)), None, (200, 250, 300, 350)
        )
        self.assertEqual(context['user_selected_region_desktop'], (200, 250, 300, 350))
        self.assertEqual(len(images), 2)
        self.assertEqual((images[0].width, images[0].height), (500, 400))
        self.assertEqual((images[1].width, images[1].height), (100, 100))
        self.assertEqual(images[1].screen_bounds, (200, 250, 300, 350))

    def test_pointer_question_uses_uia_first_and_captures_only_a_crop_on_a_miss(self):
        service = object.__new__(DesktopActionService)
        service._window_manager = Mock()
        service._window_manager.agent_window_info.return_value = {"state": "foreground", "title": "Editor"}
        service._tool_registry = Mock()
        service._observer = Mock()
        service._observer.element_at_point.return_value = {"name": "Run", "role": "Button", "help_text": "Runs the script"}
        service._screen_capture = Mock()
        point = PointerWindowContext((300, 300), (42, 7))
        session = Mock()
        context, images = service._hovered_window_evidence(point, session, pointer_question=True)
        self.assertEqual(context["accessible_control_at_pointer"]["help_text"], "Runs the script")
        self.assertEqual(images, ())
        service._screen_capture.capture_native_window.assert_not_called()

        service._observer.element_at_point.return_value = {"name": "", "role": "Custom"}
        service._screen_capture.capture_native_window.return_value = (
            Image.new("RGB", (500, 500), "white"), (0, 0, 500, 500),
        )
        service._screen_capture.window_capture_bounds.return_value = (0, 0, 500, 500)
        service._screen_capture.encode_native_image.side_effect = lambda image, bounds: CapturedScreen(
            "detail", "detail.jpg", b"image", "image/jpeg", *image.size, bounds,
        )
        _context, images = service._hovered_window_evidence(point, session, pointer_question=True)
        self.assertEqual(len(images), 1)
        self.assertEqual(images[0].screen_bounds, (140, 140, 460, 460))

    def test_selection_outside_target_window_is_rejected(self):
        service = object.__new__(DesktopActionService)
        service._window_manager = Mock()
        service._window_manager.agent_window_info.return_value = {'state': 'foreground', 'title': 'Editor'}
        service._screen_capture = Mock()
        service._screen_capture.capture_native_window.return_value = (
            Image.new('RGB', (100, 100)), (0, 0, 100, 100)
        )
        context, images = service._hovered_window_evidence(
            PointerWindowContext((50, 50), (42, 7)), None, (20, 20, 120, 80)
        )
        self.assertIsNone(context)
        self.assertEqual(images, ())

    def test_text_worker_keeps_the_selected_snapshot_with_its_request(self):
        service = Mock()
        service.prepare.return_value = VoiceRequestProfile("model", "speech", Provider.OPENROUTER)
        window = PointerWindowContext((250, 300), (42, 7))
        evidence = ({"title": "Editor"}, (Mock(),))
        selection = ((200, 250, 300, 350), window, evidence)
        worker = _TextProcessWorker(service, "Explain this", "request", selection=selection)
        worker.run()
        profile, text, request_id = service.process_text.call_args.args
        self.assertEqual((text, request_id), ("Explain this", "request"))
        self.assertEqual(profile.selected_region, selection[0])
        self.assertIs(profile.pointer_window, window)
        self.assertIs(profile.selected_evidence, evidence)

    def test_recording_does_not_end_for_silence_during_selection(self):
        import numpy as np

        worker = AudioCaptureWorker()
        worker.set_selection_active(True)
        reads = []

        def read(frames):
            reads.append(1)
            if len(reads) == 65:
                worker.set_selection_active(False)
            level = 2000 if len(reads) <= 12 else 0
            return np.full((frames, 1), level, dtype=np.int16)

        clock = Mock(monotonic=lambda: len(reads) * 0.05)
        with patch('desktop_agent.platform.windows.audio_capture.time', clock), \
             patch('desktop_agent.platform.windows.audio_capture.resolve_input_device_index', return_value=None), \
             patch('desktop_agent.platform.windows.audio_capture.supported_input_sample_rate', return_value=16000), \
             patch('desktop_agent.platform.windows.audio_capture.open_microphone_stream',
                   return_value=nullcontext((read, 16000))):
            result = worker._record_utterance()
        self.assertIsNotNone(result)
        self.assertGreaterEqual(len(reads), 65)

    def test_queued_selection_stays_with_message_and_cannot_be_lost_by_steering(self):
        response = MagicMock()
        response.append_activity = lambda *_args: None
        controller = VoiceRequestController(
            service=Mock(), cursor_session=Mock(), response_window=response,
            settings_window=MagicMock(), diagnostics=Mock(), pointer_input=Mock(),
            audio_capture_worker_factory=Mock(),
        )
        controller._state = InteractionState.PROCESSING
        selection = ((1, 2, 20, 30), Mock(), ({}, (Mock(),)))
        controller._draft_selection = selection
        controller.handle_text_request('Explain this')
        request_id, _ = controller._queued_text_requests[0]
        self.assertIs(controller._queued_selections[request_id], selection)
        controller._steer_queued_request(request_id)
        response.show_selected_area_queue_notice.assert_called_once()
        self.assertEqual(len(controller._queued_text_requests), 1)
        controller._delete_queued_request(request_id)
        self.assertNotIn(request_id, controller._queued_selections)

    def test_graph_calls_real_planning_path_with_and_without_selection(self):
        service = object.__new__(DesktopActionService)
        service._screen_capture = Mock()
        service._screen_capture.environment_context.return_value = '{}'
        service._window_manager = Mock()
        service._window_manager.running_window_context.return_value = []
        service._tool_registry = Mock()
        service._tool_registry.capability_context.return_value = None
        service._diagnostics = Mock()
        service._local_plan_execution_limit_provider = None
        service._local_plan_step_limit_provider = None
        service._plan_request_with_tools = Mock(return_value=RequestPlan(
            intent=RequestIntent.CLARIFY, message='What text should I fix?'
        ))
        window = PointerWindowContext((250, 300), (42, 7))
        images = (Mock(), Mock())
        for selected in (False, True):
            with self.subTest(selected=selected):
                options = {}
                if selected:
                    options = {
                        'pointer_window': window,
                        'selected_region': (200, 250, 300, 350),
                        'selected_evidence': ({'title': 'Editor'}, images),
                    }
                graph = build_voice_request_graph(
                    diagnostics=Mock(), request_id='test', transcriber=Mock(), api_key='test',
                    model_id='model', transcription_model='speech', desktop_action_handler=service,
                    expected_foreground_identity=None, pointer_animation_enabled=False,
                    use_native_cursor=False, **options,
                )
                result = graph.invoke({'transcript': 'fix grammar'})
                self.assertEqual(result['answer'], 'What text should I fix?')
                call = service._plan_request_with_tools.call_args
                self.assertEqual(call.kwargs['initial_screens'], images if selected else ())
                environment = json.loads(call.args[3])
                self.assertEqual('hovered_window' in environment, selected)
