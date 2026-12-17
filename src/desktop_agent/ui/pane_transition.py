"""Shared snapshot motion for navigating between panes."""

from PySide6.QtCore import QRectF


def paint_pane_frames(painter, main, settings, main_rect, settings_rect, progress, *, opening):
    """Scale the parent pane and slide the child pane while crossfading."""
    scale = 1.0 - 0.05 * (progress if opening else 1.0 - progress)
    slide = 16 * (1.0 - progress if opening else progress)
    scaled = QRectF(0, 0, main_rect.width() * scale, main_rect.height() * scale)
    scaled.moveCenter(main_rect.center())
    painter.save()
    painter.setOpacity(1.0 - progress if opening else progress)
    painter.drawPixmap(scaled, main, QRectF(main.rect()))
    painter.setOpacity(progress if opening else 1.0 - progress)
    painter.drawPixmap(settings_rect.translated(slide, 0), settings, QRectF(settings.rect()))
    painter.restore()
