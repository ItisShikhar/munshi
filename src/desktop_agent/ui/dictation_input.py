from __future__ import annotations

import re
from difflib import SequenceMatcher

from PySide6.QtGui import QTextCursor
from PySide6.QtWidgets import QPlainTextEdit

from desktop_agent.i18n import translate


class DictationInput(QPlainTextEdit):
    """A text editor that merges live speech revisions with the user's edits."""

    def __init__(self, parent=None, *, placeholder: str) -> None:
        super().__init__(parent)
        self._dictation_range: tuple[int, int] | None = None
        self._last_transcript = ""
        self._edited_transcript = ""
        self._dictation_edited = False
        self._updating_dictation = False
        self.document().contentsChange.connect(self._track_dictation_edit)
        self._placeholder = placeholder
        self._transcribing = False
        self.textChanged.connect(self._refresh_placeholder)
        self._refresh_placeholder()

    def set_transcribing(self, active: bool) -> None:
        self._transcribing = active
        self._refresh_placeholder()

    def _refresh_placeholder(self, *, focused: bool | None = None) -> None:
        if focused is None:
            focused = self.hasFocus()
        if self._transcribing:
            placeholder = "" if focused or not self.document().isEmpty() else translate("Transcribing…")
        else:
            placeholder = translate(self._placeholder)
        self.setPlaceholderText(placeholder)

    def focusInEvent(self, event) -> None:
        super().focusInEvent(event)
        self._refresh_placeholder(focused=True)

    def focusOutEvent(self, event) -> None:
        super().focusOutEvent(event)
        self._refresh_placeholder(focused=False)

    def has_dictated_text(self) -> bool:
        return self._dictation_range is not None and bool(self._last_transcript.strip())

    def can_send_dictation(self) -> bool:
        return self._dictation_range == (0, self.document().characterCount() - 1) and not self._dictation_edited

    def begin_dictation(self) -> None:
        end = self.document().characterCount() - 1
        self._dictation_range = (end, end)
        self._last_transcript = ""
        self._edited_transcript = ""
        self._dictation_edited = False

    def _track_dictation_edit(self, position: int, removed: int, added: int) -> None:
        if self._dictation_range is None or self._updating_dictation:
            return
        start, end = self._dictation_range
        if position + removed <= start:
            delta = added - removed
            self._dictation_range = (start + delta, end + delta)
        elif position < end:
            self._dictation_edited = True
            if position >= start and position + removed <= end:
                self._dictation_range = (start, end + added - removed)
            else:
                # An edit straddled the draft and the dictation. Keep it intact
                # and append subsequent speech in a new range.
                self._edited_transcript = self._last_transcript
                end = self.document().characterCount() - 1
                self._dictation_range = (end, end)

    def update_dictation(self, text: str) -> None:
        if self._dictation_range is None or text == self._last_transcript:
            return
        previous = self._last_transcript
        self._last_transcript = text
        if self._edited_transcript:
            original = self._edited_transcript.split()
            words = text.split()
            # Only append speech beyond the edited words. Provider corrections
            # to the earlier text must not overwrite what the user typed.
            operation, _, _, start, end = SequenceMatcher(
                None, original, words, autojunk=False,
            ).get_opcodes()[-1]
            text = " ".join(words[start:end]) if operation == "insert" else ""
        elif self._dictation_edited:
            start, end = self._dictation_range
            cursor = QTextCursor(self.document())
            cursor.setPosition(start)
            cursor.setPosition(end, QTextCursor.MoveMode.KeepAnchor)
            current = cursor.selectedText().replace("\u2029", "\n")
            text = self._merge_dictation_revision(previous, current, text)
        self._replace_dictation(text)

    @staticmethod
    def _merge_dictation_revision(previous: str, current: str, revised: str) -> str:
        def tokens(text):
            return re.findall(r"\w+|[^\w\s]+|\s+", text)

        base = tokens(previous.lstrip())

        def changes(text):
            updated = tokens(text.lstrip())
            return [
                (start, end, updated[new_start:new_end])
                for kind, start, end, new_start, new_end in
                SequenceMatcher(None, base, updated, autojunk=False).get_opcodes()
                if kind != "equal"
            ]

        manual = changes(current)
        accepted = [
            (start, end, replacement)
            for start, end, replacement in changes(revised)
            if not any(
                (start < manual_end and manual_start < end)
                or (start == manual_start and (start == end or manual_start == manual_end))
                for manual_start, manual_end, _ in manual
            )
        ]
        for start, end, replacement in sorted(manual + accepted, key=lambda change: change[:2], reverse=True):
            base[start:end] = replacement
        return "".join(base)

    def end_dictation(self, *, keep: bool) -> None:
        if not keep and not self._dictation_edited:
            self._replace_dictation("")
        self._dictation_range = None

    def _replace_dictation(self, text: str) -> None:
        if self._dictation_range is None:
            return
        start, end = self._dictation_range
        cursor = QTextCursor(self.document())
        cursor.setPosition(start)
        if text and start:
            cursor.movePosition(QTextCursor.MoveOperation.PreviousCharacter, QTextCursor.MoveMode.KeepAnchor)
            if not cursor.selectedText().isspace():
                text = " " + text
            cursor.setPosition(start)
        cursor.setPosition(end, QTextCursor.MoveMode.KeepAnchor)
        current = cursor.selectedText().replace("\u2029", "\n")
        if current == text:
            return

        # Edit only the changed span. In Qt, cursor offsets count UTF-16 units.
        prefix = 0
        for old_char, new_char in zip(current, text):
            if old_char != new_char:
                break
            prefix += 1
        suffix = 0
        for old_char, new_char in zip(reversed(current[prefix:]), reversed(text[prefix:])):
            if old_char != new_char:
                break
            suffix += 1
        change_start = start + len(current[:prefix].encode("utf-16-le")) // 2
        change_end = end - len(current[len(current) - suffix:].encode("utf-16-le")) // 2
        replacement = text[prefix:len(text) - suffix]

        user_cursor = self.textCursor()
        position, anchor = user_cursor.position(), user_cursor.anchor()
        cursor.setPosition(change_start)
        cursor.setPosition(change_end, QTextCursor.MoveMode.KeepAnchor)
        self._updating_dictation = True
        try:
            if replacement:
                cursor.insertText(replacement)
            else:
                cursor.removeSelectedText()
            new_end = cursor.position()
            delta = new_end - change_end
            self._dictation_range = (start, end + delta)

            def remap(offset: int) -> int:
                if offset < change_start:
                    return offset
                if offset >= change_end:
                    return offset + delta
                return new_end

            # Restore a real caret, not a tracked Qt cursor whose anchor can
            # move independently during insertion.
            selection_overlaps = min(position, anchor) < change_end and max(position, anchor) > change_start
            caret = QTextCursor(self.document())
            caret.setPosition(remap(position) if selection_overlaps else remap(anchor))
            caret.setPosition(remap(position), QTextCursor.MoveMode.KeepAnchor)
            self.setTextCursor(caret)
        finally:
            self._updating_dictation = False
