"""Bounded document reads and verified, selection-only replacements."""
import unittest
from types import SimpleNamespace
from unittest.mock import Mock
from unittest.mock import patch

from desktop_agent.application.sequence_tools import SequenceContext, register_sequence_actions
from desktop_agent.application.tool_registry import ToolRegistry
from desktop_agent.application.window_tool_session import WindowToolSession, window_tool_session
from desktop_agent.domain.desktop_action import RequestIntent, RequestPlan, TextEditMode
from desktop_agent.domain.text_limits import MAX_DOCUMENT_CHUNK_CHARACTERS
from desktop_agent.platform.windows.text_input import WindowsTextInput
from desktop_agent.platform.windows.ui_automation import WindowsUIAutomation


class DocumentEditingTests(unittest.TestCase):
    def setUp(self):
        self.identity = (11, 22)
        self.manager = Mock()
        self.session = WindowToolSession(self.manager)
        self.window_id = self.session.register(self.identity)
        self.token = window_tool_session.set(self.session)
        self.text = "First sentence.\nBad speling.\nLast sentence."
        self.observer = Mock()
        self.observer.focused_document_snapshot.side_effect = lambda *_: ((1, 2), self.text)
        self.observer.document_snapshot.side_effect = lambda *_: ((1, 2), self.text)
        self.observer.select_verified_document_text.side_effect = self.select
        self.observer.select_verified_document_end.side_effect = self.select_end
        self.keyboard = Mock()
        self.keyboard.type_text.side_effect = self.write
        self.service = SimpleNamespace(_observer=self.observer, _text_input=self.keyboard)
        self.registry = ToolRegistry()
        register_sequence_actions(self.registry, self.service)
        self.ctx = SequenceContext(transcript="Fix spelling", plan=RequestPlan(intent=RequestIntent.GUIDE),
                                   request_id="r", animate=False, use_native_cursor=True)

    def tearDown(self):
        window_tool_session.reset(self.token)
        self.session.close()

    def select(self, identity, runtime_id, original_document, old):
        if identity != self.identity or runtime_id != (1, 2) or original_document != self.text:
            raise ValueError("document_changed")
        self.selected = old

    def write(self, value, *, mode, preflight):
        self.assertEqual(mode, TextEditMode.REPLACE_SELECTION)
        preflight()
        if self.selected is None:
            self.text += value
        else:
            self.text = self.text.replace(self.selected, value, 1)
        return len(value)

    def select_end(self, identity, runtime_id, original_document):
        if identity != self.identity or runtime_id != (1, 2) or original_document != self.text:
            raise ValueError("document_changed")
        self.selected = None

    def snapshot(self):
        return self.registry.call("read_focused_document", {"window_id": self.window_id})

    def test_chunked_read_and_verified_replacement_preserve_surrounding_text(self):
        self.text = "x" * (MAX_DOCUMENT_CHUNK_CHARACTERS + 3) + " Bad speling."
        first = self.snapshot()
        self.assertEqual(first.next_offset, MAX_DOCUMENT_CHUNK_CHARACTERS)
        second = self.registry.call("read_focused_document", {"window_id": self.window_id, "snapshot_id": first.snapshot_id, "offset": first.next_offset})
        self.assertEqual(first.text + second.text, self.text)
        result = self.registry.call("sequence_replace_document_text", {"window_id": self.window_id, "snapshot_id": first.snapshot_id, "original_text": "Bad speling.", "replacement_text": "Correct spelling."}, execution_context=self.ctx)
        self.assertTrue(result.verified)
        self.assertEqual(self.text, "x" * (MAX_DOCUMENT_CHUNK_CHARACTERS + 3) + " Correct spelling.")

    def test_stale_or_ambiguous_passage_never_types(self):
        snapshot = self.snapshot()
        self.text += " changed"
        args = {"window_id": self.window_id, "snapshot_id": snapshot.snapshot_id, "original_text": "Bad speling.", "replacement_text": "Correct spelling."}
        with self.assertRaises(ValueError):
            self.registry.call("sequence_replace_document_text", args, execution_context=self.ctx)
        self.assertEqual(self.text, "First sentence.\nBad speling.\nLast sentence. changed")
        self.text = "ababa"
        args.update(snapshot_id=self.snapshot().snapshot_id, original_text="aba")
        with self.assertRaises(ValueError):
            self.registry.call("sequence_replace_document_text", args, execution_context=self.ctx)

    def test_selection_mode_never_sends_ctrl_a_and_requires_preflight(self):
        keyboard = WindowsTextInput.__new__(WindowsTextInput)
        keyboard._send_virtual_key = Mock()
        keyboard._position_caret(TextEditMode.REPLACE_SELECTION)
        keyboard._send_virtual_key.assert_not_called()
        keyboard._action_approval = None
        with self.assertRaisesRegex(ValueError, "selection_preflight_required"):
            keyboard.type_text("replacement", mode=TextEditMode.REPLACE_SELECTION)

    def test_append_uses_fresh_snapshot_and_preserves_existing_content(self):
        old = self.text
        snapshot = self.snapshot()
        args = {"window_id": self.window_id, "snapshot_id": snapshot.snapshot_id, "text": "\nNew paragraph."}
        result = self.registry.call("sequence_append_document_text", args, execution_context=self.ctx)
        self.assertTrue(result.verified)
        self.assertEqual(self.text, old + args["text"])
        with self.assertRaises(ValueError):
            self.registry.call("sequence_append_document_text", args, execution_context=self.ctx)
        self.assertEqual(self.text, old + args["text"])

    def test_ten_thousand_word_snapshot_can_be_read_in_bounded_chunks(self):
        self.text = " ".join(f"word{index}" for index in range(10_000))
        page = self.snapshot()
        chunks = [page.text]
        while page.next_offset is not None:
            page = self.registry.call("read_focused_document", {"window_id": self.window_id,
                "snapshot_id": page.snapshot_id, "offset": page.next_offset})
            self.assertLessEqual(len(page.text), MAX_DOCUMENT_CHUNK_CHARACTERS)
            chunks.append(page.text)
        self.assertEqual("".join(chunks), self.text)

    def test_background_document_read_is_read_only_and_rejects_ambiguity(self):
        observer = WindowsUIAutomation()
        observer.foreground_identity = Mock(return_value=(90, 91))
        element = SimpleNamespace(CurrentIsPassword=False, GetRuntimeId=lambda: [4, 5])
        control = Mock()
        control.element_info = SimpleNamespace(control_type="Pane", process_id=22, element=element)
        control.is_visible.return_value = True
        control.is_enabled.return_value = True
        control.iface_text.DocumentRange.GetText.return_value = "Test document"
        target = Mock()
        target.element_info = SimpleNamespace(process_id=22)
        target.iter_descendants.return_value = iter([control])
        desktop = Mock()
        desktop.window.return_value.wrapper_object.return_value = target
        with patch("pywinauto.Desktop", return_value=desktop):
            self.assertEqual(observer.document_snapshot(self.identity, 100), ((4, 5), "Test document"))
            target.iter_descendants.return_value = iter([control, control])
            with self.assertRaisesRegex(ValueError, "document_target_ambiguous"):
                observer.document_snapshot(self.identity, 100)
        control.set_focus.assert_not_called()
        control.iface_text.DocumentRange.Select.assert_not_called()


if __name__ == "__main__":
    unittest.main()
