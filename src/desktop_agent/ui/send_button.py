from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QPushButton

from desktop_agent.ui.icons import lucide_icon
from desktop_agent.ui.theme import BRAND_BLUE, WHITE, feature_color, theme_for


class SendButton(QPushButton):
    """Paint the hoverable send button or the standard stop control."""

    def __init__(self, *, transparent_idle: bool = False):
        super().__init__()
        self._transparent_idle = transparent_idle
        self._hovered = False
        self._arrow_icons = {}
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)
        self.setMouseTracking(True)

    def enterEvent(self, event):
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def hideEvent(self, event):
        self._hovered = False
        super().hideEvent(event)

    def paintEvent(self, event):
        if self.objectName() == "stopRequestButton":
            super().paintEvent(event)
            return
        dark = not bool(self.window().property("lightAppearance"))
        if not self.isEnabled():
            color = feature_color("brand_button_disabled_text", dark)
            fill = None if self._transparent_idle else feature_color("brand_button_disabled_background", dark)
        elif self._hovered:
            color, fill = WHITE, BRAND_BLUE
        elif self._transparent_idle:
            color, fill = theme_for(dark).text, None
        else:
            color, fill = BRAND_BLUE, WHITE
        if color not in self._arrow_icons:
            self._arrow_icons[color] = lucide_icon("arrow-up", color)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if fill is not None:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(fill))
            painter.drawEllipse(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5))
        size = self.iconSize()
        self._arrow_icons[color].paint(
            painter, (self.width() - size.width()) // 2, (self.height() - size.height()) // 2,
            size.width(), size.height(),
        )
        painter.end()
