"""Coordinate local Windows voice shortcuts with the active microphone session."""

import sys

from PySide6.QtCore import QObject, Signal


class VoiceShortcuts(QObject):
    wake_requested = Signal(bytes)
    reply_control_requested = Signal(str)
    status_changed = Signal(bool, bool)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._enabled = False
        self._idle = True
        self._reading = False
        self._worker = None
        self._mode = None
        self._unavailable_mode = None
        self._pending_wake = None
        self._closing = False

    def set_enabled(self, enabled: bool) -> None:
        if enabled != self._enabled:
            self._enabled = enabled
            self._unavailable_mode = None
        self._update()

    def set_idle(self, idle: bool) -> None:
        self._idle = idle
        self._update()

    def set_reading(self, reading: bool) -> None:
        self._reading = reading
        self._update()

    def _update(self) -> None:
        if sys.platform != "win32" or self._closing:
            return
        mode = ("controls" if self._reading else "wake" if self._enabled else None) if self._idle else None
        if self._worker is not None:
            if mode != self._mode:
                self._worker.stop()
            return
        if mode is None or mode == self._unavailable_mode:
            return

        from desktop_agent.platform.windows.wake_listener import WakeListener

        self._mode = mode
        self._worker = worker = WakeListener(controls_only=mode == "controls")
        worker.recognized.connect(self._recognized)
        worker.wake_detected.connect(self._wake_detected)
        worker.ready.connect(self._ready)
        worker.unavailable.connect(self._unavailable)
        worker.finished.connect(self._finished)
        worker.finished.connect(worker.deleteLater)
        worker.start()

    def _ready(self) -> None:
        self.status_changed.emit(self._mode == "wake", False)

    def _unavailable(self) -> None:
        self._unavailable_mode = self._mode
        self.status_changed.emit(False, self._mode == "wake")

    def _finished(self) -> None:
        self._worker = None
        self._mode = None
        self.status_changed.emit(False, self._unavailable_mode == "wake" and self._enabled)
        pending, self._pending_wake = self._pending_wake, None
        if pending is not None and self._idle and self._enabled and not self._closing:
            self.wake_requested.emit(pending)
        self._update()

    def _recognized(self, text: str) -> None:
        self.reply_control_requested.emit(text.strip().rstrip(".!?").casefold())

    def _wake_detected(self, audio: bytes) -> None:
        if self._enabled and self._idle and not self._reading and self._worker is not None:
            self._pending_wake = audio
            self._worker.stop()

    def close(self) -> None:
        self._closing = True
        if self._worker is not None:
            self._worker.stop()
            self._worker.wait(1500)
