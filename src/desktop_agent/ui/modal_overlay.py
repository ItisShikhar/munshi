"""Reusable in-window animated modal overlay."""

from PySide6.QtCore import QEvent, QEventLoop, Signal, QEasingCurve, QPoint, QRect, QRectF, Qt, QVariantAnimation
from PySide6.QtGui import QColor, QPainter, QPixmap, QRegion
from PySide6.QtWidgets import QApplication, QGraphicsBlurEffect, QLabel, QPushButton, QWidget

from desktop_agent.ui.motion import MODAL_DURATION_MS, reduce_motion
from desktop_agent.ui.theme import BLACK
from desktop_agent.ui.settings_controls import _continuous_rect


class ModalSurface(QWidget):
    """Paint a continuous-corner card over the modal backdrop."""

    finished = Signal(bool)

    def __init__(self, background: str, radius: float = 18.0) -> None:
        super().__init__()
        self._background = QColor(background)
        self._radius = radius

    def paintEvent(self, event) -> None:
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.fillPath(_continuous_rect(QRectF(self.rect()), self._radius), self._background)


class _RoundedBackdropBlur(QGraphicsBlurEffect):
    def __init__(self, parent, corner_radius):
        super().__init__(parent)
        self._corner_radius = corner_radius

    def draw(self, painter):
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        bounds = self.sourceBoundingRect().adjusted(.5, .5, -.5, -.5)
        painter.setClipPath(_continuous_rect(bounds, self._corner_radius), Qt.ClipOperation.IntersectClip)
        super().draw(painter)
        painter.restore()


class _Shade(QWidget):
    def __init__(self, parent, corner_radius):
        super().__init__(parent)
        self._corner_radius = corner_radius
        self.progress = 0.0
        self.card_pixmap = None
        self.card_rect = QRect()
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        shade = QColor(BLACK)
        shade.setAlpha(round(110 * self.progress))
        if self._corner_radius:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            bounds = QRectF(self.rect()).adjusted(.5, .5, -.5, -.5)
            painter.fillPath(_continuous_rect(bounds, self._corner_radius), shade)
        else:
            painter.fillRect(self.rect(), shade)
        if self.card_pixmap is not None:
            painter.setOpacity(self.progress)
            scale = 1.0 + (1.0 - self.progress) * 0.1
            width = round(self.card_rect.width() * scale)
            height = round(self.card_rect.height() * scale)
            target = QRect(0, 0, width, height)
            target.moveCenter(self.card_rect.center())
            painter.drawPixmap(target, self.card_pixmap)


