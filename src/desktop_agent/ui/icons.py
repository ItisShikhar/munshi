"""Shared rendering for bundled monochrome icons."""

from functools import lru_cache
from pathlib import Path

from PySide6.QtCore import QByteArray, QEasingCurve, QRectF, Qt, QVariantAnimation
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

from desktop_agent.domain.providers import model_company
from desktop_agent.ui.motion import reduce_motion

_ICON_DIR = Path(__file__).resolve().parent.parent / "assets" / "icons"
_GENERIC_MODEL_ICON = "cpu"
_ALIASES = {
    "arrow-elbow-down-right-light": "arrow-elbow-down-right",
    "code-fill": "code",
    "cursor-fill": "cursor",
    "dots-three-light": "dots-three",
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


class HoverIconAnimation(QVariantAnimation):
    """Play one short icon motion when a control is hovered."""

    def __init__(self, button):
        super().__init__(button)
        self.setDuration(300)
        self.setEasingCurve(QEasingCurve.Type.InOutSine)
        self.setKeyValues([(0.0, 0.0), (0.45, 1.0), (1.0, 0.0)])
        self.valueChanged.connect(lambda _: button.update())

    def play(self):
        if not reduce_motion():
            self.start()

    def reset(self):
        self.stop()
        self.setCurrentTime(0)


def model_icon_name(model_id: str, provider: str = "") -> str:
    company = model_company(model_id, provider)
    return (company.logo_icon if company else None) or _GENERIC_MODEL_ICON


@lru_cache(maxsize=512)
def _icon_svg(name: str, color: str, weight: str = "regular") -> bytes:
    """Load a bundled icon and apply the same color token to its fill or stroke."""
    if weight not in _WEIGHTS:
        raise ValueError(f"Unknown icon weight: {weight}")
    if not name or Path(name).name != name:
        raise ValueError("Icon name must be a plain asset name")
    asset_name = _ALIASES.get(name, name)
    collection = "model_companies" if asset_name.startswith("model-") else "lucide"
    path = _ICON_DIR / collection / f"{asset_name.replace('-', '_')}.svg"
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        if collection != "model_companies":
            raise
        return _icon_svg(_GENERIC_MODEL_ICON, color, weight)
    if name in {"stop-fill", "lightning-fill"}:
        data = data.replace(b'fill="none"', b'fill="currentColor"', 1)
    return data.replace(b"currentColor", color.encode("ascii"))


def lucide_renderer(name: str, color: str | QColor, weight: str = "regular", parent=None) -> QSvgRenderer:
    value = color.name() if isinstance(color, QColor) else color
    return QSvgRenderer(QByteArray(_icon_svg(name, value, weight)), parent)


def paint_lucide(painter: QPainter, name: str, color: str | QColor, rect: QRectF, *, weight: str = "regular") -> None:
    lucide_renderer(name, color, weight).render(painter, rect)


def lucide_icon(
    name: str, color: str | QColor, *, size: int = 36, weight: str = "regular",
    device_pixel_ratio: float = 1.0, y_offset: float = 0.0,
) -> QIcon:
    return _rasterized_icon(lucide_renderer(name, color, weight), size, device_pixel_ratio, y_offset)


def simple_icon(name: str, color: str, *, size: int, device_pixel_ratio: float = 1.0) -> QIcon:
    """Render a bundled Simple Icons logo in the active theme color."""
    data = (_ICON_DIR / "simple_icons" / f"{name}.svg").read_bytes()
    svg = data.replace(b"<svg ", f'<svg fill="{color}" '.encode("ascii"), 1)
    return _rasterized_icon(QSvgRenderer(QByteArray(svg)), size, device_pixel_ratio)


def _rasterized_icon(renderer, size, device_pixel_ratio, y_offset=0):
    pixels = max(1, round(size * device_pixel_ratio))
    pixmap = QPixmap(pixels, pixels)
    pixmap.setDevicePixelRatio(device_pixel_ratio)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    renderer.render(painter, QRectF(0, y_offset, size, size))
    painter.end()
    return QIcon(pixmap)
