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
    QFont,
    QFontMetrics,
    QIcon,
    QImage,
    QImageReader,
    QPainter,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import QFileIconProvider, QFrame, QLabel, QScrollArea, QWidget

from desktop_agent.i18n import translate
from desktop_agent.ui.design_tokens import DIALOG, SCREENSHOT, SPACING, TYPE
from desktop_agent.ui.compact_dialog import CompactDialogContent, present_dialog
from desktop_agent.ui.motion import SCREENSHOT_TRANSITION_MS, reduce_motion
from desktop_agent.ui.settings_controls import _continuous_rect
from desktop_agent.ui.tertiary_button import TertiaryButton
from desktop_agent.ui.theme import BLACK, feature_color, theme_for


class ActivityScreenshotStack(QWidget):
    """Show screenshots as a horizontally stacked, draggable deck."""

    def __init__(self, icon_provider, dark=True, parent=None):
        super().__init__(parent)
        self.setObjectName("activityScreenshotStack")
        self.setFixedSize(SCREENSHOT.width, SCREENSHOT.height)
        self._icon_provider = icon_provider
        self._card_size = self.size()
        self._from_size = self._to_size = self._card_size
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
        # The screenshot header has a dark scrim in either app theme.
        nav_style = dict(dark=True, icon_name="caret-right-bold", icon_size=SCREENSHOT.navigation_icon)
        self.previous = TertiaryButton("", back_icon=True, parent=self, **nav_style)
        self.next = TertiaryButton("", parent=self, **nav_style)
        for button, name in (
            (self.previous, "Previous screenshot"),
            (self.next, "Next screenshot"),
        ):
            button.setFixedSize(SCREENSHOT.navigation_button, SCREENSHOT.navigation_button)
            button.setAccessibleName(translate(name))
            button.setToolTip(translate(name))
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
        padding = 2 * SCREENSHOT.card_padding
        return QSize(image_size.width() + padding, image_size.height() + padding)

    def _stack_gutter(self):
        return min(SCREENSHOT.max_stack_gutter, max(0, self._revealed_count - 1) * SCREENSHOT.stack_peek)

    def _counter_text(self):
        return f"{self._index + 1}/{self._revealed_count}"

    def _counter_font(self):
        font = QFont(self.font())
        font.setPixelSize(SCREENSHOT.counter_font_size)
        font.setWeight(QFont.Weight(TYPE.bold))
        return font

    def _position_navigation(self):
        button_size = SCREENSHOT.navigation_button
        padding = SCREENSHOT.card_padding
        right = self._card_size.width() - padding - SPACING.micro
        y = padding + (SCREENSHOT.header_height - button_size) // 2
        counter_width = QFontMetrics(self._counter_font()).horizontalAdvance(self._counter_text())
        counter_width += 2 * SPACING.micro
        self.next.move(right - button_size, y)
        self.previous.move(self.next.x() - counter_width - button_size, y)
        self._counter_rect = QRectF(self.next.x() - counter_width, y, counter_width, button_size)

    def _apply_size(self, size):
        self._card_size = size
        self.setFixedSize(size.width() + self._stack_gutter(), size.height())
        self._position_navigation()

    def _show_next_capture(self):
        if not self._pending_captures or self._drag_start is not None:
            return
        self._from_size = self._card_size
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
            self._from_size = self._card_size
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
        self._position_navigation()

    def mousePressEvent(self, event):
        if (
            event.button() == Qt.MouseButton.LeftButton
            and event.position().y() >= 0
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
                self._from_size = self._to_size = self._card_size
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
        dialog = CompactDialogContent(
            label, "", dark=self._dark, confirm_text=translate("Close"), icon="images",
        )
        dialog.findChild(QLabel, "compactDetail").hide()
        screen = self.screen()
        available = screen.availableGeometry().size() if screen else QSize(1000, 700)
        padding = 2 * (DIALOG.compact_padding + DIALOG.compact_border)
        dialog.setFixedWidth(min(
            max(DIALOG.compact_width, image.width() + padding),
            available.width() - 2 * SPACING.medium,
        ))
        chrome_height = dialog.sizeHint().height()
        content = QLabel()
        content.setPixmap(QPixmap.fromImage(image))
        content.setAlignment(Qt.AlignmentFlag.AlignCenter)
        scroll = QScrollArea()
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setStyleSheet("QScrollArea, QScrollArea > QWidget > QWidget { background: transparent; }")
        scroll.setWidget(content)
        scroll.setWidgetResizable(True)
        scroll.setMinimumHeight(min(image.height(), max(1, available.height() - chrome_height - 2 * SPACING.medium)))
        dialog.layout().insertWidget(2, scroll)
        self._preview_dialog = dialog
        try:
            present_dialog(self, dialog, initial_focus=dialog.confirm)
        finally:
            self._preview_dialog = None

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Left, Qt.Key.Key_Right):
            self._select(self._index + (-1 if event.key() == Qt.Key.Key_Left else 1))
            event.accept()
            return
        super().keyPressEvent(event)

    def _draw_card(self, painter, item, rect, *, front=False):
        painter.save()
        path = _continuous_rect(rect, SCREENSHOT.card_radius)
        shadow = path.translated(0, SCREENSHOT.shadow_offset_y)
        shadow_color = QColor(BLACK)
        for width, alpha in SCREENSHOT.shadow_strokes:
            shadow_color.setAlpha(alpha)
            painter.strokePath(shadow, QPen(shadow_color, width))
        painter.setClipPath(path)
        image = item[2]
        # Crop to the card during mixed-aspect transitions without stretching pixels.
        scale = max(rect.width() / image.width(), rect.height() / image.height())
        source_width, source_height = rect.width() / scale, rect.height() / scale
        source_rect = QRectF(
            (image.width() - source_width) / 2, (image.height() - source_height) / 2,
            source_width, source_height,
        )
        painter.drawPixmap(rect, image, source_rect)
        painter.fillRect(
            QRectF(rect.left(), rect.top(), rect.width(), SCREENSHOT.header_height),
            QColor(0, 0, 0, 150),
        )
        if front:
            header_icon = item[3].pixmap(14, 14)
            painter.drawPixmap(round(rect.left() + 9), round(rect.top() + 7), header_icon)
            caption_font = painter.font()
            caption_font.setPixelSize(TYPE.metadata)
            painter.setFont(caption_font)
            painter.setPen(QColor("#ffffff"))
            available = (
                self.previous.x() - SCREENSHOT.card_padding - 29 if self._revealed_count > 1
                else rect.width() - 36
            )
            available = max(0, round(available))
            label = painter.fontMetrics().elidedText(item[1], Qt.TextElideMode.ElideRight, available)
            painter.drawText(
                QRectF(rect.left() + 29, rect.top() + 3, available, 22),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                label,
            )
        else:
            painter.strokePath(path, QPen(QColor(theme_for(self._dark).window_border), 2))
        painter.restore()

    def paintEvent(self, event):
        if self._index < 0:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        inset = SCREENSHOT.card_padding
        rect = QRectF(inset, inset, self._card_size.width() - 2 * inset, self.height() - 2 * inset)
        behind = [
            item for index, item in enumerate(self._items[: self._revealed_count])
            if index != self._index
        ]
        if behind:
            gutter = self.width() - self._card_size.width()
            peek = gutter / len(behind)
            for depth, item in zip(range(len(behind), 0, -1), behind, strict=True):
                shrink = 1.0 - SCREENSHOT.stack_scale_step ** depth
                vertical_inset = rect.height() * shrink / 2
                # Anchor the right edge so the scale never eats into the peek.
                card_rect = rect.adjusted(rect.width() * shrink, vertical_inset, 0, -vertical_inset)
                self._draw_card(painter, item, card_rect.translated(depth * peek, 0))
        self._draw_card(painter, self._items[self._index], rect.translated(self._offset, 0), front=True)
        if self._revealed_count > 1:
            painter.setFont(self._counter_font())
            painter.setPen(QColor(feature_color("screenshot_indicator", self._dark)))
            painter.drawText(self._counter_rect, Qt.AlignmentFlag.AlignCenter, self._counter_text())
        painter.end()
