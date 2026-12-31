"""Voice activation preserves tray visibility and conversation history."""
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QEvent, QEasingCurve, QPoint, QPointF, Qt
from PySide6.QtGui import QFont, QHelpEvent, QTextDocument
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel

from desktop_agent.domain.interaction import InteractionState
from desktop_agent.domain.screen_answer import ScreenAnswerStyle
from desktop_agent.domain.voice_request import VoiceAnswer
from desktop_agent.infrastructure.conversation_history import ConversationHistory
from desktop_agent.ui.companion_message import CompanionMessage
from desktop_agent.ui.design_tokens import CORNERS
from desktop_agent.ui.floating_reply import FloatingReply
from desktop_agent.ui.quick_input import QuickInput
from desktop_agent.ui.response_window import ResponseWindow
from desktop_agent.ui.system_tray import MunshiSystemTray
from desktop_agent.ui.voice_request_controller import VoiceRequestController


class TrayVoiceHistoryTests(unittest.TestCase):
    def test_voice_capture_stays_hidden_and_answer_survives_restore(self):
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as folder:
            history = ConversationHistory(Path(folder) / "history.sqlite3")
            window = ResponseWindow(history)
            window.enable_system_tray(lambda: True)
            window.show()
            QTest.qWait(50)
            window.close()
            self.assertTrue(window._hidden_to_tray)
            self.assertFalse(window.isVisible())
            self.assertFalse(window.show_voice_capture())
            self.assertFalse(window.isVisible())
            window.dismiss_voice_capture()
            conversation = history.ensure_current()
            window.begin_activity("request-1")
            history.append_turn(conversation, "Where is Calculator?", "Open Start.")
            window.show_answer(VoiceAnswer(transcript="Where is Calculator?", answer="Open Start."))
            self.assertFalse(window.isVisible())
            self.assertEqual(history.messages(conversation), [("user", "Where is Calculator?"), ("assistant", "Open Start.")])
            window.restore_from_tray()
            self.assertTrue(window.isVisible())
            self.assertEqual(window.conversation_list.count(), 1)
            self.assertIn("Open Start.", window.answer_text.toPlainText())
            window._exit_requested = True
            window.close()
            app.processEvents()

    def test_tray_voice_action_does_not_restore_window(self):
        window = SimpleNamespace(microphone_requested=Mock(), show_workspace=Mock(), restore_from_tray=Mock())
        tray = SimpleNamespace(_window=window, _refresh_actions=Mock(), voice_action=Mock())
        tray.voice_action.isEnabled.return_value = True
        MunshiSystemTray._ask_with_voice(tray)
        window.microphone_requested.emit.assert_called_once()
        window.restore_from_tray.assert_not_called()
        window.show_workspace.assert_not_called()

    def test_tray_provides_native_tooltip(self):
        app = QApplication.instance() or QApplication([])
        window = ResponseWindow()
        window._exit_requested = True
        self.addCleanup(window.close)
        tray = MunshiSystemTray(app, window)
        self.addCleanup(tray.icon.hide)
        self.assertEqual(tray.icon.toolTip(), "Munshi")

    @patch("desktop_agent.ui.companion_message.reduce_motion", return_value=False)
    @patch("desktop_agent.ui.floating_reply.reduce_motion", return_value=False)
    def test_floating_replies_grow_word_by_word_without_opening_chat(self, _growth_motion, _reveal_motion):
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as folder:
            history = ConversationHistory(Path(folder) / "history.sqlite3")
            window = ResponseWindow(history)
            bar = QuickInput(window)
            reply = FloatingReply(bar)
            try:
                controller = VoiceRequestController(
                    service=Mock(), cursor_session=Mock(), response_window=window,
                    settings_window=Mock(), diagnostics=Mock(), pointer_input=Mock(),
                    audio_capture_worker_factory=Mock(), quick_input=bar,
                )
                controller.floating_reply_requested.connect(reply.show_reply)
                drawn = []
                controller.screen_answer_requested.connect(lambda text, style, location: drawn.append((text, style, location)))
                conversation = history.ensure_current()
                bar.show_input(activate=False)
                app.processEvents()
                initial_focus = app.activeWindow()
                controller._state = InteractionState.PROCESSING
                controller._floating_text_running = True
                text = "Hello! How can I help you today? I can find a file, sort a folder, or help you learn a new app."
                history.append_turn(conversation, "hello", text)
                controller._on_request_completed(VoiceAnswer("hello", text, input_mode="text"))

                self.assertTrue(reply.isVisible())
                self.assertEqual(reply._reply_document.toPlainText(), "Hello!")
                outline = reply._card_bounds()
                label = reply._label.geometry()
                top_padding = label.top() - outline.top()
                bottom_padding = outline.bottom() - label.bottom() - 1
                self.assertEqual(top_padding, bottom_padding)
                self.assertEqual(outline.right() - reply._reply_outline().elementAt(0).x, CORNERS.squircle)
                self.assertGreater(reply.y(), bar.geometry().bottom())
                self.assertTrue(reply.windowFlags() & Qt.WindowType.WindowDoesNotAcceptFocus)
                self.assertFalse(reply.windowFlags() & Qt.WindowType.WindowTransparentForInput)
                self.assertFalse(reply.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents))
                self.assertFalse(window.isVisible())
                self.assertIs(app.activeWindow(), initial_focus)
                self.assertEqual(history.messages(conversation)[-1], ("assistant", text))
                first_width = reply.width()
                caret = reply._caret_motion
                self.assertEqual(caret.duration(), 90)
                self.assertEqual(caret.easingCurve().type(), QEasingCurve.Type.OutQuad)
                self.assertEqual(reply._growth.duration(), 165)
                self.assertEqual(reply._growth.easingCurve().type(), QEasingCurve.Type.OutCubic)
                first_position = reply._caret_position
                reply._next_word_at = 0
                reply._tick()
                self.assertEqual(reply._caret_position, first_position)
                caret.setCurrentTime(caret.duration() // 2)
                self.assertGreater(reply._caret_position.x(), first_position.x())
                self.assertLess(reply._caret_position.x(), reply._caret_target.x())
                caret.setCurrentTime(caret.duration())
                self.assertEqual(reply._caret_position, reply._caret_target)
                reply._growth.setCurrentTime(reply._growth.duration())
                self.assertEqual(reply._reply_document.toPlainText(), "Hello! How")
                self.assertGreater(reply.width(), first_width)
                first_line_y = reply._caret_target.y()
                rightmost = reply._caret_target.x()
                while reply._shown < len(reply._frames) and reply._caret_target.y() <= first_line_y:
                    rightmost = max(rightmost, reply._caret_target.x())
                    reply._next_word_at = 0
                    reply._tick()
                self.assertGreater(reply._caret_target.y(), first_line_y)
                self.assertLess(reply._caret_target.x(), rightmost)
                self.assertEqual(reply._caret_position, reply._caret_target)
                self.assertEqual(caret.state(), caret.State.Stopped)
                self.assertEqual(reply._growth.state(), reply._growth.State.Stopped)
                self.assertEqual(reply._tail_growth.state(), reply._tail_growth.State.Stopped)
                largest_dot = reply._CARET_RADIUS * reply._pulse.startValue()
                document = reply._reply_document
                last_block = document.lastBlock()
                last_line = last_block.layout().lineAt(last_block.layout().lineCount() - 1)
                line_top = reply._label.y() + document.documentLayout().blockBoundingRect(last_block).y() + last_line.y()
                self.assertAlmostEqual(reply._caret_center(largest_dot).y(), line_top + last_line.height() / 2)
                outline = reply._reply_outline()
                right_edge = reply._card_bounds().right()
                self.assertEqual(right_edge - outline.elementAt(0).x, CORNERS.squircle)
                shoulder_end = QPointF(right_edge - CORNERS.squircle, reply._step_y)
                self.assertTrue(any(
                    QPointF(outline.elementAt(i).x, outline.elementAt(i).y) == shoulder_end
                    for i in range(outline.elementCount())
                ))
                probe_x = (reply._caret_position.x() + reply._card_bounds().right()) / 2
                self.assertTrue(outline.contains(QPointF(probe_x, first_line_y)))
                self.assertFalse(outline.contains(QPointF(probe_x, reply._caret_position.y())))
                self.assertFalse(outline.contains(reply._caret_position))
                tail = reply._tail_growth
                original_edge = reply._tail_edge
                reply._next_word_at = 0
                reply._tick()
                target_edge = reply._caret_target.x() - reply._CARET_CLEARANCE
                self.assertEqual(reply._tail_edge, original_edge)
                tail.setCurrentTime(tail.duration() // 2)
                self.assertGreater(reply._tail_edge, original_edge)
                self.assertLess(reply._tail_edge, target_edge)
                tail.setCurrentTime(tail.duration())
                self.assertEqual(reply._tail_edge, target_edge)

                reply.dismiss()
                bar.hide()
                controller._state = InteractionState.PROCESSING
                controller._voice_shortcut_from_tray = True
                controller._on_request_completed(VoiceAnswer("hello", text))
                self.assertTrue(reply.isVisible())
                self.assertFalse(bar.isVisible())
                self.assertFalse(window.isVisible())

                reply.dismiss()
                controller._state = InteractionState.PROCESSING
                controller._floating_text_running = True
                style = ScreenAnswerStyle(position="top right")
                controller._on_request_completed(VoiceAnswer("show it", text, input_mode="text", screen_answer_style=style))
                self.assertEqual(drawn, [(text, style, window.current_reply_location())])
                self.assertFalse(reply.isVisible())

                controller._state = InteractionState.PROCESSING
                controller._on_request_completed(VoiceAnswer("hello", text, input_mode="text"))
                self.assertTrue(window.isVisible())
                self.assertFalse(reply.isVisible())
            finally:
                reply.close()
                bar.close()
                window._exit_requested = True
                window.close()
                app.processEvents()

    @patch("desktop_agent.ui.companion_message.reduce_motion", return_value=False)
    def test_italic_answer_is_formatted_in_chat_and_during_reveal(self, _reduce_motion):
        app = QApplication.instance() or QApplication([])
        window = ResponseWindow()
        bar = QuickInput(window)
        reply = FloatingReply(bar)
        try:
            window.show_answer(VoiceAnswer("Say hello to me in italics?", "*Hello!*"), present=False)
            assistant = window.findChild(QLabel, "assistantMessage")
            rendered = QTextDocument()
            rendered.setHtml(assistant.text())
            self.assertEqual(rendered.toPlainText(), "Hello!")
            self.assertTrue(rendered.begin().begin().fragment().charFormat().fontItalic())
            assistant._select_all()
            self.assertEqual(assistant.selectedText(), "Hello!")

            reply.show_reply("*Hello!*")
            self.assertEqual(reply._reply_document.toPlainText(), "Hello!")
            self.assertTrue(reply._reply_document.begin().begin().fragment().charFormat().fontItalic())

            reply.show_reply("*Hello there* **friend**")
            self.assertEqual(reply._reply_document.toPlainText(), "Hello")
            self.assertTrue(reply._reply_document.begin().begin().fragment().charFormat().fontItalic())
            reply._next_word_at = 0
            reply._tick()
            self.assertEqual(reply._reply_document.toPlainText(), "Hello there")
            self.assertTrue(reply._reply_document.begin().begin().fragment().charFormat().fontItalic())
            reply._next_word_at = 0
            reply._tick()
            block = reply._reply_document.lastBlock()
            tail = block.end()
            tail -= 1
            self.assertEqual(tail.fragment().text(), "friend")
            self.assertEqual(tail.fragment().charFormat().fontWeight(), QFont.Weight.Black)
        finally:
            reply.close()
            bar.close()
            window._exit_requested = True
            window.close()
            app.processEvents()

    @patch("desktop_agent.ui.companion_message.reduce_motion", return_value=False)
    def test_markdown_blocks_and_links_survive_chat_and_desktop_rendering(self, _reduce_motion):
        app = QApplication.instance() or QApplication([])
        window = ResponseWindow()
        bar = QuickInput(window)
        reply = FloatingReply(bar)
        text = (
            "# Heading\n\n> A quote\n\n- A list\n\n```py\nprint(1)\n```\n\n"
            "| A | B |\n|---|---|\n| First | Later |\n\n"
            "[Open](https://example.com) [Local](file:///private) ![Photo](https://example.com/photo.png)"
        )
        try:
            window.show_answer(VoiceAnswer("Use Markdown", text), present=False)
            assistant = window.findChild(QLabel, "assistantMessage")
            reply.show_reply(text)
            while reply._shown < len(reply._frames) and "<table" not in reply._reply_document.toHtml():
                reply._next_word_at = 0
                reply._tick()
            block = reply._reply_document.begin()
            while block.isValid() and block.text() != "Later":
                block = block.next()
            self.assertTrue(block.isValid())
            hidden = block.begin().fragment().charFormat().foreground().color()
            self.assertEqual(hidden.alpha(), 0)

            while reply._shown < len(reply._frames):
                reply._next_word_at = 0
                reply._tick()
            for html in (assistant.text(), reply._reply_document.toHtml()):
                for feature in ("<h1", "<ul", "<pre", "<table", 'href="https://example.com"'):
                    self.assertIn(feature, html)
                self.assertIn("A quote", html)
                self.assertNotIn('href="file:', html)
                self.assertNotIn("<img", html)
                self.assertIn("Photo", html)
        finally:
            reply.close()
            bar.close()
            window._exit_requested = True
            window.close()
            app.processEvents()

    @patch("desktop_agent.ui.companion_message.reduce_motion", return_value=True)
    def test_hover_holds_both_answer_cards_and_copy_includes_the_markdown(self, _reduce_motion):
        app = QApplication.instance() or QApplication([])
        window = ResponseWindow()
        window._exit_requested = True
        bar = QuickInput(window)
        drawing = CompanionMessage()
        reply = FloatingReply(bar)
        self.addCleanup(window.close)
        self.addCleanup(bar.close)
        self.addCleanup(drawing.close)
        self.addCleanup(reply.close)
        markdown = "| A | B |\n|---|---|\n| *First* | Second |"
        outside = QPoint(-10000, -10000)
        clipboard = Mock()
        with (
            patch("desktop_agent.ui.companion_message.QCursor") as cursor,
            patch("desktop_agent.ui.companion_message.monotonic") as clock,
            patch("desktop_agent.ui.companion_message.QGuiApplication.clipboard", return_value=clipboard),
        ):
            for card, show in (
                (drawing, lambda: drawing.show_screen_answer(markdown, ScreenAnswerStyle(position="center"))),
                (reply, lambda: reply.show_reply(markdown)),
            ):
                with self.subTest(card=type(card).__name__):
                    cursor.pos.return_value = outside
                    clock.return_value = 1.0
                    show()
                    self.assertFalse(card.windowFlags() & Qt.WindowType.WindowTransparentForInput)
                    self.assertFalse(card._copy_button.isVisible())

                    cursor.pos.return_value = card.geometry().center()
                    card._tick()
                    self.assertIsNone(card._hide_at)
                    self.assertTrue(card._copy_button.isVisible())
                    cursor.pos.return_value = card.mapToGlobal(card._copy_button.geometry().center())
                    clock.return_value += card._read_time() + 5
                    card._tick()
                    self.assertTrue(card.isVisible())
                    QTest.mouseClick(card._copy_button, Qt.MouseButton.LeftButton)
                    contents = clipboard.setMimeData.call_args.args[0]
                    self.assertEqual(contents.text(), markdown)
                    self.assertIn("<table", contents.html())

                    cursor.pos.return_value = outside
                    card._tick()
                    self.assertFalse(card._copy_button.isVisible())
                    self.assertAlmostEqual(card._hide_at, clock.return_value + card._read_time())
                    clock.return_value = card._hide_at
                    card._tick()
                    self.assertFalse(card.isVisible())

            drawing.show_message("Click here")
            self.assertTrue(drawing.windowFlags() & Qt.WindowType.WindowTransparentForInput)
            self.assertFalse(drawing._copy_button.isVisible())
            drawing.dismiss()
        app.processEvents()

    @patch("desktop_agent.ui.companion_message.reduce_motion", return_value=True)
    def test_answer_tooltips_prefer_below_unless_the_screen_edge_blocks_them(self, _reduce_motion):
        app = QApplication.instance() or QApplication([])
        window = ResponseWindow()
        window._exit_requested = True
        bar = QuickInput(window)
        for card in (CompanionMessage(), FloatingReply(bar)):
            self.addCleanup(card.close)
            card.show_screen_answer("An answer", ScreenAnswerStyle(position="center"), ("chat", 1))
            bounds = card.screen().availableGeometry()
            with patch("desktop_agent.ui.companion_message.QCursor") as cursor:
                cursor.pos.return_value = card.geometry().center()
                card._tick()
            popup = window._tooltip_controller.popup
            for button in card._answer_buttons:
                with self.subTest(card=type(card).__name__, action=button.accessibleName()):
                    for y, fits_below in (
                        (bounds.center().y(), True),
                        (bounds.bottom() + 1 - card.height(), False),
                    ):
                        card.move(bounds.left(), y)
                        local = button.rect().center()
                        event = QHelpEvent(QEvent.Type.ToolTip, local, button.mapToGlobal(local))
                        QApplication.sendEvent(button, event)
                        self.assertTrue(popup.isVisible())
                        self.assertTrue(bounds.contains(popup.geometry()))
                        button_top = button.mapToGlobal(QPoint()).y()
                        if fits_below:
                            self.assertGreaterEqual(popup.y(), button_top + button.height())
                        else:
                            self.assertLess(popup.geometry().bottom(), button_top)
            card.dismiss()
            self.assertFalse(popup.isVisible())
        bar.close()
        window.close()
        app.processEvents()

    @patch("desktop_agent.ui.companion_message.reduce_motion", return_value=True)
    def test_pin_keeps_an_answer_visible_and_open_in_chat_uses_its_conversation(self, _reduce_motion):
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as folder:
            history = ConversationHistory(Path(folder) / "history.sqlite3")
            window = ResponseWindow(history)
            window._exit_requested = True
            bar = QuickInput(window)
            pinned = CompanionMessage()
            floating = FloatingReply(bar)
            drawing = CompanionMessage()
            try:
                original = history.ensure_current()
                history.append_turn(original, "question", "Original answer")
                window.show_answer(VoiceAnswer("question", "Original answer"), present=False)
                location = window.current_reply_location()
                self.assertEqual(location, (original, 1))
                other = history.new_conversation()
                history.append_turn(other, "later question", "Later answer")
                window.show_answer(VoiceAnswer("later question", "Later answer"), present=False)

                with (
                    patch("desktop_agent.ui.companion_message.QCursor") as cursor,
                    patch("desktop_agent.ui.companion_message.monotonic") as clock,
                ):
                    clock.return_value = 1.0
                    cursor.pos.return_value = QPoint(100, 100)
                    for card, show in (
                        (floating, lambda: floating.show_reply("Original answer", location)),
                        (drawing, lambda: drawing.show_screen_answer(
                            "Original answer", ScreenAnswerStyle(position="center"), location,
                        )),
                    ):
                        with self.subTest(card=type(card).__name__):
                            show()
                            card.pin_requested.connect(lambda source=card: pinned.show_pinned_answer(source))
                            cursor.pos.return_value = card.geometry().center()
                            card._tick()
                            self.assertTrue(card._pin_button.isVisible())
                            self.assertTrue(card._chat_button.isVisible())
                            QTest.mouseClick(card._pin_button, Qt.MouseButton.LeftButton)
                            card.dismiss()
                            self.assertEqual(pinned._pin_button.accessibleName(), "Unpin")
                            self.assertIsNone(pinned._hide_at)

                    drawing.show_screen_answer("New temporary answer")
                    cursor.pos.return_value = QPoint(-10000, -10000)
                    clock.return_value += 1000
                    pinned._tick()
                    self.assertTrue(pinned.isVisible())
                    self.assertEqual(pinned._source_message, "Original answer")

                    cursor.pos.return_value = pinned.geometry().center()
                    pinned._tick()
                    pinned.chat_requested.connect(window.open_overlay_reply)
                    QTest.mouseClick(pinned._chat_button, Qt.MouseButton.LeftButton)
                    app.processEvents()
                    self.assertTrue(window.isVisible())
                    self.assertEqual(history.current_id(), original)
                    self.assertEqual(history.messages(original), [("user", "question"), ("assistant", "Original answer")])
                    self.assertTrue(pinned.isVisible())

                    pinned.pin_requested.connect(pinned.keep_pinned)
                    QTest.mouseClick(pinned._pin_button, Qt.MouseButton.LeftButton)
                    self.assertEqual(pinned._pin_button.accessibleName(), "Pin")
                    QTest.mouseClick(pinned._pin_button, Qt.MouseButton.LeftButton)
                    self.assertEqual(pinned._pin_button.accessibleName(), "Unpin")
                    QTest.mouseClick(pinned._pin_button, Qt.MouseButton.LeftButton)
                    cursor.pos.return_value = QPoint(-10000, -10000)
                    pinned._tick()
                    clock.return_value = pinned._hide_at
                    pinned._tick()
                    self.assertFalse(pinned.isVisible())
            finally:
                drawing.close()
                floating.close()
                pinned.close()
                bar.close()
                window.close()
                app.processEvents()

    def test_new_chat_selects_separate_session(self):
        with tempfile.TemporaryDirectory() as folder:
            history = ConversationHistory(Path(folder) / "history.sqlite3")
            first = history.ensure_current()
            history.append_turn(first, "Question one", "Answer one")
            second = history.new_conversation()
            history.append_turn(second, "Question two", "Answer two")
            self.assertNotEqual(first, second)
            self.assertEqual(history.messages(first), [("user", "Question one"), ("assistant", "Answer one")])
            self.assertEqual(history.messages(second), [("user", "Question two"), ("assistant", "Answer two")])


if __name__ == "__main__":
    unittest.main()
