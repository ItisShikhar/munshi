"""Static artwork shared by Setup and both update dialogs."""

from pathlib import Path

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QPainter, QPixmap
from PySide6.QtWidgets import QWidget

from desktop_agent.ui.design_tokens import DIALOG
from desktop_agent.ui.settings_controls import _continuous_rect


INSTALLER_ASSETS = Path(__file__).resolve().parents[1] / "assets" / "installer"
SETUP_WELCOME_ARTWORK = INSTALLER_ASSETS / "munshi_setup_welcome.png"


class SetupArtwork(QWidget):
    def __init__(self, height):
        super().__init__()
        self._image = QPixmap(str(SETUP_WELCOME_ARTWORK))
        self.setFixedHeight(height)

    def set_active(self, active):
        self.setVisible(active)

    def paintEvent(self, event):
        if self._image.isNull():
            return
        bounds = QRectF(self.rect())
        clip = bounds.adjusted(0, 0, 0, DIALOG.compact_radius)
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            painter.setClipPath(_continuous_rect(clip, DIALOG.compact_radius))
            size = self._image.size().scaled(self.size(), Qt.AspectRatioMode.KeepAspectRatioByExpanding)
            target = QRectF(0, 0, size.width(), size.height())
            target.moveCenter(bounds.center())
            painter.drawPixmap(target, self._image, QRectF(self._image.rect()))
