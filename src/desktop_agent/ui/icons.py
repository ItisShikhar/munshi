"""Shared Phosphor icon loading and rendering."""

from functools import lru_cache
from pathlib import Path

from PySide6.QtCore import QByteArray, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

_ICON_DIR = Path(__file__).resolve().parent.parent / "assets" / "icons" / "phosphor"
_WEIGHTS = {"regular": "", "light": "-light", "bold": "-bold", "fill": "-fill"}


@lru_cache(maxsize=512)
def phosphor_svg(name: str, color: str, weight: str = "regular") -> bytes:
    """Load a colored icon, falling back to regular when a weight is unbundled."""
    if weight not in _WEIGHTS:
        raise ValueError(f"Unknown Phosphor weight: {weight}")
    if not name or Path(name).name != name:
        raise ValueError("Icon name must be a plain asset name")
    path = _ICON_DIR / f"{name}{_WEIGHTS[weight]}.svg"
    if not path.is_file() and weight != "regular":
        path = _ICON_DIR / f"{name}.svg"
    return path.read_bytes().replace(b"currentColor", color.encode("ascii"))


def phosphor_renderer(name: str, color: str | QColor, weight: str = "regular", parent=None) -> QSvgRenderer:
    value = color.name() if isinstance(color, QColor) else color
    return QSvgRenderer(QByteArray(phosphor_svg(name, value, weight)), parent)


def paint_phosphor(painter: QPainter, name: str, color: str | QColor, rect: QRectF, *, weight: str = "regular") -> None:
    phosphor_renderer(name, color, weight).render(painter, rect)


def phosphor_icon(name: str, color: str | QColor, *, size: int = 36, weight: str = "regular", device_pixel_ratio: float = 1.0) -> QIcon:
    pixels = max(1, round(size * device_pixel_ratio))
    pixmap = QPixmap(pixels, pixels)
    pixmap.setDevicePixelRatio(device_pixel_ratio)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    phosphor_renderer(name, color, weight).render(painter, QRectF(0, 0, size, size))
    painter.end()
    return QIcon(pixmap)
