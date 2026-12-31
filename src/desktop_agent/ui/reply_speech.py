"""Read a reply through the system speech engine."""

from PySide6.QtCore import QObject, Signal
from PySide6.QtTextToSpeech import QTextToSpeech

from desktop_agent.ui.reply_text import markdown_document


class ReplySpeech(QObject):
    speaking_changed = Signal(bool)
    unavailable = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._engine = None
        self._pending_text = ""
        self.speaking = False

    def read(self, markdown: str) -> None:
        self._pending_text = markdown_document(markdown).toPlainText().strip()
        if not self._pending_text:
            return
        if self._engine is None:
            available = [engine for engine in QTextToSpeech.availableEngines() if engine != "mock"]
            if not available:
                self._pending_text = ""
                self.unavailable.emit()
                return
            engine = "winrt" if "winrt" in available else available[0]
            self._engine = QTextToSpeech(engine, self)
            self._engine.stateChanged.connect(self._state_changed)
        state = self._engine.state()
        if state in (QTextToSpeech.State.Ready, QTextToSpeech.State.Speaking, QTextToSpeech.State.Paused):
            self._say_pending()
        elif state == QTextToSpeech.State.Error:
            self._state_changed(state)

    def _say_pending(self) -> None:
        text, self._pending_text = self._pending_text, ""
        if text:
            self._engine.say(text)

    def _state_changed(self, state) -> None:
        if state == QTextToSpeech.State.Error:
            self._pending_text = ""
            self.unavailable.emit()
        elif state == QTextToSpeech.State.Ready and self._pending_text:
            self._say_pending()
            return
        speaking = state == QTextToSpeech.State.Speaking
        if speaking != self.speaking:
            self.speaking = speaking
            self.speaking_changed.emit(speaking)

    def stop(self) -> None:
        self._pending_text = ""
        if self._engine is not None:
            self._engine.stop()
