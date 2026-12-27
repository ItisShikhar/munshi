"""Mascot for the sidebar, using the companion's artwork and happy reaction."""

from random import choice, randint
from time import monotonic

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QWidget

from desktop_agent.ui.active_cursor_mascot import CursorMascot
from desktop_agent.ui.motion import reduce_motion


class SidebarMascot(CursorMascot):
    _WINDOW_SIZE = 32
    _BLINK_SPACING_MS = 250
    _PAINT_OFFSET_X = 0
    _PAINT_OFFSET_Y = 0

    def __init__(self, parent: QWidget) -> None:
        super().__init__()
        self.setParent(parent, Qt.WindowType.Widget)
        self._session_active = True
        self._work_state = self._resume_state = "listening"
        self._listening_mix = 1.0
        self._render_eye_factor = 1.18
        self._timer.timeout.disconnect(self._tick)
        self._timer.timeout.connect(self.update)
        self._idle_kind = None
        self._idle_started = 0.0
        self._idle_timer = QTimer(self)
        self._idle_timer.setSingleShot(True)
        self._idle_timer.timeout.connect(self._start_idle)
        self._idle_finish_timer = QTimer(self)
        self._idle_finish_timer.setSingleShot(True)
        self._idle_finish_timer.timeout.connect(self._finish_idle)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._schedule_idle()

    def hideEvent(self, event) -> None:
        self._idle_timer.stop()
        self._idle_finish_timer.stop()
        self._timer.stop()
        self._idle_kind = None
        super().hideEvent(event)

    def _schedule_idle(self) -> None:
        if self.isVisible():
            self._idle_timer.start(randint(6000, 12000))

    def _start_idle(self) -> None:
        if not self.isVisible():
            return
        if reduce_motion() or self._happy_timer.isActive() or self._reaction_queue:
            self._schedule_idle()
            return
        if choice(("blink", "blink", "happy")) == "happy":
            self.greet()
            return
        self._idle_kind = "blink"
        self._idle_started = monotonic()
        self._idle_finish_timer.start(self._BLINK_SPACING_MS + 250)
        self._timer.start()

    def _finish_idle(self) -> None:
        self._idle_kind = None
        self._render_gaze = None
        self._timer.stop()
        self.update()
        self._schedule_idle()

    def _blink(self, elapsed: float) -> float:
        if self._idle_kind == "blink" and not reduce_motion():
            phase = 2.3 + monotonic() - self._idle_started
            return max(super()._blink(phase), super()._blink(phase - self._BLINK_SPACING_MS / 1000))
        return 0.0

    def set_body_color(self, color: QColor) -> None:
        self._BODY_COLOR = QColor(color)
        self.update()

    def _sync_visibility(self) -> None:
        # The sidebar owns visibility and position, not the pointer overlay.
        pass

    def greet(self) -> None:
        if reduce_motion() or self._happy_timer.isActive() or self._reaction_queue:
            return
        self._idle_timer.stop()
        self._idle_finish_timer.stop()
        self._idle_kind = None
        self.play_happy()
        self._timer.start()

    def _finish_happy(self) -> None:
        super()._finish_happy()
        if self.isVisible() and not self._happy_timer.isActive() and not self._reaction_queue:
            # Give the shared renderer time to ease back into listening.
            self._idle_finish_timer.start(350)


class SidebarBrand(QWidget):
    """Trigger a greeting when the pointer approaches the logo."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.mascot = SidebarMascot(self)

    def enterEvent(self, event) -> None:
        self.mascot.greet()
        super().enterEvent(event)
