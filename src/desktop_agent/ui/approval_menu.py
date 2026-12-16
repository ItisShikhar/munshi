"""Shared approval-mode menu and confirmation flow."""

from PySide6.QtCore import QPoint, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QGuiApplication, QPainter
from PySide6.QtWidgets import QHBoxLayout, QLabel, QMenu, QPushButton, QSizePolicy, QVBoxLayout, QWidget, QWidgetAction

from desktop_agent.i18n import translate
from desktop_agent.ui.design_tokens import CONTROL_SIZE, CORNERS, TYPE, WINDOW
from desktop_agent.ui.icons import lucide_icon
from desktop_agent.ui.settings_controls import SettingsComboBox, _continuous_rect
from desktop_agent.ui.theme import feature_color, theme_for


class ApprovalMenu(QMenu):
    """One permissions menu for the composer and settings."""

    mode_selected = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._dark = True
        self._mode = "ask"
        self._anchor = parent
        self.setObjectName("approvalMenu")
        self.setWindowFlag(Qt.WindowType.FramelessWindowHint, True)
        self.setWindowFlag(Qt.WindowType.NoDropShadowWindowHint, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)

    def paintEvent(self, event):
        del event
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setBrush(QColor(theme_for(self._dark).field))
        painter.setPen(QColor(feature_color("approval_menu_border", self._dark)))
        painter.drawPath(_continuous_rect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), CORNERS.sidebar_item))
        painter.end()

    def configure(self, mode: str, dark: bool, *, zoom: float = 1.0) -> None:
        self._mode, self._dark = mode, dark
        theme = theme_for(dark)
        warning = feature_color("warning", dark)
        self.setStyleSheet(f"""
            QMenu#approvalMenu {{ background: transparent; border: none; padding: {WINDOW.approval_menu_padding}px; }}
            QLabel#approvalMenuHeading {{ color: {theme.muted}; padding: {WINDOW.approval_heading_top}px {WINDOW.approval_heading_horizontal}px {WINDOW.approval_heading_bottom}px; }}
            QPushButton#approvalOption {{ background: transparent; border: none; color: {theme.text};
                border-radius: {CORNERS.menu}px; padding: 0; text-align: left; }}
            QPushButton#approvalOption:hover {{ background: {theme.hover}; }}
            QLabel#approvalOptionTitle {{ color: {theme.text}; font-weight: {TYPE.semibold}; }}
            QLabel#approvalDescription {{ color: {theme.muted}; font-size: {round(TYPE.supporting * zoom)}px; }}
        """)
        self.clear()
        header = QWidgetAction(self)
        heading = QLabel(translate("How should actions be approved?"))
        heading.setObjectName("approvalMenuHeading")
        header.setDefaultWidget(heading)
        header.setEnabled(False)
        self.addAction(header)
        for value, title, description, icon in (
            ("ask", "Ask for approval", "Ask before each desktop action", "hand-palm"),
            ("autonomous", "Full access", "Run desktop actions without asking", "shield-check"),
        ):
            action = QWidgetAction(self)
            option = QPushButton()
            option.setObjectName("approvalOption")
            option.setAccessibleName(translate(title))
            row = QHBoxLayout(option)
            row.setContentsMargins(8, 4, 8, 4)
            row.setSpacing(10)
            glyph = QLabel()
            glyph.setPixmap(lucide_icon(icon, warning if value == "autonomous" else theme.diagnostics).pixmap(18, 18))
            glyph.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            row.addWidget(glyph)
            labels = QVBoxLayout()
            labels.setContentsMargins(0, 0, 0, 0)
            labels.setSpacing(0)
            name = QLabel(translate(title))
            name.setObjectName("approvalOptionTitle")
            detail = QLabel(translate(description))
            detail.setObjectName("approvalDescription")
            for label in (name, detail):
                if value == "autonomous":
                    label.setStyleSheet(f"color: {warning};")
                label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
                label.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
                labels.addWidget(label)
            row.addLayout(labels, 1)
            if mode == value:
                check = QLabel()
                check.setPixmap(lucide_icon("check", theme.text).pixmap(16, 16))
                check.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
                row.addWidget(check)
            option.setMinimumHeight(name.fontMetrics().height() + detail.fontMetrics().height() + 8)
            option.setMinimumWidth(round(320 * zoom))
            option.clicked.connect(lambda _checked=False, selected=value: self._select(selected))
            action.setDefaultWidget(option)
            self.addAction(action)

    def keyPressEvent(self, event) -> None:
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            action = self.activeAction()
            button = action.defaultWidget() if isinstance(action, QWidgetAction) else None
            if isinstance(button, QPushButton) and button.isEnabled():
                button.click()
                event.accept()
                return
        super().keyPressEvent(event)

    def _select(self, selected: str) -> None:
        self.close()
        def finish():
            if selected == "autonomous" and self._mode != "autonomous":
                from desktop_agent.ui.full_access_dialog import confirm_full_access
                if not confirm_full_access(self._anchor.window()):
                    return
            self.mode_selected.emit(selected)
        QTimer.singleShot(0, finish)

    def open_at(self, anchor, *, above: bool) -> None:
        self._anchor = anchor
        self.ensurePolished()
        for option in self.findChildren(QPushButton, "approvalOption"):
            option.ensurePolished()
            name = option.findChild(QLabel, "approvalOptionTitle")
            detail = option.findChild(QLabel, "approvalDescription")
            if name is not None and detail is not None:
                name.ensurePolished()
                detail.ensurePolished()
                option.setMinimumHeight(
                    name.fontMetrics().height() + detail.fontMetrics().height() + 8
                )
                option.updateGeometry()
        self.updateGeometry()
        size = self.sizeHint()
        point = anchor.mapToGlobal(QPoint(0, 0 if above else anchor.height()))
        screen = QGuiApplication.screenAt(point) or anchor.screen()
        bounds = screen.availableGeometry()
        x = max(bounds.left(), min(point.x(), bounds.right() - size.width() + 1))
        preferred = point.y() - size.height() - 6 if above else point.y() + 4
        y = max(bounds.top(), min(preferred, bounds.bottom() - size.height() + 1))
        self.popup(QPoint(x, y))


