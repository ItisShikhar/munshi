"""Animated white-and-blue companion that follows the desktop pointer."""

from collections import deque
from math import asin, atan2, cos, degrees, exp, hypot, pi, sin, sqrt
from pathlib import Path
from time import monotonic

from PySide6.QtCore import QRectF, Qt, QTimer, Slot
from PySide6.QtGui import (
    QBrush,
    QColor,
    QCursor,
    QGuiApplication,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QTransform,
)
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QWidget

from desktop_agent.ui.display_timing import interval_for_refresh
from desktop_agent.ui.motion import reduce_motion
from desktop_agent.ui.theme import BRAND_BLUE, WHITE, feature_color


_LISTENING_DETAIL = Path(__file__).resolve().parent.parent / "assets/branding/munshi-listening-detail.svg"
# Map the 512px Figma frame to the animated face diameter.
_LISTENING_ART_SIZE = 512 * 182 / (2 * 242.6624)


def _shaded_accent(color: QColor, top: float, bottom: float, strength: float) -> QBrush:
    """Blend toward black at the bottom while retaining the accent's opacity."""
    gradient = QLinearGradient(0, top, 0, bottom)
    gradient.setColorAt(0, color)
    gradient.setColorAt(0.35, color)
    shade = 1 - strength
    gradient.setColorAt(1, QColor.fromRgbF(
        color.redF() * shade, color.greenF() * shade, color.blueF() * shade, color.alphaF(),
    ))
    return QBrush(gradient)


