import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


from desktop_agent.application.voice_request_service import VoiceRequestService
from desktop_agent.domain.desktop_action import RequestIntent, RequestPlan
from desktop_agent.domain.providers import Provider
from desktop_agent.domain.settings import AppSettings
from desktop_agent.infrastructure.conversation_history import ConversationHistory


class ConversationHistoryTests(unittest.TestCase):































    def test_text_requests_persist_and_reuse_selected_history(self):
        from desktop_agent.application.usage_context import conversation_history_context

        with tempfile.TemporaryDirectory() as directory:
            store = ConversationHistory(Path(directory) / "history.sqlite3")
            settings = AppSettings()
            repository = Mock()
            repository.load.return_value = settings
            secret_store = Mock()
            secret_store.get.return_value = "test-key"
            diagnostics = Mock()
            diagnostics.request_directory.return_value = Path(directory)
            handler = Mock()
            handler.capture_foreground_identity.return_value = None
            seen = []

            def plan(*_args, **_kwargs):
                seen.append(conversation_history_context.get())
                return RequestPlan(intent=RequestIntent.CLARIFY, message="Which mode?")

            handler.plan_request.side_effect = plan
            transcriber = Mock()
            service = VoiceRequestService(
                settings_repository=repository,
                secret_store=secret_store,
                transcriber=transcriber,
                transcribers={Provider.OPENROUTER: transcriber},
                diagnostics=diagnostics,
                desktop_action_handler=handler,
                conversation_history=store,
            )
            profile = service.prepare()
            service.process_text(profile, "Open Calculator", "first")
            service.process_text(profile, "Use scientific mode", "second")
            self.assertEqual(
                seen, [(), (("user", "Open Calculator"), ("assistant", "Which mode?"))]
            )
            self.assertEqual(len(store.messages(store.current_id())), 4)

    def test_sessions_persist_and_keep_messages_separate(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "conversations.sqlite3"
            store = ConversationHistory(path)
            first = store.ensure_current()
            store.append_turn(first, "Open Calculator", "Calculator is open")
            second = store.new_conversation()
            store.append_turn(second, "Open Paint", "Paint is open")
            reopened = ConversationHistory(path)
            self.assertEqual(
                {row[1] for row in reopened.list_conversations()}, {"Open Calculator", "Open Paint"}
            )
            self.assertTrue(reopened.select(first))
            self.assertEqual(
                reopened.messages(first),
                [
                    ("user", "Open Calculator"),
                    ("assistant", "Calculator is open"),
                ],
            )
            self.assertEqual(reopened.messages(second, limit=1), [("assistant", "Paint is open")])
            self.assertFalse(reopened.select("missing"))
            self.assertEqual(reopened.current_id(), first)










if __name__ == "__main__":
    unittest.main()
