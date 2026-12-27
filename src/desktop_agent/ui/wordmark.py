"""Render the Munshi wordmark consistently at the display's pixel density."""

from pathlib import Path

from PySide6.QtCore import QByteArray, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QIcon, QImage, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

_BRANDING = Path(__file__).resolve().parent.parent / "assets" / "branding"


def application_icon() -> QIcon:
    """Return the listening mascot for Munshi's windows and tray."""
    return QIcon(str(_BRANDING / "munshi-listening-icon.svg"))


def render_sidebar_wordmark(size: QSize, pixel_ratio: float, color: QColor) -> QPixmap:
    """Render the sidebar artwork using its exported canvas."""
    logo_size = QSize(round(size.width() * 0.765), round(size.height() * 0.765))
    return _render_wordmark(
        logo_size, pixel_ratio, color, "Munshi_Soria_star.svg", tint=True
    )


def render_wordmark(size: QSize, pixel_ratio: float, color: QColor) -> QPixmap:
    """Render the current theme-aware wordmark at the requested size."""
    return _render_wordmark(size, pixel_ratio, color, "Munshi_Reddit_Sans_Condensed_star.svg", tint=True)


def _render_wordmark(
    size: QSize, pixel_ratio: float, color: QColor, filename: str, view_box: QRectF | None = None, *, tint: bool = False
) -> QPixmap:
    """Render SVG fills at the display's pixel density."""
    pixel_ratio = max(1.0, pixel_ratio)
    target = QSize(round(size.width() * pixel_ratio), round(size.height() * pixel_ratio))
    image = QImage(target, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    svg = (_BRANDING / filename).read_bytes()
    # Figma exports a gray mask, which Qt renders as partial opacity.
    svg = svg.replace(b'fill="#D9D9D9"', b'fill="#FFFFFF"')
    renderer = QSvgRenderer(QByteArray(svg))
    if view_box is not None:
        renderer.setViewBox(view_box)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    if renderer.isValid():
        source_size = view_box.size().toSize() if view_box is not None else renderer.defaultSize()
        scaled = source_size.scaled(target, Qt.AspectRatioMode.KeepAspectRatio)
        renderer.render(
            painter,
            QRectF(0, (target.height() - scaled.height()) / 2, scaled.width(), scaled.height()),
        )
    if tint:
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceIn)
        painter.fillRect(image.rect(), color)
    painter.end()
    pixmap = QPixmap.fromImage(image)
    pixmap.setDevicePixelRatio(pixel_ratio)
    return pixmap
