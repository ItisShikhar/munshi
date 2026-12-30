"""Compact choices shared by in-app overlays and tray-side dialogs."""

import sys

from PySide6.QtCore import QEvent, QPoint, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QCursor, QGuiApplication, QPainter, QPen
from PySide6.QtWidgets import (
    QApplication, QDialog, QHBoxLayout, QLabel, QMessageBox,
    QPlainTextEdit, QPushButton, QVBoxLayout, QWidget,
)

from desktop_agent.i18n import translate
from desktop_agent.ui.design_tokens import CORNERS, DIALOG, SPACING, TYPE
from desktop_agent.ui.icons import lucide_icon
from desktop_agent.ui.modal_overlay import ModalOverlay
from desktop_agent.ui.settings_controls import _continuous_rect
from desktop_agent.ui.theme import ACRYLIC_SURFACE_ALPHA, WHITE, feature_color, theme_for


class DialogCloseButton(QPushButton):
    """The shared corner hit area and theme-aware close affordance."""

    def __init__(self, parent, dark):
        super().__init__(parent)
        self._dark = dark
        self.setObjectName("compactClose")
        self.setAccessibleName(translate("Close"))
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._idle_color = feature_color("dialog_muted", self._dark)
        self.setIcon(lucide_icon("x", self._idle_color))
        self.setIconSize(QSize(DIALOG.compact_close_icon, DIALOG.compact_close_icon))
        self.setFixedSize(DIALOG.compact_close_width, DIALOG.compact_close_height)
        self.setStyleSheet(f"""
            QPushButton {{ background: transparent; border: none; border-radius: 0; padding: 0; }}
            QPushButton:hover:enabled {{ background: {feature_color("close_hover", dark)}; }}
        """)
        parent.installEventFilter(self)
        self.move(parent.width() - self.width(), 0)
        self.raise_()

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.Resize:
            self.move(watched.width() - self.width(), 0)
        return super().eventFilter(watched, event)

    def set_idle_color(self, color):
        self._idle_color = color
        if self.isEnabled() and not self.underMouse():
            self.setIcon(lucide_icon("x", color))

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.EnabledChange:
            color = self._idle_color if self.isEnabled() else feature_color("brand_button_disabled_text", self._dark)
            self.setIcon(lucide_icon("x", color))

    def enterEvent(self, event):
        if self.isEnabled():
            self.setIcon(lucide_icon("x", WHITE))
        super().enterEvent(event)

    def leaveEvent(self, event):
        if self.isEnabled():
            self.setIcon(lucide_icon("x", self._idle_color))
        super().leaveEvent(event)


    def paintEvent(self, event):
        # Clip hover paint to the same outline as the card, keeping the full hit area.
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            outline = _continuous_rect(
                QRectF(self.parentWidget().rect()).adjusted(.5, .5, -.5, -.5),
                DIALOG.compact_radius,
            ).translated(-self.x(), -self.y())
            painter.setClipPath(outline)
            if self.isEnabled() and (self.underMouse() or self.isDown()):
                painter.fillRect(self.rect(), QColor(feature_color("close_hover", self._dark)))
            size = self.iconSize()
            icon_rect = self.rect()
            icon_rect.setSize(size)
            icon_rect.moveCenter(self.rect().center())
            self.icon().paint(painter, icon_rect)


