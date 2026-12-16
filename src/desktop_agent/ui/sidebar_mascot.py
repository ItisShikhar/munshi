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
    _PAINT_OFFSET_X = 0
    _PAINT_OFFSET_Y = 0

    def __init__(self, parent: QWidget) -> None:
        super().__init__()
        self.setParent(parent, Qt.WindowType.Widget)
        self._session_active = True
        self._timer.timeout.disconnect(self._tick)
        self._timer.timeout.connect(self.update)
        self._idle_kind = None
        self._idle_started = 0.0
        self._idle_direction = 1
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
        self._idle_kind = choice(("blink", "blink", "glance", "glance", "tilt"))
        self._idle_direction = choice((-1, 1))
        self._idle_started = monotonic()
        self._idle_finish_timer.start(500 if self._idle_kind == "blink" else 1600)
        self._timer.start()

    def _finish_idle(self) -> None:
        self._idle_kind = None
        self._render_gaze = None
        self._timer.stop()
        self.update()
        self._schedule_idle()

    def _blink(self, elapsed: float) -> float:
        if self._idle_kind == "blink" and not reduce_motion():
            return super()._blink(2.3 + monotonic() - self._idle_started)
        return 0.0

    def _gaze(self, state: str, elapsed: float) -> tuple[float, float]:
        if self._idle_kind not in {"glance", "tilt"} or state != "idle" or reduce_motion():
            return super()._gaze(state, elapsed)
        t = monotonic() - self._idle_started
        amount = min(1.0, max(0.0, t / 0.22), max(0.0, (1.5 - t) / 0.35))
        amount = amount * amount * (3 - 2 * amount)
        x = self._idle_direction * (15.0 if self._idle_kind == "tilt" else 12.0)
        y = -10.0 if self._idle_kind == "tilt" else 0.0
        return x * amount, y * amount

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
        if not self._happy_timer.isActive() and not self._reaction_queue:
            self._timer.stop()
            self.update()
            self._schedule_idle()


class SidebarBrand(QWidget):
    """Trigger a greeting when the pointer approaches the logo."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.mascot = SidebarMascot(self)

    def enterEvent(self, event) -> None:
        self.mascot.greet()
        super().enterEvent(event)
