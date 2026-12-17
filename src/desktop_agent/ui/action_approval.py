"""Present desktop action approvals without blocking the Qt event loop."""

import os
from dataclasses import dataclass, field
from threading import Event

from PySide6.QtCore import QObject, QThread, Signal, Slot


@dataclass
class _PendingApproval:
    title: str
    detail: str
    cancel_event: Event
    foreground: object
    done: Event = field(default_factory=Event)
    accepted: bool | str = False


class ActionApprovalPrompt(QObject):
    _requested = Signal(object)
    _dismiss_requested = Signal(object)
    session_changed = Signal(bool)

    def __init__(self, window, foreground_provider, sound_enabled_provider=None) -> None:
        super().__init__(window)
        self._window = window
        self._foreground_provider = foreground_provider
        self._sound_enabled_provider = sound_enabled_provider or (lambda: True)
        self._current = None
        self._previous_window_state = None
        self._requested.connect(self._show_request)
        self._dismiss_requested.connect(self._dismiss)

    def ask(self, title: str, detail: str, cancel_event: Event):
        if QThread.currentThread() == self.thread():
            raise RuntimeError("Desktop approval cannot block the UI thread")
        foreground = self._foreground_provider(title)
        if foreground is not None and foreground["identity"][1] == os.getpid():
            foreground = None
        request = _PendingApproval(title, detail, cancel_event, foreground)
        self._requested.emit(request)
        while not request.done.wait(0.1):
            if cancel_event.is_set():
                request.done.set()
                self._dismiss_requested.emit(request)
                return False, foreground
        return request.accepted, foreground

    @Slot(object)
    def _show_request(self, request) -> None:
        if request.done.is_set() or request.cancel_event.is_set():
            return
        self._current = request
        was_visible = self._window.isVisible()
        was_minimized = self._window.isMinimized()
        was_active = self._window.isActiveWindow()
        self._previous_window_state = (was_visible, was_minimized, was_active)
        try:
            self._window.show_workspace()
            self._window.show_approval_card(request.title, request.detail, self._decide)
            from desktop_agent.platform.windows.sounds import play_feedback_sound

            if self._sound_enabled_provider():
                play_feedback_sound("permission")
            if not was_visible or was_minimized:
                self._window.showNormal()
            self._window.raise_()
            self._window.activateWindow()
        except Exception:
            self._finish(request, False)

    def _decide(self, accepted: bool | str) -> None:
        if self._current is not None:
            self._finish(self._current, accepted)

    def _finish(self, request, accepted: bool | str) -> None:
        if self._current is not request:
            return
        self._current = None
        previous, self._previous_window_state = self._previous_window_state, None
        self._window.clear_approval_card()
        if previous is not None:
            was_visible, was_minimized, was_active = previous
            if not was_visible:
                self._window.hide()
            elif was_minimized:
                self._window.showMinimized()
            elif not was_active:
                self._window.lower()
        if not request.done.is_set():
            request.accepted = accepted if not request.cancel_event.is_set() else False
            request.done.set()

    @Slot(object)
    def _dismiss(self, request) -> None:
        self._finish(request, False)