class CompactDialogContent(QWidget):
    """A compact card whose close hit target reaches the upper-right edge."""

    finished = Signal(bool)

    def __init__(self, title, message, *, dark=True, confirm_text=None, cancel_text=None, icon="info", auto_accept=True):
        super().__init__()
        self.dark = dark
        self.acrylic = False
        text = feature_color("dialog_text", dark)
        muted = feature_color("dialog_muted", dark)
        button = feature_color("dialog_button", dark)
        hover = feature_color("dialog_button_hover", dark)
        self.setFixedWidth(DIALOG.compact_width)
        self.setStyleSheet(f"""
            QLabel {{ color: {text}; background: transparent; font-size: {TYPE.body}px;
                font-weight: {TYPE.medium}; }}
            QLabel#compactTitle {{ font-size: {TYPE.conversation_heading}px; font-weight: {TYPE.semibold}; }}
            QLabel#compactDetail {{ color: {muted}; }}
            QPushButton {{ color: {text}; background: {button}; border: 1px solid transparent;
                border-radius: {CORNERS.settings_button}px;
                padding: {DIALOG.compact_button_vertical}px {DIALOG.compact_button_horizontal}px;
                font-size: {TYPE.body}px; font-weight: {TYPE.semibold}; }}
            QPushButton:hover:enabled {{ background: {hover}; color: {text}; }}
            QPushButton#compactConfirm {{
                background: {feature_color("dialog_action_background", dark)};
                color: {feature_color("dialog_action_text", dark)};
            }}
            QPushButton#compactConfirm:hover:enabled {{
                background: {feature_color("dialog_action_hover", dark)};
                color: {feature_color("dialog_action_text", dark)};
            }}
            QPushButton#compactConfirm:pressed:enabled {{
                background: {feature_color("dialog_action_background", dark)};
                color: {feature_color("dialog_action_text", dark)};
            }}
            QPushButton:focus {{ border-color: transparent; background: {hover}; }}
            QPushButton#compactConfirm:focus:enabled {{
                border-color: transparent;
                background: {feature_color("dialog_action_hover", dark)};
                color: {feature_color("dialog_action_text", dark)};
            }}
            QPushButton#compactConfirm:disabled {{
                background: {feature_color("brand_button_disabled_background", dark)};
                color: {feature_color("brand_button_disabled_text", dark)};
            }}
            QPushButton#compactClose {{ background: transparent; padding: 0; border-radius: 0; }}
            QPushButton#compactClose:hover:enabled {{ background: {feature_color("close_hover", dark)}; }}
        """)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(*([DIALOG.compact_padding + DIALOG.compact_border] * 4))
        layout.setSpacing(DIALOG.compact_gap)
        header = QHBoxLayout()
        header.setSpacing(DIALOG.compact_icon_gap)
        header.setContentsMargins(0, 0, DIALOG.compact_header_right, 0)
        heading = QLabel(title, self)
        heading.setObjectName("compactTitle")
        heading.setWordWrap(True)
        heading.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        heading.ensurePolished()

        if icon is not None:
            # Center the icon on the first title line, including when the title wraps.
            line_height = heading.fontMetrics().height()
            icon_size = DIALOG.compact_icon
            header_height = max(line_height, icon_size)
            heading.setContentsMargins(0, (header_height - line_height) // 2, 0, 0)
            symbol = QLabel(self)
            symbol.setAlignment(Qt.AlignmentFlag.AlignCenter)
            symbol.setFixedSize(icon_size, header_height)
            symbol.setPixmap(lucide_icon(icon, text, size=icon_size).pixmap(icon_size))
            header.addWidget(symbol, 0, Qt.AlignmentFlag.AlignTop)
        header.addWidget(heading, 1, Qt.AlignmentFlag.AlignTop)
        layout.addLayout(header)
        detail = QLabel(message)
        detail.setObjectName("compactDetail")
        detail.setWordWrap(True)
        detail.setContentsMargins(DIALOG.compact_detail_indent, 0, 0, 0)
        layout.addWidget(detail)
        layout.addSpacing(DIALOG.compact_action_gap - DIALOG.compact_gap)
        actions = QHBoxLayout()
        actions.setSpacing(SPACING.compact)
        actions.addStretch()
        self.cancel = None
        if cancel_text:
            cancel = self._make_action_button(cancel_text)
            cancel.setAutoDefault(False)
            cancel.setCursor(Qt.CursorShape.PointingHandCursor)
            cancel.clicked.connect(lambda: self.finished.emit(False))
            actions.addWidget(cancel)
            self.cancel = cancel
        self.confirm = self._make_action_button(confirm_text or translate("OK"))
        self.confirm.setObjectName("compactConfirm")
        self.confirm.setAutoDefault(False)
        self.confirm.setCursor(Qt.CursorShape.PointingHandCursor)
        if auto_accept:
            self.confirm.clicked.connect(lambda: self.finished.emit(True))
        actions.addWidget(self.confirm)
        layout.addLayout(actions)
        self.close_button = DialogCloseButton(self, dark)
        self.close_button.clicked.connect(lambda: self.finished.emit(False))

    def _make_action_button(self, text):
        return QPushButton(text)

    def _surface_color(self):
        return QColor(feature_color("dialog_surface", self.dark))

    def paintEvent(self, event):
        background = self._surface_color()
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(QPen(QColor(feature_color("dialog_border", self.dark)), DIALOG.compact_border))
            painter.setBrush(background)
            painter.drawPath(_continuous_rect(QRectF(self.rect()).adjusted(.5, .5, -.5, -.5), DIALOG.compact_radius))


class _DialogDragArea(QWidget):
    # Use the native title-bar drag behavior on a frameless window.

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            handle = self.window().windowHandle()
            if handle is not None and handle.startSystemMove():
                event.accept()
                return
        super().mousePressEvent(event)


class CompactTrayDialog(QDialog):
    """Host a compact dialog on an antialiased acrylic surface."""

    def __init__(
        self, content, parent=None, anchor=None, initial_focus=None, *,
        centered=False, movable=False,
    ):
        window_type = Qt.WindowType.Dialog if centered else Qt.WindowType.Tool
        super().__init__(parent, window_type | Qt.WindowType.FramelessWindowHint)
        self.content = content
        self._initial_focus = initial_focus
        self._drag_area = None
        self._host_backdrop = None
        self._system_moving = False
        self._backdrop_retry = QTimer(self)
        self._backdrop_retry.setSingleShot(True)
        self._backdrop_retry.setInterval(100)
        self._backdrop_retry.timeout.connect(self._restore_backdrop)
        heading = content.findChild(QLabel, "compactTitle")
        self.setWindowTitle(heading.text() if heading is not None else content.windowTitle())
        # One per-pixel-alpha surface owns the silhouette, as in the floating bar.
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        if movable:
            self._drag_area = _DialogDragArea(content)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(content)
        content.finished.connect(lambda accepted: self.done(int(bool(accepted))))
        self.adjustSize()
        point = anchor.bottomLeft() if anchor is not None else QCursor.pos()
        screen = QGuiApplication.screenAt(point) or QGuiApplication.primaryScreen()
        bounds = screen.availableGeometry()
        if centered:
            self.move(bounds.center() - self.rect().center())
            return
        gutter = SPACING.medium
        top = point.y() + gutter
        if anchor is not None and top + self.height() > bounds.bottom() - gutter:
            top = anchor.top() - self.height() - gutter
        self.move(QPoint(
            max(bounds.left() + gutter, min(point.x(), bounds.right() - self.width() - gutter)),
            max(bounds.top() + gutter, min(top, bounds.bottom() - self.height() - gutter)),
        ))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self._drag_area is not None:
            close = self.content.close_button
            self._drag_area.setGeometry(0, 0, max(0, self.width() - close.width()), close.height())
            self._drag_area.raise_()
        if self._host_backdrop is not None:
            self._sync_backdrop()

    def nativeEvent(self, event_type, message):
        if sys.platform == "win32" and event_type == b"windows_generic_MSG":
            from ctypes.wintypes import MSG

            code = MSG.from_address(int(message)).message
            if code == 0x0231:  # WM_ENTERSIZEMOVE
                self._system_moving = True
                if self._host_backdrop is not None:
                    self._host_backdrop.hide()
                self._sync_backdrop()
                # Paint the solid surface before Windows starts its move loop.
                self.content.repaint()
            elif code == 0x0232:  # WM_EXITSIZEMOVE
                self._system_moving = False
                # Qt updates the final geometry after processing this message.
                QTimer.singleShot(0, self._restore_backdrop)
        return super().nativeEvent(event_type, message)

    def _restore_backdrop(self):
        if self.isVisible() and not self.isMinimized() and not self._system_moving:
            self._ensure_backdrop()
            self._sync_backdrop(restack=True)

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.ActivationChange and self.isActiveWindow():
            QTimer.singleShot(0, self._restore_backdrop)
        if event.type() == QEvent.Type.WindowStateChange:
            backdrop = getattr(self, "_host_backdrop", None)
            if self.isMinimized():
                if backdrop is not None:
                    backdrop.hide()
            else:
                QTimer.singleShot(0, self._restore_backdrop)

    def moveEvent(self, event):
        super().moveEvent(event)
        self._sync_backdrop()
        if self._host_backdrop is None and self.isVisible() and not self._system_moving:
            self._backdrop_retry.start()

    def showEvent(self, event):
        super().showEvent(event)
        self._restore_backdrop()
        if self._host_backdrop is None:
            self._backdrop_retry.start()
        if self._initial_focus is not None:
            self._initial_focus.setFocus()

    def _ensure_backdrop(self):
        if sys.platform == "win32" and self._host_backdrop is None:
            from desktop_agent.platform.windows.host_backdrop import HostBackdrop

            try:
                self._host_backdrop = HostBackdrop(
                    topmost=bool(self.windowFlags() & Qt.WindowType.WindowStaysOnTopHint),
                )
            except OSError:
                pass

    def hideEvent(self, event):
        self._backdrop_retry.stop()
        self._system_moving = False
        if self._host_backdrop is not None:
            self._host_backdrop.close()
            self._host_backdrop = None
        super().hideEvent(event)

    def _sync_backdrop(self, *, restack=False):
        if self.isMinimized():
            return
        if self._host_backdrop is not None and not self._system_moving:
            outline = _continuous_rect(QRectF(self.rect()).adjusted(.5, .5, -.5, -.5),
                                       DIALOG.compact_radius)
            if not self._host_backdrop.present(self, outline, restack=restack):
                self._host_backdrop.close()
                self._host_backdrop = None
        enabled = self._host_backdrop is not None and not self._system_moving
        if isinstance(self.content, CompactDialogContent):
            self.content.acrylic = enabled
        elif hasattr(self.content, "_background"):
            self.content._background.setAlpha(ACRYLIC_SURFACE_ALPHA if enabled else 255)
        self.content.update()


def configure_dialogs(window, *anchors):
    """Register the main app and nearby tray UI once during startup."""
    application = QApplication.instance()
    application._munshi_dialog_window = window
    application._munshi_dialog_anchors = anchors


def dialog_host(parent):
    application = QApplication.instance()
    return getattr(application, "_munshi_dialog_window", None) or (parent.window() if parent else None)


def tray_dialog_anchor():
    """Prefer the floating bar, then a visible companion, then the pointer."""
    for widget in getattr(QApplication.instance(), "_munshi_dialog_anchors", ()):
        if widget.isVisible() and not widget.isMinimized():
            return widget.frameGeometry()
    return None


def present_dialog(parent, content, *, initial_focus=None, corner_radius=0):
    """Present content without ever restoring the hidden main window."""
    host = dialog_host(parent)
    if host is not None and host.isVisible() and not host.isMinimized():
        modal = ModalOverlay(host, content, initial_focus=initial_focus, corner_radius=corner_radius)
        content.finished.connect(modal.done)
        try:
            return modal.exec()
        finally:
            modal.deleteLater()
    dialog = CompactTrayDialog(content, host, anchor=tray_dialog_anchor(), initial_focus=initial_focus)
    try:
        return dialog.exec() == QDialog.DialogCode.Accepted
    finally:
        dialog.deleteLater()


def show_compact_dialog(parent, title, message, *, focus_cancel=False, **options):
    """Use the same compact content and theme for notices and confirmations."""
    host = dialog_host(parent)
    options.setdefault("dark", getattr(host, "_dark", True))
    content = CompactDialogContent(title, message, **options)
    focus = content.cancel if focus_cancel and content.cancel is not None else content.confirm
    return present_dialog(parent, content, initial_focus=focus)


class AppMessageBox:
    """Existing message-box call sites share Munshi's presentation policy."""

    StandardButton = QMessageBox.StandardButton

    @staticmethod
    def information(parent, title, message):
        accepted = show_compact_dialog(parent, title, message)
        return QMessageBox.StandardButton.Ok if accepted else QMessageBox.StandardButton.Cancel

    @staticmethod
    def warning(parent, title, message):
        accepted = show_compact_dialog(parent, title, message, icon="triangle-alert")
        return QMessageBox.StandardButton.Ok if accepted else QMessageBox.StandardButton.Cancel

    critical = warning

    @staticmethod
    def question(parent, title, message):
        accepted = show_compact_dialog(
            parent, title, message, confirm_text=translate("Yes"),
            cancel_text=translate("No"), focus_cancel=True, icon="shield-check",
        )
        return QMessageBox.StandardButton.Yes if accepted else QMessageBox.StandardButton.No


def edit_dialog_text(parent, title, label, text):
    """Edit a draft through the same dialog surface and host policy."""
    host = dialog_host(parent)
    dark = getattr(host, "_dark", True)
    theme = theme_for(dark)
    content = CompactDialogContent(
        title, label, dark=dark, icon="pencil-simple",
        confirm_text=translate("Save"), cancel_text=translate("Cancel"),
    )
    editor = QPlainTextEdit(text)
    editor.setMinimumHeight(DIALOG.compact_editor_height)
    editor.setStyleSheet(f"""
        QPlainTextEdit {{ color: {theme.text}; background: {theme.field};
            border: 1px solid {theme.panel_border}; border-radius: {CORNERS.input}px;
            padding: {SPACING.input_vertical}px {SPACING.input_horizontal}px; }}
    """)
    content.layout().insertWidget(2, editor)
    accepted = present_dialog(parent, content, initial_focus=editor)
    return editor.toPlainText(), accepted
