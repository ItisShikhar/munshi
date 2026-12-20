"""Shared quiet text actions, matching the activity disclosure."""

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QIcon, QTransform
from PySide6.QtWidgets import QPushButton

from desktop_agent.ui.design_tokens import CONTROL_SIZE, SPACING, TYPE
from desktop_agent.ui.icons import lucide_icon
from desktop_agent.ui.theme import theme_for


class TertiaryButton(QPushButton):
    """Muted text and icon that brighten on hover without a background."""

    def __init__(
        self, text: str, *, dark: bool, back_icon: bool = False,
        icon_name: str | None = None, icon_size: int = CONTROL_SIZE.settings_dropdown_icon,
        parent=None,
    ):
        super().__init__(text, parent)
        self._dark = dark
        self._back_icon = back_icon
        self._icon_name = icon_name or ("caret-right" if back_icon else None)
        self.setObjectName("tertiaryButton")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setIconSize(QSize(icon_size, icon_size))
        theme = theme_for(dark)
        self.setStyleSheet(f"""
            QPushButton#tertiaryButton {{ background: transparent; border: none;
                color: {theme.diagnostics}; font-weight: {TYPE.medium};
                padding: {SPACING.micro}px {SPACING.related}px; }}
            QPushButton#tertiaryButton:hover, QPushButton#tertiaryButton:pressed {{
                background: transparent; color: {theme.text}; }}
        """)
        self._update_icon(False)

    def _update_icon(self, active: bool) -> None:
        if self._icon_name:
            theme = theme_for(self._dark)
            size = self.iconSize()
            icon = lucide_icon(self._icon_name, theme.text if active else theme.diagnostics, size=size.width())
            if self._back_icon:
                pixmap = icon.pixmap(size).transformed(QTransform().rotate(180))
                icon = QIcon(pixmap)
            self.setIcon(icon)

    def enterEvent(self, event):
        self._update_icon(True)
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._update_icon(False)
        super().leaveEvent(event)
