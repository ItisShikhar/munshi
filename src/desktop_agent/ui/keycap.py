"""Shared visual style for keyboard and mouse-action keycaps."""

from desktop_agent.ui.design_tokens import CORNERS, SPACING, TYPE
from desktop_agent.ui.theme import feature_color


def keycap_style(selector: str, *, dark: bool, force_light: bool = False) -> str:
    """Return themed QSS with a subtle raised bottom edge and monospace type."""
    theme = dark or force_light
    return (
        f"{selector} {{ background: {feature_color('keycap_background', theme)}; "
        f"color: {feature_color('keycap_text', theme)}; "
        f"border: 1px solid {feature_color('keycap_border', theme)}; "
        f"border-bottom: 2px solid {feature_color('keycap_bottom', theme)}; "
        f"border-radius: {CORNERS.keycap}px; "
        f"padding: {SPACING.keycap_vertical}px {SPACING.keycap_horizontal}px; "
        f"font-family: \"{TYPE.keycap_family}\"; font-size: {TYPE.keycap_size}px; "
        f"font-weight: {TYPE.semibold}; }}"
    )