class ModalOverlay(QWidget):
    """Present reusable content over a blurred snapshot and block the host."""

    def __init__(self, host, content, *, initial_focus=None, corner_radius=0):
        super().__init__(host)
        self._host = host
        self._content = content
        self._content.setParent(self)
        self._previous_focus = QApplication.focusWidget()
        self._initial_focus = initial_focus
        self._result = False
        self._closing = False
        self._loop = QEventLoop(self)
        self._backdrop = QLabel(self)
        self._backdrop.setScaledContents(True)
        self._backdrop.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._blur = (
            _RoundedBackdropBlur(self._backdrop, corner_radius)
            if corner_radius else QGraphicsBlurEffect(self._backdrop)
        )
        self._blur.setBlurHints(QGraphicsBlurEffect.BlurHint.AnimationHint)
        self._blur.setBlurRadius(0)
        self._backdrop.setGraphicsEffect(self._blur)
        self._shade = _Shade(self, corner_radius)
        self._animation = QVariantAnimation(self)
        self._animation.setDuration(MODAL_DURATION_MS)
        self._animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._animation.valueChanged.connect(self._set_progress)
        self._animation.finished.connect(self._animation_finished)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setGeometry(host.rect())
        self._backdrop.setPixmap(host.grab())
        self._host.installEventFilter(self)
        QApplication.instance().installEventFilter(self)
        self._layout_children()

    def _layout_children(self):
        self._backdrop.setGeometry(self.rect())
        self._shade.setGeometry(self.rect())
        self._content.adjustSize()
        hint = self._content.sizeHint().expandedTo(self._content.minimumSizeHint())
        width = min(max(hint.width(), self._content.minimumWidth()), max(1, self.width() - 32))
        height = min(max(hint.height(), self._content.minimumHeight()), max(1, self.height() - 32))
        self._content.setGeometry((self.width() - width) // 2, (self.height() - height) // 2, width, height)
        self._shade.card_rect = self._content.geometry()

    def _set_progress(self, value):
        progress = float(value)
        self._shade.progress = progress
        self._blur.setBlurRadius(12.0 * progress)
        self._shade.update()

    def _animation_finished(self):
        if self._closing:
            self._finish()
        else:
            self._shade.card_pixmap = None
            self._content.show()
            self._content.raise_()
            buttons = self._content.findChildren(QPushButton)
            (self._initial_focus or (buttons[0] if buttons else self._content)).setFocus(Qt.FocusReason.OtherFocusReason)
            self._shade.update()

    def _capture_card(self) -> QPixmap:
        ratio = self._content.devicePixelRatioF()
        snapshot = QPixmap(self._content.size() * ratio)
        snapshot.setDevicePixelRatio(ratio)
        snapshot.fill(Qt.GlobalColor.transparent)
        # Render child controls and the painted surface without the window background.
        self._content.render(snapshot, QPoint(), QRegion(), QWidget.RenderFlag.DrawChildren)
        return snapshot

    def exec(self):
        self._content.ensurePolished()
        self._layout_children()
        self._content.show()
        self._shade.card_pixmap = self._capture_card()
        self._content.hide()
        self.show()
        self.raise_()
        self.setFocus(Qt.FocusReason.OtherFocusReason)
        if reduce_motion():
            self._set_progress(1)
            self._animation_finished()
        else:
            self._animation.setStartValue(0.0)
            self._animation.setEndValue(1.0)
            self._animation.start()
        self._loop.exec()
        return self._result

    def done(self, accepted=False):
        if self._closing:
            return
        self._closing = True
        self._result = bool(accepted)
        self._animation.stop()
        if reduce_motion():
            self._finish()
            return
        if self._content.isVisible():
            self._shade.card_pixmap = self._capture_card()
        self._content.hide()
        self._animation.setStartValue(self._shade.progress)
        self._animation.setEndValue(0.0)
        self._animation.start()

    def _finish(self):
        self._host.removeEventFilter(self)
        QApplication.instance().removeEventFilter(self)
        self.hide()
        if self._previous_focus is not None and self._previous_focus.isVisible():
            self._previous_focus.setFocus(Qt.FocusReason.OtherFocusReason)
        self._loop.quit()
        self.deleteLater()

    def eventFilter(self, watched, event):
        if watched is self._host:
            if event.type() == QEvent.Type.Resize:
                self.setGeometry(self._host.rect())
                self._layout_children()
            elif event.type() in (QEvent.Type.Close, QEvent.Type.Hide):
                self._animation.stop()
                self._result = False
                self._finish()
        if (event.type() == QEvent.Type.FocusIn and self.isVisible() and not self._closing
                and isinstance(watched, QWidget) and watched.window() is self._host
                and watched is not self and not self.isAncestorOf(watched)):
            buttons = self._content.findChildren(QPushButton)
            (self._initial_focus or (buttons[0] if buttons else self)).setFocus(Qt.FocusReason.OtherFocusReason)
            return True
        if event.type() == QEvent.Type.Shortcut and self._host.isActiveWindow():
            return True
        if event.type() in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease, QEvent.Type.ShortcutOverride):
            if not isinstance(watched, QWidget) or watched.window() is not self._host:
                return False
            if not (watched is self or self.isAncestorOf(watched)):
                return True
            if event.type() == QEvent.Type.KeyPress and event.key() == Qt.Key.Key_Escape:
                self.done(False)
                return True
        return super().eventFilter(watched, event)


def show_modal(parent, content, cancel_button, confirm_button):
    """Use the shared host policy for full-content confirmations too."""
    from desktop_agent.ui.compact_dialog import DialogCloseButton, dialog_host, present_dialog

    # ModalSurface keeps its existing layout and approval-specific content.
    host = dialog_host(parent)
    content.dark = getattr(host, "_dark", True)
    close = DialogCloseButton(content, content.dark)
    close.clicked.connect(lambda: content.finished.emit(False))
    cancel_button.clicked.connect(lambda: content.finished.emit(False))
    confirm_button.clicked.connect(lambda: content.finished.emit(True))
    return present_dialog(parent, content, initial_focus=cancel_button)
