"""Compatibility helpers for the shared interface theme."""

from desktop_agent.ui.theme import theme_for


def workspace_surfaces(dark: bool) -> tuple[str, str, str]:
    theme = theme_for(dark)
    return theme.sidebar, theme.panel, theme.window_border


def panel_border_color(dark: bool) -> str:
    return theme_for(dark).panel_border
