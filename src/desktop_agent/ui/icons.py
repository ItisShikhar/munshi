"""Shared Lucide icon loading and rendering."""

from functools import lru_cache
from pathlib import Path

from PySide6.QtCore import QByteArray, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

_ICON_DIR = Path(__file__).resolve().parent.parent / "assets" / "icons" / "lucide"
_ALIASES = {
    "arrow-elbow-down-right-light": "arrow-elbow-down-right",
    "code-fill": "code",
    "cursor-fill": "cursor",
    "dots-three-light": "dots-three",
    "dots-six-vertical": "grip",
    "heartbeat-fill": "heartbeat",
    "lightning-fill": "lightning",
    "list-plus-light": "list-plus",
    "microphone-fill": "microphone",
    "microphone-light": "microphone",
    "monitor-fill": "monitor",
    "pencil-simple-light": "pencil-simple",
    "play-circle-fill": "play-circle",
    "shield-check-fill": "shield-check",
    "sliders-horizontal-fill": "sliders-horizontal",
    "stack-fill": "stack",
    "trash-light": "trash",
}
_WEIGHTS = {"regular", "light", "bold", "fill"}


@lru_cache(maxsize=512)
def lucide_svg(name: str, color: str, weight: str = "regular") -> bytes:
    """Load a bundled Lucide icon with a requested stroke color."""
    if weight not in _WEIGHTS:
        raise ValueError(f"Unknown icon weight: {weight}")
    if not name or Path(name).name != name:
        raise ValueError("Icon name must be a plain asset name")
    asset_name = _ALIASES.get(name, name)
    path = _ICON_DIR / f"{asset_name}.svg"
    data = path.read_bytes()
    if name in {"stop-fill", "lightning-fill"}:
        data = data.replace(b'fill="none"', b'fill="currentColor"', 1)
    return data.replace(b"currentColor", color.encode("ascii"))


def lucide_renderer(name: str, color: str | QColor, weight: str = "regular", parent=None) -> QSvgRenderer:
    value = color.name() if isinstance(color, QColor) else color
    return QSvgRenderer(QByteArray(lucide_svg(name, value, weight)), parent)


def paint_lucide(painter: QPainter, name: str, color: str | QColor, rect: QRectF, *, weight: str = "regular") -> None:
    lucide_renderer(name, color, weight).render(painter, rect)


def lucide_icon(name: str, color: str | QColor, *, size: int = 36, weight: str = "regular", device_pixel_ratio: float = 1.0) -> QIcon:
    pixels = max(1, round(size * device_pixel_ratio))
    pixmap = QPixmap(pixels, pixels)
    pixmap.setDevicePixelRatio(device_pixel_ratio)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    lucide_renderer(name, color, weight).render(painter, QRectF(0, 0, size, size))
    painter.end()
    return QIcon(pixmap)