class ApprovalModeComboBox(SettingsComboBox):
    """A settings selector that uses the same approval menu as the composer."""

    mode_selected = Signal(str)

    def __init__(self):
        super().__init__()
        self.approval_menu = ApprovalMenu(self)
        self.approval_menu.mode_selected.connect(self._apply_selection)
        self.currentIndexChanged.connect(self._update_icon_colors)

    def _apply_selection(self, mode: str) -> None:
        if self.findData(mode) >= 0 and mode != self.currentData():
            self.mode_selected.emit(mode)

    def _update_icon_colors(self, *_args) -> None:
        dark = not bool(self.window().property("lightAppearance"))
        theme = theme_for(dark)
        for mode, icon in (("ask", "hand-palm"), ("autonomous", "shield-check")):
            index = self.findData(mode)
            if index >= 0:
                self.setItemIcon(index, lucide_icon(icon, feature_color("warning", dark) if mode == "autonomous" else theme.text))
        from PySide6.QtGui import QPalette
        palette = self.palette()
        color = QColor(feature_color("warning", dark) if self.currentData() == "autonomous" else theme.text)
        for role in (QPalette.ColorRole.Text, QPalette.ColorRole.ButtonText):
            palette.setColor(role, color)
        self.setPalette(palette)
        self.setStyleSheet(f"QComboBox {{ color: {color.name()}; }}" if self.currentData() == "autonomous" else "")
        self.setIconSize(QSize(CONTROL_SIZE.settings_dropdown_icon, CONTROL_SIZE.settings_dropdown_icon))
        self.update()

    def keyPressEvent(self, event) -> None:
        # QComboBox normally changes items directly on arrow keys and typing.
        # All permission changes must go through the shared confirmation menu.
        if event.key() in (
            Qt.Key.Key_Up, Qt.Key.Key_Down, Qt.Key.Key_Home, Qt.Key.Key_End,
            Qt.Key.Key_PageUp, Qt.Key.Key_PageDown, Qt.Key.Key_Space,
            Qt.Key.Key_Return, Qt.Key.Key_Enter,
        ):
            self.showPopup()
            event.accept()
        elif event.text() and event.text().isprintable():
            event.accept()
        else:
            QWidget.keyPressEvent(self, event)

    def wheelEvent(self, event) -> None:
        event.ignore()

    def showPopup(self) -> None:
        self.popupOpening.emit()
        dark = not bool(self.window().property("lightAppearance"))
        zoom = getattr(self.window(), "_ui_zoom", 1.0)
        self.approval_menu.configure(self.currentData(), dark, zoom=zoom)
        self.approval_menu.open_at(self, above=False)

    def hidePopup(self) -> None:
        self.approval_menu.close()
