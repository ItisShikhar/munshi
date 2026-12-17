"""Avoid expensive planning for clearly corrupt voice transcripts."""

import unittest
from unittest.mock import Mock

from desktop_agent.agent.voice_graph import build_voice_request_graph
from desktop_agent.domain.desktop_action import RequestIntent, RequestPlan
from desktop_agent.domain.transcript_quality import unusable_transcript_reason


class TranscriptQualityTests(unittest.TestCase):
    def graph(self, transcript):
        diagnostics = Mock()
        transcriber = Mock()
        transcriber.transcribe.return_value = transcript
        handler = Mock()
        handler.plan_request.return_value = RequestPlan(intent=RequestIntent.CLARIFY, message="What next?")
        graph = build_voice_request_graph(
            diagnostics=diagnostics, request_id="request", transcriber=transcriber,
            api_key="test", model_id="test", transcription_model="test",
            desktop_action_handler=handler, expected_foreground_identity=None,
            pointer_animation_enabled=False, use_native_cursor=True,
        )
        return graph, diagnostics, handler

    def test_clear_non_speech_and_corrupt_transcriptions_skip_planning(self):
        for transcript in ("*thud*", "[MUSIC]", "Joesley Lund\ufffdü"):
            with self.subTest(transcript=transcript):
                graph, diagnostics, handler = self.graph(transcript)
                state = graph.invoke({"audio_wav": b"audio"})
                handler.plan_request.assert_not_called()
                diagnostics.save_transcript.assert_called_once_with("request", transcript)
                self.assertEqual(state["request_plan"].intent, RequestIntent.CLARIFY)
                self.assertIn("try", state["answer"].lower())
                diagnostics.save_answer.assert_called_once()

    def test_valid_short_and_multilingual_transcripts_reach_planner(self):
        for transcript in ("Stop", "हाँ", "設定", "Open calculator", "thud"):
            with self.subTest(transcript=transcript):
                self.assertIsNone(unusable_transcript_reason(transcript))
                graph, _diagnostics, handler = self.graph(transcript)
                graph.invoke({"audio_wav": b"audio"})
                handler.plan_request.assert_called_once()

    def test_typed_text_is_not_subject_to_voice_filter(self):
        graph, _diagnostics, handler = self.graph("unused")
        graph.invoke({"transcript": "[music]"})
        handler.plan_request.assert_called_once()
