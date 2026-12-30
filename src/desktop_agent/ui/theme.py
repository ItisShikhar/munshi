"""Single source of color tokens for Munshi's light and dark interface."""

from dataclasses import dataclass
from types import MappingProxyType
import re

BRAND_BLUE = "#0100ff"
BRAND_BLUE_HOVER = "#3332ff"
WHITE = "#ffffff"
BLACK = "#000000"
NAV_OVERLAY_ALPHA = {"dark": (16, 24), "light": (12, 22)}
ACRYLIC_PANEL_RGBA = {"dark": (17, 16, 15, 234), "light": (238, 235, 231, 225)}
ACRYLIC_SURFACE_ALPHA = 204
ACRYLIC_TINT_ALPHA = ACRYLIC_SURFACE_ALPHA
WELCOME_TOUR_ACRYLIC_ALPHA = 217
QUICK_INPUT_SURFACE_ALPHA = 128
QUICK_INPUT_PANEL_SHADOW_ALPHA = 46

@dataclass(frozen=True)
class Theme:
    sidebar: str
    panel: str
    window_border: str
    panel_border: str
    field: str
    text: str
    muted: str
    hover: str
    sidebar_text: str
    sidebar_selected: str
    diagnostics: str
    microphone_hover: str
    composer: str
    composer_border: str
    switch_off: str
    switch_off_hover: str
    switch_focus: str
    dropdown_selected: str
    dropdown_hover: str

DARK = Theme(
    "#1f1c1c", "#181717", "#393634", "#302d2b", "#2c2a29", "#ededed",
    "#a5a5a5", "#34312f", "#c8c5c3", "#f1f0ee", "#8f8d8b", "#4b4948",
    "#353434", "#444241", "#505050", "#616161", "#aaaaaa", "#444444", "#353535",
)
LIGHT = Theme(
    "#f0eeeb", "#ffffff", "#dedbd8", "#e9e7e5", "#f5f4f2", "#202020",
    "#666666", "#e6e3df", "#55514f", "#202020", "#73716f", "#d6d3d0",
    "#f4f3f1", "#d6d3d0", "#505050", "#616161", "#aaaaaa", "#dedede", "#eaeaea",
)

# Settings controls use a few additional tones. Each token names its role and
# records both themes, so widget styles never need to guess a light-mode value.
SETTINGS_COLORS = MappingProxyType({
    "nav_text": ("#c8c5c3", "#55514f"),
    "nav_selected": ("#f1f0ee", "#202020"),
    "muted": ("#a0a0a0", "#666666"),
    "text": ("#d7d7d7", "#292929"),
    "heading": ("#dedede", "#202020"),
    "text_selected": ("#e0e0e0", "#202020"),
    "divider": ("#3c3734", "#d8d1ca"),
    "secondary": ("#b5b5b5", "#626262"),
    "error": ("#ffb4ab", "#b42318"),
    "popup": ("#282828", "#ffffff"),
    "popup_selected": ("#444444", "#e8e8e8"),
    "disabled_text": ("#939393", "#777777"),
    "spin_field": ("#242322", "#faf9f8"),
    "field": ("#2d2d2d", "#f4f4f4"),
    "field_border": ("#454545", "#b8b8b8"),
    "pressed": ("#414141", "#b0b0b0"),
    "border": ("#494949", "#b5b5b5"),
    "hover_border": ("#5c5c5c", "#888888"),
    "hover": ("#353535", "#dedede"),
    "disabled": ("#8d8d8d", "#888888"),
    "disabled_border": ("#373737", "#cccccc"),
    "focus": ("#999999", "#777777"),
    "slider_outline": (BRAND_BLUE, BRAND_BLUE),
    "white": ("#ffffff", "#ffffff"),
    "nav_hover": ("rgba(255, 255, 255, 16)", "rgba(0, 0, 0, 12)"),
    "nav_selected_bg": ("rgba(255, 255, 255, 24)", "rgba(0, 0, 0, 22)"),
    "selection_text": ("white", "#202020"),
})


