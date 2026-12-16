"""Draggable stacks of screenshots shown in the activity stream."""

import ctypes
import os
from collections import deque
from ctypes import wintypes
from pathlib import Path

from PySide6.QtCore import (
    QAbstractAnimation,
    QEasingCurve,
    QFileInfo,
    QRectF,
    QSize,
    Qt,
    QUrl,
    QVariantAnimation,
)
from PySide6.QtGui import (
    QColor,
    QDesktopServices,
    QIcon,
    QImage,
    QImageReader,
    QPainter,
    QPen,
    QPixmap,
    QTransform,
)
from PySide6.QtWidgets import QDialog, QFileIconProvider, QLabel, QPushButton, QScrollArea, QVBoxLayout, QWidget

from desktop_agent.i18n import translate
from desktop_agent.ui.design_tokens import CORNERS, SCREENSHOT, TYPE
from desktop_agent.ui.motion import SCREENSHOT_TRANSITION_MS, reduce_motion
from desktop_agent.ui.theme import feature_color
from desktop_agent.ui.settings_controls import _continuous_rect


class ActivityScreenshotStack(QWidget):
    """Show screenshots as a layered, draggable deck with a caption below."""

    def __init__(self, icon_provider, dark=True, parent=None):
        super().__init__(parent)
        self.setObjectName("activityScreenshotStack")
        self.setFixedSize(SCREENSHOT.width, SCREENSHOT.height)
        self._icon_provider = icon_provider
        self._from_size = self._to_size = self.size()
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAccessibleName(translate("Screenshot"))
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._dark = dark
        self._items = []
        self._revealed_count = 0
        self._pending_captures = deque()
        self._index = -1
        self._offset = 0.0
        self._drag_start = None
        self._drag_delta = 0.0
        self._animation = QVariantAnimation(self)
        self._animation.setDuration(SCREENSHOT_TRANSITION_MS)
        self._animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._animation.valueChanged.connect(self._on_animation)
        self._animation.finished.connect(self._show_next_capture)
        self.previous = QPushButton(self)
        self.next = QPushButton(self)
        for button, name in (
            (self.previous, "Previous screenshot"),
            (self.next, "Next screenshot"),
        ):
            glyph = icon_provider("caret-right", muted=True)
            if button is self.previous:
                glyph = QIcon(glyph.pixmap(SCREENSHOT.navigation_button, SCREENSHOT.navigation_button).transformed(QTransform().scale(-1, 1)))
            button.setIcon(glyph)
            button.setIconSize(QSize(SCREENSHOT.navigation_icon, SCREENSHOT.navigation_icon))
            button.setFixedSize(SCREENSHOT.navigation_button, SCREENSHOT.navigation_button)
            button.setAccessibleName(translate(name))
            button.setToolTip(translate(name))
            button.setStyleSheet(
                "QPushButton { background: transparent; border: none; }"
                f"QPushButton:hover {{ background: {feature_color('screenshot_navigation_hover', self._dark)};"
                f"border-radius: {CORNERS.menu}px; }}"
            )
        self._position_navigation()
        self.previous.clicked.connect(lambda: self._select(self._index - 1))
        self.next.clicked.connect(lambda: self._select(self._index + 1))
        self._update_navigation()

    def add_capture(self, path, label, *, animate=True, monitor=False, process_id=None):
        if isinstance(path, (bytes, bytearray)):
            path = bytes(path)
            image = QImage.fromData(path)
            if not image.isNull():
                image = image.scaled(600, 320, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
        else:
            path = Path(path)
            reader = QImageReader(str(path))
            original = reader.size()
            if original.isValid():
                reader.setScaledSize(original.scaled(600, 320, Qt.AspectRatioMode.KeepAspectRatio))
            image = reader.read()
        if image.isNull():
            return False
        icon = (
            self._icon_provider("monitor", muted=True)
            if monitor
            else self._application_icon(process_id)
        )
        if icon.isNull():
            icon = self._icon_provider("monitor", muted=True)
        self._items.append((path, label, QPixmap.fromImage(image), icon))
        if animate and not reduce_motion() and len(self._items) > 1:
            self._pending_captures.append(len(self._items) - 1)
            if (
                self._animation.state() != QAbstractAnimation.State.Running
                and self._drag_start is None
            ):
                self._show_next_capture()
        else:
            self._animation.stop()
            self._pending_captures.clear()
            self._revealed_count = len(self._items)
            self._index = len(self._items) - 1
            self.setAccessibleDescription(label)
            self._update_navigation()
            self._offset = 0.0
            self._apply_size(self._capture_size(self._items[self._index]))
            self.update()
        return True

    @staticmethod
    def _application_icon(process_id):
        """Resolve the captured Windows process icon without sending its path to a model."""
        if os.name != "nt" or not isinstance(process_id, int) or process_id <= 0:
            return QIcon()
        try:
            kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
            kernel.OpenProcess.restype = wintypes.HANDLE
            kernel.QueryFullProcessImageNameW.argtypes = (
                wintypes.HANDLE,
                wintypes.DWORD,
                wintypes.LPWSTR,
                ctypes.POINTER(wintypes.DWORD),
            )
            kernel.QueryFullProcessImageNameW.restype = wintypes.BOOL
            kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
            handle = kernel.OpenProcess(0x1000, False, process_id)
            if not handle:
                return QIcon()
            try:
                size = wintypes.DWORD(32768)
                path = ctypes.create_unicode_buffer(size.value)
                if not kernel.QueryFullProcessImageNameW(handle, 0, path, ctypes.byref(size)):
                    return QIcon()
                return QFileIconProvider().icon(QFileInfo(path.value))
            finally:
                kernel.CloseHandle(handle)
        except (AttributeError, OSError, ValueError):
            return QIcon()

    @staticmethod
    def _capture_size(item):
        image_size = item[2].size().scaled(286, 270, Qt.AspectRatioMode.KeepAspectRatio)
        return QSize(max(150, image_size.width() + 16) + 38, image_size.height() + 36 + 20)

    def _position_navigation(self):
        self.previous.move(self.width() - 79, 14)
        self.next.move(self.width() - 35, 14)

    def _apply_size(self, size):
        self.setFixedSize(size)
        self._position_navigation()

    def _show_next_capture(self):
        if not self._pending_captures or self._drag_start is not None:
            return
        self._from_size = self.size()
        self._index = self._pending_captures.popleft()
        self._to_size = self._capture_size(self._items[self._index])
        self._revealed_count = self._index + 1
        self.setAccessibleDescription(self._items[self._index][1])
        self._update_navigation()
        self._animate_from(70.0)

    def _animate_from(self, offset):
        self._animation.stop()
        if reduce_motion():
            self._offset = 0.0
            self._apply_size(self._to_size)
            self.update()
            return
        self._animation.setStartValue(offset)
        self._animation.setEndValue(0.0)
        self._animation.start()

    def _on_animation(self, value):
        self._offset = float(value)
        start = float(self._animation.startValue() or 0)
        progress = 1.0 - min(1.0, abs(self._offset / start)) if start else 1.0
        self._apply_size(
            QSize(
                round(
                    self._from_size.width()
                    + (self._to_size.width() - self._from_size.width()) * progress
                ),
                round(
                    self._from_size.height()
                    + (self._to_size.height() - self._from_size.height()) * progress
                ),
            )
        )
        self.update()

    def _select(self, index):
        if 0 <= index < self._revealed_count and index != self._index:
            direction = 1 if index > self._index else -1
            self._from_size = self.size()
            self._index = index
            self._to_size = self._capture_size(self._items[index])
            self.setAccessibleDescription(self._items[index][1])
            self._update_navigation()
            self._animate_from(55.0 * direction)

    def _update_navigation(self):
        multiple = self._revealed_count > 1
        self.previous.setVisible(multiple)
        self.next.setVisible(multiple)
        self.previous.setEnabled(self._index > 0)
        self.next.setEnabled(self._index < self._revealed_count - 1)

    def mousePressEvent(self, event):
        if (
            event.button() == Qt.MouseButton.LeftButton
            and event.position().y() >= 42
            and event.position().y() < self.height() - 10
        ):
            self._animation.stop()
            self._drag_start = event.position().x()
            self._drag_delta = 0.0
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._drag_start is not None:
            self._drag_delta = event.position().x() - self._drag_start
            self._offset = max(-100.0, min(100.0, self._drag_delta))
            self.update()
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self._drag_start is not None:
            delta = self._drag_delta
            self._drag_start = None
            if (
                abs(delta) >= 45
                and 0 <= self._index + (-1 if delta > 0 else 1) < self._revealed_count
            ):
                self._select(self._index + (-1 if delta > 0 else 1))
            else:
                self._from_size = self._to_size = self.size()
                self._animate_from(self._offset)
                if abs(delta) < 5 and self._index >= 0:
                    self._open_capture(self._items[self._index])
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def _open_capture(self, item):
        source, label = item[:2]
        if not isinstance(source, bytes):
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(source)))
            return
        image = QImage.fromData(source)
        if image.isNull():
            return
        dialog = QDialog(self)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.setWindowTitle(label)
        screen = self.screen()
        available = screen.availableGeometry().size() if screen else QSize(1000, 700)
        dialog.resize(min(image.width() + 32, available.width()), min(image.height() + 32, available.height()))
        content = QLabel()
        content.setPixmap(QPixmap.fromImage(image))
        content.setAlignment(Qt.AlignmentFlag.AlignCenter)
        scroll = QScrollArea()
        scroll.setWidget(content)
        scroll.setWidgetResizable(True)
        layout = QVBoxLayout(dialog)
        layout.addWidget(scroll)
        self._preview_dialog = dialog
        dialog.show()

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Left, Qt.Key.Key_Right):
            self._select(self._index + (-1 if event.key() == Qt.Key.Key_Left else 1))
            event.accept()
            return
        super().keyPressEvent(event)

    def _draw_card(self, painter, item, x, y, angle, scale=1.0, perspective=0.0):
        painter.save()
        painter.translate(x, y)
        if perspective:
            transform = QTransform()
            transform.rotate(perspective, Qt.Axis.YAxis)
            painter.setTransform(transform, True)
        painter.rotate(angle)
        painter.scale(scale, scale)
        width = self.width() - 38
        height = self.height() - 20
        rect = QRectF(-width / 2, -height / 2, width, height)
        painter.setPen(QPen(QColor(feature_color("approval_menu_border", self._dark)), 1))
        painter.setBrush(QColor(feature_color("screenshot_card", self._dark)))
        painter.drawPath(_continuous_rect(rect, 13))
        header_icon = item[3].pixmap(14, 14)
        painter.drawPixmap(round(rect.left() + 9), round(rect.top() + 7), header_icon)
        caption_font = painter.font()
        caption_font.setPixelSize(TYPE.metadata)
        painter.setFont(caption_font)
        painter.setPen(QColor(feature_color("screenshot_caption", self._dark)))
        available = max(0, round(width - (115 if self._revealed_count > 1 else 36)))
        label = painter.fontMetrics().elidedText(item[1], Qt.TextElideMode.ElideRight, available)
        painter.drawText(
            QRectF(rect.left() + 29, rect.top() + 3, available, 22),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            label,
        )
        image_rect = QRectF(rect.left() + 8, rect.top() + 28, rect.width() - 16, rect.height() - 36)
        painter.save()
        painter.setClipPath(_continuous_rect(image_rect, 7))
        painter.fillRect(image_rect, QColor(feature_color("screenshot_background", self._dark)))
        image = item[2]
        size = image.size().scaled(image_rect.size().toSize(), Qt.AspectRatioMode.KeepAspectRatio)
        target = QRectF(
            image_rect.center().x() - size.width() / 2,
            image_rect.center().y() - size.height() / 2,
            size.width(),
            size.height(),
        )
        painter.drawPixmap(target, image, QRectF(image.rect()))
        painter.restore()
        painter.restore()

    def paintEvent(self, event):
        if self._index < 0:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        center_x, center_y = self.width() / 2, self.height() / 2
        behind = [
            item
            for index, item in enumerate(self._items[: self._revealed_count])
            if index != self._index
        ][-2:]
        for depth, item in enumerate(behind):
            self._draw_card(
                painter,
                item,
                center_x - 4 + (depth * 5),
                center_y - (len(behind) - depth) * 3,
                -3.5 if depth == 0 else 3.5,
                0.95 + depth * 0.02,
            )
        self._draw_card(
            painter,
            self._items[self._index],
            center_x + self._offset,
            center_y,
            max(-12.0, min(12.0, self._offset / 8)),
            perspective=max(-20.0, min(20.0, self._offset / 5)),
        )
        if self._revealed_count > 1:
            font = painter.font()
            font.setPixelSize(TYPE.tiny)
            painter.setFont(font)
            painter.setPen(QColor(feature_color("screenshot_indicator", self._dark)))
            painter.drawText(
                QRectF(self.width() - 54, 15, 20, 26),
                Qt.AlignmentFlag.AlignCenter,
                f"{self._index + 1}/{self._revealed_count}",
            )
        painter.end()