class CursorMascot(QWidget):
    """Draw the approved mascot without taking focus or intercepting clicks."""

    _WINDOW_SIZE = 192
    _FACE_SIZE = 24.0
    _PAINT_OFFSET_X = 30
    _PAINT_OFFSET_Y = 28
    _OUTLINE_WIDTH = 1.0
    _HAPPY_DURATION_MS = 500
    _SAD_DURATION_MS = 1250
    _SEARCH_DURATION_MS = 350
    _ENTRANCE_DURATION_MS = 1000
    _EXIT_DURATION_MS = 1000
    _RADIUS = 91.0
    _BLUE = QColor(BRAND_BLUE)
    _BODY_COLOR = QColor(WHITE)

    def __init__(self, style: str = "mascot", visibility: str = "active") -> None:
        super().__init__()
        self._style = style
        self._visibility = visibility
        self._running = False
        self._session_active = False
        self._message_visible = False
        self._work_state = "idle"
        self._resume_state = "idle"
        self._reaction_queue = deque()
        self._render_gaze = None
        self._render_eye_factor = 1.0
        self._render_eye_y = -9.1
        self._last_paint_at = None
        self._listening_mix = 0.0
        self._listening_detail = QSvgRenderer(str(_LISTENING_DETAIL), self)
        self._started_at = self._state_started_at = monotonic()
        self._last_motion_at = None
        self._last_cursor = None
        self._motion_x = self._motion_y = 0.0
        self._click_at = -100.0
        self._transition_started_at = 0.0
        self._entrance_from_scale = 0.0
        self._exit_from_scale = 1.0
        self.setWindowFlags(
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowDoesNotAcceptFocus
            | Qt.WindowType.WindowTransparentForInput
        )
        self.setAttribute(Qt.WidgetAttribute.WA_QuitOnClose, False)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setFixedSize(self._WINDOW_SIZE, self._WINDOW_SIZE)
        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.setInterval(16)
        self._timer.timeout.connect(self._tick)
        self._preview_timer = QTimer(self)
        self._preview_timer.setSingleShot(True)
        self._preview_timer.timeout.connect(self._sync_visibility)
        self._sending_timer = QTimer(self)
        self._sending_timer.setSingleShot(True)
        self._sending_timer.timeout.connect(self._finish_sending)
        self._happy_timer = QTimer(self)
        self._happy_timer.setSingleShot(True)
        self._happy_timer.timeout.connect(self._finish_happy)
        self._sad_timer = QTimer(self)
        self._sad_timer.setSingleShot(True)
        self._sad_timer.timeout.connect(self._finish_sad)
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.timeout.connect(self._finish_search)
        self._entrance_timer = QTimer(self)
        self._entrance_timer.setSingleShot(True)
        self._entrance_timer.timeout.connect(self._finish_entrance)
        self._exit_timer = QTimer(self)
        self._exit_timer.setSingleShot(True)
        self._exit_timer.timeout.connect(self._finish_exit)

    @Slot(str)
    def set_style(self, style: str) -> None:
        changed = style != self._style
        self._style = style
        if style == "off":
            self._preview_timer.stop()
            self._happy_timer.stop()
            self._sad_timer.stop()
            self._search_timer.stop()
            self._entrance_timer.stop()
            self._exit_timer.stop()
            self._reaction_queue.clear()
            if self._work_state in {"happy", "sad", "searching"}:
                self._work_state = self._resume_state if self._session_active else "idle"
        elif (
            changed and self._running and not self._session_active and self._visibility != "always"
        ):
            self._started_at = monotonic()
            self._preview_timer.start(1700)
        self._sync_visibility()

    @Slot(str)
    def set_visibility(self, visibility: str) -> None:
        self._visibility = visibility
        self._preview_timer.stop()
        if visibility == "always":
            self._exit_timer.stop()
            if not self._session_active:
                self._work_state = "idle"
        self._sync_visibility()

    @Slot(bool)
    def set_session_active(self, active: bool) -> None:
        if active == self._session_active:
            return
        was_visible = self.isVisible()
        previous_scale = self._transition_scale(monotonic()) if self._exit_timer.isActive() else 0.0
        self._session_active = active
        self._preview_timer.stop()
        if active:
            self._exit_timer.stop()
            self._started_at = monotonic()
            self._last_motion_at = None
            self._last_cursor = None
            self._motion_x = self._motion_y = 0.0
            if (
                not reduce_motion()
                and self._running
                and self._style == "mascot"
                and (not was_visible or previous_scale > 0)
            ):
                self._entrance_from_scale = previous_scale
                self._transition_started_at = monotonic()
                self._entrance_timer.start(self._ENTRANCE_DURATION_MS)
        else:
            self._sending_timer.stop()
            if not (
                self._happy_timer.isActive()
                or self._sad_timer.isActive()
                or self._search_timer.isActive()
            ):
                self._begin_exit()
        self._sync_visibility()

    def _begin_exit(self) -> None:
        if self._session_active or self._message_visible:
            return
        if reduce_motion():
            for timer in (
                self._entrance_timer,
                self._exit_timer,
                self._happy_timer,
                self._sad_timer,
                self._search_timer,
            ):
                timer.stop()
            self._reaction_queue.clear()
            self._work_state = "idle"
            self._sync_visibility()
            return
        if self._entrance_timer.isActive() or self._reaction_queue:
            self._start_next_reaction()
            self._sync_visibility()
            return
        self._exit_from_scale = self._transition_scale(monotonic())
        self._entrance_timer.stop()
        self._work_state = "idle"
        if self._running and self._style == "mascot" and self._visibility != "always":
            self._transition_started_at = monotonic()
            self._exit_timer.start(self._EXIT_DURATION_MS)
        self._sync_visibility()

    def _finish_entrance(self) -> None:
        if self._reaction_queue:
            self._start_next_reaction()
        elif not self._session_active and not self._reaction_active():
            self._begin_exit()
        else:
            self.update()

    def _finish_exit(self) -> None:
        self._work_state = "idle"
        self._sync_visibility()

    def _transition_scale(self, now: float) -> float:
        if reduce_motion():
            return 1.0
        if self._exit_timer.isActive():
            p = min(
                1.0, max(0.0, (now - self._transition_started_at) / (self._EXIT_DURATION_MS / 1000))
            )
            return self._exit_from_scale * (1 - p) ** 3
        if self._entrance_timer.isActive():
            p = min(1.0, max(0.0, (now - self._transition_started_at) / 0.35))
            return self._entrance_from_scale + (1 - self._entrance_from_scale) * (1 - (1 - p) ** 3)
        return 1.0

    @Slot(str)
    def set_work_state(self, state: str) -> None:
        if (
            self._happy_timer.isActive()
            or self._sad_timer.isActive()
            or self._search_timer.isActive()
            or self._reaction_queue
        ):
            if state == "cancelling":
                self._happy_timer.stop()
                self._sad_timer.stop()
                self._search_timer.stop()
                self._reaction_queue.clear()
            else:
                self._resume_state = state
                return
        if state != self._work_state:
            self._work_state = state
            self._state_started_at = monotonic()
            self.update()
        if state == "sending":
            self._sending_timer.start(450)
        else:
            self._sending_timer.stop()

    def _finish_sending(self) -> None:
        if self._work_state == "sending":
            self.set_work_state("thinking")

    def _reaction_active(self) -> bool:
        return (
            self._happy_timer.isActive()
            or self._sad_timer.isActive()
            or self._search_timer.isActive()
        )

    def _queue_reaction(self, reaction: str) -> None:
        if reduce_motion():
            return
        if not self._session_active or self._style != "mascot":
            return
        # Repeated observations of the same ongoing search or error are one reaction.
        if reaction in {"searching", "sad"} and (
            (self._reaction_queue and self._reaction_queue[-1] == reaction)
            or (
                not self._reaction_queue
                and self._work_state == reaction
                and self._reaction_active()
            )
        ):
            return
        if not self._reaction_active() and not self._reaction_queue:
            self._resume_state = self._work_state if self._work_state != "sending" else "thinking"
        self._reaction_queue.append(reaction)
        self._start_next_reaction()

    def _start_next_reaction(self) -> None:
        if self._entrance_timer.isActive() or self._reaction_active() or not self._reaction_queue:
            return
        reaction = self._reaction_queue.popleft()
        self._sending_timer.stop()
        self._work_state = reaction
        self._state_started_at = monotonic()
        timer, duration = {
            "happy": (self._happy_timer, self._HAPPY_DURATION_MS),
            "sad": (self._sad_timer, self._SAD_DURATION_MS),
            "searching": (self._search_timer, self._SEARCH_DURATION_MS),
        }[reaction]
        timer.start(duration)
        self._sync_visibility()
        self.update()

    def _reaction_finished(self) -> None:
        if self._reaction_active():
            return
        if self._reaction_queue:
            self._start_next_reaction()
        elif self._session_active:
            self.set_work_state(self._resume_state)
        else:
            self._begin_exit()

    def play_happy(self) -> None:
        self._queue_reaction("happy")

    def _finish_happy(self) -> None:
        self._reaction_finished()

    def play_sad(self) -> None:
        self._queue_reaction("sad")

    def _finish_sad(self) -> None:
        self._reaction_finished()

    def start_searching(self) -> None:
        self._queue_reaction("searching")

    def _finish_search(self) -> None:
        self._reaction_finished()

    def handle_activity(self, request_id, active_request_id, payload) -> None:
        """React only to events from the active request."""
        if (
            not self._session_active
            or not active_request_id
            or request_id != active_request_id
            or not isinstance(payload, dict)
        ):
            return
        event = payload.get("event")
        if event in {
            "task_failed",
            "llm_call_failed",
            "llm_retry_scheduled",
            "request_planning_failed",
            "request_plan_unavailable",
            "conditional_plan_repair_requested",
            "screenshot_target_planning_failed",
        }:
            self.play_sad()
        elif event == "task_completed":
            self.play_happy()
        elif event == "search_started":
            self.start_searching()
        elif event == "llm_call_started":
            self.set_work_state("sending")
        elif payload.get("type") in {"model_response", "decision_response"}:
            if payload.get("success") is True:
                self.play_happy()
            else:
                self.play_sad()

    def start(self) -> None:
        self._running = True
        self._started_at = monotonic()
        self._sync_visibility()

    def _sync_visibility(self) -> None:
        visible = (
            self._session_active
            or self._message_visible
            or self._visibility == "always"
            or self._preview_timer.isActive()
            or self._happy_timer.isActive()
            or self._sad_timer.isActive()
            or self._search_timer.isActive()
            or self._exit_timer.isActive()
            or self._entrance_timer.isActive()
        )
        if self._running and visible and self._style == "mascot":
            self._tick()
            self.show()
            self._timer.start()
        else:
            self._timer.stop()
            self.hide()

    @Slot(bool)
    def set_message_visible(self, visible: bool) -> None:
        if visible == self._message_visible:
            return
        self._message_visible = visible
        if visible:
            self._exit_timer.stop()
            self._sync_visibility()
        elif not self._session_active:
            self._begin_exit()
        else:
            self._sync_visibility()

    def _tick(self) -> None:
        cursor = QCursor.pos()
        now = monotonic()
        if self._last_motion_at is not None and self._last_cursor is not None:
            dt = now - self._last_motion_at
            if dt > 0.1:
                # A resumed timer must not interpret a stale cursor delta as a fast drag.
                self._motion_x = self._motion_y = 0.0
            self._motion_x, self._motion_y = self._filtered_motion(
                self._motion_x,
                self._motion_y,
                cursor.x() - self._last_cursor.x() if dt <= 0.1 else 0,
                cursor.y() - self._last_cursor.y() if dt <= 0.1 else 0,
                dt,
            )
        self._last_cursor = cursor
        self._last_motion_at = now
        screen = QGuiApplication.screenAt(cursor)
        refresh = screen.refreshRate() if screen else 60.0
        interval = self._interval_for_refresh(refresh)
        if self._timer.interval() != interval:
            self._timer.setInterval(interval)
        half = self._WINDOW_SIZE // 2
        self.move(cursor.x() - half, cursor.y() - half)
        self.update()

    @staticmethod
    def _interval_for_refresh(refresh: float) -> int:
        """Approximate monitor refresh with a precise Qt timer, capped at 240 Hz."""
        return interval_for_refresh(refresh)

    @staticmethod
    def _filtered_motion(
        vx: float, vy: float, dx: float, dy: float, dt: float
    ) -> tuple[float, float]:
        """Smooth measured cursor speed in pixels per second, independent of frame rate."""
        dt = max(0.001, min(0.1, dt))
        blend = 1 - exp(-dt / 0.075)
        return vx + (dx / dt - vx) * blend, vy + (dy / dt - vy) * blend

    @Slot(object)
    def handle_input_action(self, event) -> None:
        if self._session_active and isinstance(event, dict) and event.get("action_type") == "mouse":
            self._click_at = monotonic()
            self.update()

    def closeEvent(self, event) -> None:
        self._running = False
        self._timer.stop()
        self._preview_timer.stop()
        self._sending_timer.stop()
        self._happy_timer.stop()
        self._sad_timer.stop()
        self._search_timer.stop()
        self._entrance_timer.stop()
        self._exit_timer.stop()
        super().closeEvent(event)

    @staticmethod
    def _blink(elapsed: float) -> float:
        if elapsed < 2.3:
            return 0.0
        phase = (elapsed - 2.3) % 3.8
        if phase < 0.075:
            p = phase / 0.075
            return p * p * (3 - 2 * p)
        if phase < 0.23:
            return (1 - (phase - 0.075) / 0.155) ** 3
        return 0.0

    @staticmethod
    def _gaze(state: str, elapsed: float) -> tuple[float, float]:
        if state in {"thinking", "processing"}:
            step = int(elapsed / 1.55)
            target = 10.0 if step % 2 else -10.0
            previous = -target if step else 0.0
            p = min(1.0, (elapsed % 1.55) / 0.14)
            ease = 1 - (1 - p) ** 3
            return previous + (target - previous) * ease, -6.0 * ease if step == 0 else -6.0
        if state in {"scanning", "searching", "acting"}:
            points = ((-11.0, -9.0), (11.0, -9.0), (11.0, 16.0), (-11.0, 16.0))
            step = int(elapsed / 0.78)
            previous = points[(step - 1) % 4] if step else (0.0, 0.0)
            target = points[step % 4]
            p = min(1.0, (elapsed % 0.78) / 0.13)
            ease = 1 - (1 - p) ** 3
            return (
                previous[0] + (target[0] - previous[0]) * ease,
                previous[1] + (target[1] - previous[1]) * ease,
            )
        if state in {"cancelling", "sad"}:
            return 0.0, 9.0
        return 0.0, 0.0

    @staticmethod
    def _listening_eye(side: int, amount: float) -> tuple[float, float, float]:
        """Return the approved Listening eye position and width/height scales."""
        x = side * 32.0 * (1 - 0.33 * amount) - 64.0 * 0.48 * amount
        width = 1 - 0.10 * amount
        height = 1.0
        if side < 0:
            width *= (1 - 0.15 * amount) * (1 - 0.05 * amount)
            height *= (1 - 0.10 * amount) * (1 - 0.05 * amount)
        return x, width, height

    def paintEvent(self, event) -> None:
        del event
        now = monotonic()
        elapsed = max(0.0, now - self._started_at)
        state_elapsed = max(0.0, now - self._state_started_at)
        reduced = reduce_motion()
        if reduced:
            elapsed = state_elapsed = 0.0
        state = self._work_state
        transition_running = not reduced and (
            self._entrance_timer.isActive() or self._exit_timer.isActive()
        )
        if transition_running and state != "sad":
            state = "happy"
            state_elapsed = (now - self._transition_started_at) % (self._HAPPY_DURATION_MS / 1000)
        if self._preview_timer.isActive() and not self._session_active:
            state = "happy"
            state_elapsed = elapsed
        dt = max(
            0.0, min(0.1, now - (self._last_paint_at if self._last_paint_at is not None else now))
        )
        target_listening = 1.0 if state == "listening" else 0.0
        if reduced:
            self._listening_mix = target_listening
        else:
            self._listening_mix += (target_listening - self._listening_mix) * (1 - exp(-dt / 0.065))
        listening_mix = self._listening_mix
        gaze_x, gaze_y = self._gaze(state, state_elapsed)
        speed = (
            hypot(self._motion_x, self._motion_y) if self._session_active and not reduced and state != "acting" else 0.0
        )
        motion_strength = min(1.0, speed / 650.0)
        moving = speed > 20 and state not in {"happy", "sad"}
        if moving:
            gaze_x = 17.0 * self._motion_x / speed * motion_strength * (1 - listening_mix)
            gaze_y = 17.0 * self._motion_y / speed * motion_strength * (1 - listening_mix)
        if self._render_gaze is None:
            self._render_gaze = (gaze_x, gaze_y)
        else:
            blend = 1.0 if reduced else 1 - exp(-dt / 0.07)
            self._render_gaze = (
                self._render_gaze[0] + (gaze_x - self._render_gaze[0]) * blend,
                self._render_gaze[1] + (gaze_y - self._render_gaze[1]) * blend,
            )
        self._last_paint_at = now
        gaze_x, gaze_y = self._render_gaze
        blink = self._blink(elapsed)
        progress = (
            min(1.0, max(0.0, (state_elapsed - 0.08) / ((1.3 / 3) - 0.08)))
            if state == "happy"
            else 0.0
        )
        turn = (4 * progress**3 if progress < 0.5 else 1 - (-2 * progress + 2) ** 3 / 2) * 2 * pi
        energy = (1 - progress) ** 2 if state == "happy" else 0.0
        shake_phase = state_elapsed % 1.8
        shake_envelope = (
            1 - 0.65 * (shake_phase / 1.05) ** 2 if state == "sad" and shake_phase < 1.05 else 0.0
        )
        shake_envelope *= min(1.0, shake_phase / 0.12)
        shake = sin(shake_phase * 32) * shake_envelope
        eye_shake = sin(shake_phase * 39 + 0.6) * shake_envelope
        head_x = gaze_x + shake * 22
        happy_blend = min(1.0, state_elapsed / 0.08) if state == "happy" else 0.0
        head_angle = turn + min(0.65, hypot(head_x, gaze_y) * 0.036) * (1 - happy_blend)
        head_axis = atan2(gaze_y, head_x) * (1 - happy_blend)
        head_angle = head_angle * (1 - listening_mix) + (pi / 4 * 1.3 * 1.25) * listening_mix
        head_axis = (
            pi if state == "listening" else head_axis * (1 - listening_mix) + pi * listening_mix
        )
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        center = self._WINDOW_SIZE / 2
        painter.translate(
            center + self._PAINT_OFFSET_X + shake * 9,
            center + self._PAINT_OFFSET_Y + sin(elapsed * 2.3) * 4 * self._FACE_SIZE / 182
        )
        scale = self._FACE_SIZE / 182 * self._transition_scale(now)
        breath = sin(elapsed * 2.8) * 0.018
        if moving:
            # Stretch along travel while the body lags slightly behind the cursor.
            angle = degrees(atan2(self._motion_y, self._motion_x))
            painter.translate(
                -self._motion_x / speed * motion_strength * 1.2,
                -self._motion_y / speed * motion_strength * 1.2,
            )
            painter.rotate(angle)
            painter.scale(1 + 0.11 * motion_strength, 1 - 0.08 * motion_strength)
            painter.rotate(-angle)
        click_age = now - self._click_at
        if 0 <= click_age < 0.24:
            squish = sin(pi * click_age / 0.24) * 0.16
            painter.scale(1 + squish, 1 - squish)
        painter.scale(scale * (1 + breath), scale * (1 - breath))
        circle = QPainterPath()
        circle.addEllipse(QRectF(-91, -91, 182, 182))
        painter.fillPath(circle, self._BODY_COLOR)
        if cos(head_angle) < 0.9999:
            painter.save()
            painter.setClipPath(circle)
            direction = -1 if state == "happy" and sin(head_angle) < 0 else 1
            back = QPainterPath()
            back.moveTo(-direction * 91, -91)
            for y in range(-91, 92, 2):
                edge = sqrt(max(0, 91 * 91 - y * y))
                back.lineTo(-cos(head_angle) * direction * edge, y)
            back.lineTo(0, 91)
            back.lineTo(-direction * 91, 91)
            back.closeSubpath()
            turned_back = QTransform().rotate(degrees(head_axis)).map(back)
            painter.fillPath(turned_back, _shaded_accent(self._BLUE, -91, 91, 0.32))
            painter.restore()
        outline = QPen(_shaded_accent(self._BLUE, -91, 91, 0.28), self._OUTLINE_WIDTH * 182 / self._FACE_SIZE)
        painter.strokePath(circle, outline)
        if listening_mix > 0.65:
            painter.save()
            painter.setClipPath(circle)
            painter.setOpacity(min(1.0, (listening_mix - 0.65) / 0.35))
            half = _LISTENING_ART_SIZE / 2
            self._listening_detail.render(painter, QRectF(-half, -half, half * 2, half * 2))
            painter.restore()
        if state == "sad":
            painter.save()
            painter.setClipPath(circle)
            shade = QLinearGradient(0, -91, 0, 91)
            shade_top = QColor(feature_color("mascot_sad_shade", True))
            shade_top.setAlpha(26)
            shade_bottom = QColor(shade_top)
            shade_bottom.setAlpha(5)
            shade.setColorAt(0, shade_top)
            shade.setColorAt(1, shade_bottom)
            painter.fillPath(circle, shade)
            painter.restore()
        painter.save()
        painter.setClipPath(circle)
        painter.translate(gaze_x + eye_shake * 19, gaze_y + eye_shake * 3.8)
        blue = QColor(self._BLUE)
        if state == "sleepy":
            blue.setAlphaF(0.35)
        target_factor = (
            1.18
            if state in {"listening", "sending"}
            else 0.62
            if state == "reading"
            else 0.78
            if state == "sad"
            else 1.0
        )
        self._render_eye_factor += (target_factor - self._render_eye_factor) * (1 - exp(-dt / 0.07))
        target_eye_y = -14.1 if state in {"thinking", "processing"} else -9.1
        self._render_eye_y += (target_eye_y - self._render_eye_y) * (1 - exp(-dt / 0.07))
        for side in (-1, 1):
            x, width_factor, height_factor = self._listening_eye(side, listening_mix)
            eye_scale = 1 + 0.2 * energy
            if state == "happy":
                angle = asin(x / 88) + turn
                if cos(angle) <= 0:
                    continue
                x = 88 * sin(angle)
                foreshorten = cos(angle)
            else:
                foreshorten = 1.0
            painter.save()
            painter.translate(
                x + 1.2 * sin(state_elapsed * 85) * energy, 0.8 * cos(state_elapsed * 73) * energy
            )
            painter.scale(foreshorten, 1.0)
            width = 24 * eye_scale * width_factor
            height = max(
                2.0, 40 * self._render_eye_factor * eye_scale * height_factor * (1 - blink)
            )
            eye_top = self._render_eye_y - height / 2
            painter.setBrush(_shaded_accent(blue, eye_top, eye_top + height, 0.22))
            painter.drawRoundedRect(
                QRectF(-width / 2, eye_top, width, height),
                width / 2,
                width / 2,
            )
            painter.restore()
        painter.restore()
        painter.end()