# Feature surfaces and states that intentionally differ from the main canvas.
FEATURE_COLORS = MappingProxyType({
    "dialog_surface": ("#d1262525", "#d9f7f6f4"),
    "dialog_border": ("#2effffff", "#29000000"),
    "dialog_text": ("#ededed", "#222222"),
    "dialog_muted": ("#aaa8a5", "#666666"),
    "dialog_footnote": ("#949290", "#707070"),
    "dialog_document_link": ("#a8c7ff", "#194bc1"),
    "onboarding_settings_button": ("#4b4a49", "#d4d2cf"),
    "onboarding_settings_button_hover": ("#5a5958", "#c5c3bf"),
    "dialog_button": ("#3a3939", "#e4e3e1"),
    "dialog_button_hover": ("#505050", "#d2d1ce"),
    "dialog_action_background": (BRAND_BLUE, BRAND_BLUE),
    "dialog_action_hover": (BRAND_BLUE_HOVER, BRAND_BLUE_HOVER),
    "dialog_action_text": (WHITE, WHITE),
    "brand_button_disabled_background": ("#3b3939", "#e5e3e0"),
    "brand_button_disabled_text": ("#a09d9a", "#73716f"),
    "thinking_fill": ("#0285ff", "#0285ff"),
    "thinking_track": ("#444343", "#dedbd8"),
    "thinking_mark_filled": ("#4eaaff", "#a3d3ff"),
    "thinking_mark_unfilled": ("#737171", "#898685"),
    "modal_background": ("#272525", "#faf9f7"),
    "modal_panel": ("#343333", "#efeeec"),
    "modal_text": ("#f4f4f4", "#202020"),
    "modal_muted": ("#b0aeac", "#606060"),
    "modal_border": ("#474545", "#d5d3d1"),
    "modal_button_hover": ("#494745", "#dedbd8"),
    "modal_hover_border": ("#a49d99", "#a49d99"),
    "approval_menu_border": ("#494745", "#d7d5d2"),
    "approval_card": ("#262524", "#efeeec"),
    "queue_surface": ("#2e2d2c", "#e7e6e4"),
    "quick_input_focus_border": ("#615e5c", "#e6e2de"),
    "quick_input_focus_tint": ("#22ffffff", "#46ffffff"),
    "quick_input_selection": ("#345f98", "#bdd7ff"),
    "quick_input_key_field": ("rgba(0, 0, 0, 48)", "rgba(255, 255, 255, 72)"),
    "quick_input_lip_glow": ("#288c8cff", "#16615de0"),
    "metadata": ("#9d9b99", "#73716e"),
    "shortcut": ("#999693", "#777470"),
    "shortcut_separator": ("#706e6b", "#aaa7a4"),
    "user_message": ("#1b3d70", "#dfeafb"),
    "user_message_text": ("#ffffff", "#202020"),
    "danger": ("#ef6b6b", "#ef6b6b"),
    "close_hover": ("#c42b1c", "#c42b1c"),
    "approval_button": ("#326dc5", "#326dc5"),
    "approval_button_hover": ("#4380d8", "#4380d8"),
    "warning": ("#ff7b24", "#ff7b24"),
    "link": ("#d1d1d1", "#404040"),
    "link_icon_hover_background": (WHITE, "#303030"),
    "link_icon_hover_foreground": ("#303030", WHITE),
    "reorder_selected": ("#3c3c3c", "#e0e0e0"),
    "reorder_hover": ("#353535", "#eaeaea"),
    "reorder_text": ("#eeeeee", "#202020"),
    "reorder_icon": ("#aaaaaa", "#777777"),
    "dropdown_text": ("#ededed", "#202020"),
    "dropdown_muted": ("#ababab", "#777777"),
    "dropdown_chevron": ("#c4c4c4", "#555555"),
    "dropdown_chevron_disabled": ("#787878", "#787878"),
    "waveform": ("#a7a5a4", "#696765"),
    "tooltip_background": ("#292828", "#f6f5f3"),
    "tooltip_border": ("#41403f", "#d4d1cd"),
    "tooltip_text": ("#f2f2f2", "#222222"),
    "reorder_indicator": ("#eeeeee", "#555555"),
    "delete_key": ("#e05a5a", "#e05a5a"),
    "screenshot_card": ("#302f2e", "#ecebea"),
    "screenshot_caption": ("#bbb9b6", "#666461"),
    "screenshot_background": ("#151515", "#dedddc"),
    "screenshot_indicator": ("#c1bfbd", "#c1bfbd"),
    "meter_active": ("#e0e0e0", "#4c4c4c"),
    "meter_inactive": ("#454545", "#d6d6d6"),
    "keycap_background": ("#f6f8fa", "#343638"),
    "keycap_text": ("#505962", "#eeeff0"),
    "keycap_border": ("#c4cbd1", "#767b80"),
    "keycap_bottom": ("#8c959f", "#a3a8ad"),
    "toast_background": ("#18181c", "#18181c"),
    "mascot_sad_shade": ("#2c3050", "#2c3050"),
    "pointer_trail": ("#5c9dff", "#5c9dff"),
})


def feature_color(name: str, dark: bool) -> str:
    return FEATURE_COLORS[name][0 if dark else 1]


def theme_for(dark: bool) -> Theme:
    return DARK if dark else LIGHT


def settings_color(name: str, dark: bool) -> str:
    return SETTINGS_COLORS[name][0 if dark else 1]


def render_settings_colors(template: str, dark: bool) -> str:
    """Resolve named tokens in the settings QSS for the selected theme."""
    return re.sub(r"@([a-z_]+)@", lambda match: settings_color(match.group(1), dark), template)


def settings_palette(dark: bool) -> dict[str, str]:
    """Qt palette roles shared by settings and its child controls."""
    return {
        "Window": "#202020" if dark else "#fafafa",
        "WindowText": "#ededed" if dark else "#202020",
        "Base": "#2d2d2d" if dark else "#ffffff",
        "AlternateBase": "#353535" if dark else "#f0f0f0",
        "Text": "#ededed" if dark else "#202020",
        "Button": "#303030" if dark else "#eeeeee",
        "ButtonText": "#ededed" if dark else "#202020",
        "Highlight": "#555555" if dark else "#d3d3d3",
        "HighlightedText": "#ffffff" if dark else "#202020",
    }
