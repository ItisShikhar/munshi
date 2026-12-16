"""Shared sizing for navigation rows in the workspace and settings sidebars."""


def sidebar_item_height(font_metrics, zoom: float) -> int:
    """Fit the navigation icon and text with the same vertical padding."""
    return max(font_metrics.height(), round(18 * zoom)) + round(4 * zoom)
