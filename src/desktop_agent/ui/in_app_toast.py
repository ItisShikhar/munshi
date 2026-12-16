"""Reusable transient feedback displayed inside an application window."""

from PySide6.QtCore import QEasingCurve, QEvent, QObject, QPropertyAnimation, QTimer, Qt
from PySide6.QtWidgets import QGraphicsOpacityEffect, QLabel, QWidget

from desktop_agent.ui.design_tokens import CORNERS, SPACING, TYPE
from desktop_agent.ui.motion import IN_APP_TOAST_FADE_MS, IN_APP_TOAST_HOLD_MS, reduce_motion
from desktop_agent.ui.theme import feature_color


class InAppToast(QObject):
    """Show brief feedback without taking focus or blocking interaction."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self._parent = parent
        self._label = QLabel(parent)
        self._label.setObjectName("inAppToast")
        self._label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._label.hide()
        self._opacity = QGraphicsOpacityEffect(self._label)
        self._label.setGraphicsEffect(self._opacity)
        self._animation = QPropertyAnimation(self._opacity, b"opacity", self)
        self._animation.setDuration(IN_APP_TOAST_FADE_MS)
        self._animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._animation.finished.connect(self._on_animation_finished)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._dismiss)
        parent.installEventFilter(self)

    def show_message(self, message: str, *, dark: bool = True) -> None:
        self._timer.stop()
        self._animation.stop()
        self._label.setText(message)
        self._label.setStyleSheet(
            f"QLabel#inAppToast {{ background: {feature_color('tooltip_background', dark)}; "
            f"color: {feature_color('tooltip_text', dark)}; "
            f"border: 1px solid {feature_color('tooltip_border', dark)}; "
            f"border-radius: {CORNERS.toast}px; padding: {SPACING.compact}px {SPACING.medium}px; "
            f"font-size: {TYPE.body}px; font-weight: {TYPE.medium}; }}"
        )
        self._label.adjustSize()
        self._reposition()
        self._label.show()
        self._label.raise_()
        self._opacity.setOpacity(1.0 if reduce_motion() else 0.0)
        if not reduce_motion():
            self._animate(1.0)
        self._timer.start(IN_APP_TOAST_HOLD_MS)

    def _reposition(self) -> None:
        x = max(0, (self._parent.width() - self._label.width()) // 2)
        y = max(0, self._parent.height() - self._label.height() - SPACING.standard * 2)
        self._label.move(x, y)

    def _animate(self, end: float) -> None:
        self._animation.stop()
        self._animation.setStartValue(self._opacity.opacity())
        self._animation.setEndValue(end)
        self._animation.start()

    def _dismiss(self) -> None:
        if reduce_motion():
            self._label.hide()
        else:
            self._animate(0.0)

    def _on_animation_finished(self) -> None:
        if self._opacity.opacity() <= 0.0:
            self._label.hide()

    def eventFilter(self, watched, event) -> bool:
        if watched is self._parent and event.type() == QEvent.Type.Resize:
            self._reposition()
        return False
