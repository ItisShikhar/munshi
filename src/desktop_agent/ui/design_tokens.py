"""Shared logical-pixel metrics for Munshi's reusable UI patterns.

Colors live in theme.py. Reusable component appearance and layout values are
grouped here, including values unique to a component. Values are unscaled;
existing UI zoom is applied by the consuming widgets.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class Spacing:
    micro: int = 2
    related: int = 4
    icon_gap: int = 6
    medium: int = 12
    compact: int = 8
    standard: int = 16
    settings_section: int = 48
    settings_page_horizontal: int = 32
    settings_page_vertical: int = 26
    sidebar_horizontal: int = 10
    sidebar_top: int = 22
    sidebar_bottom: int = 12
    sidebar_item_gap: int = 8
    message_horizontal: int = 8
    message_vertical: int = 16
    message_gap: int = 12
    activity_row_gap: int = 4
    activity_text_vertical: int = 2
    composer_horizontal: int = 8
    composer_top: int = 10
    composer_bottom: int = 8
    control_horizontal: int = 12
    control_vertical: int = 8
    settings_button_horizontal: int = 11
    settings_button_vertical: int = 5
    keycap_horizontal: int = 5
    keycap_vertical: int = 1
    input_horizontal: int = 9
    input_vertical: int = 6
    quick_input_idle_width: int = 233
    quick_input_width: int = 310
    quick_input_expanded_width: int = 356
    quick_input_wrap_headroom: int = 12
    quick_input_scroll_fade: int = 14
    quick_input_left_padding: int = 8
    quick_input_padding: int = 6
    quick_input_panel_inset: int = 10
    quick_input_panel_shadow: int = 8
    quick_input_panel_glow_height: int = 64
    quick_input_button: int = 28
    quick_input_spinner: int = 12
    quick_input_top_gutter: int = 12
    quick_input_side_gutter: int = 12
    quick_input_max_fling: int = 360
    quick_input_edge_rebound: int = 18
    quick_input_blur_radius: int = 14


@dataclass(frozen=True)
class Typography:
    body: int = 13
    keycap_family: str = "Consolas"
    keycap_size: int = 12
    supporting: int = 12
    metadata: int = 11
    section_heading: int = 14
    page_heading: int = 17
    title: int = 22
    medium: int = 500
    semibold: int = 600
    bold: int = 700
    dialog_heading: int = 20
    conversation_heading: int = 15
    tiny: int = 10


@dataclass(frozen=True)
class Corners:
    user_message: int = 20
    window: int = 9
    panel: int = 16
    squircle: int = 14
    sidebar_item: int = 18
    input: int = 5
    settings_button: int = 11
    spinbox: int = 8
    button: int = 9
    menu: int = 8
    menu_item: int = 5
    circular_button: int = 16
    toast: int = 10
    keycap: int = 4
    dropdown_item: int = 6


@dataclass(frozen=True)
class ControlSize:
    microphone_picker_row_height: int = 32
    microphone_picker_list_height: int = 220
    settings_dropdown_icon: int = 14
    compact_icon_padding: int = 5
    composer_button: int = 32
    composer_input_height: int = 60
    composer_waveform_height: int = 30
    switch_width: int = 40
    switch_height: int = 26
    delete_button: int = 36
    warmup_spinner: int = 14
    warmup_footer: int = 32
    sidebar_brand_width: int = 150
    sidebar_brand_height: int = 29
    response_brand_width: int = 162
    response_brand_height: int = 28
    action_button: int = 26
    user_message_max_width: int = 680
    microphone_meter_height: int = 24
    sidebar_default_width: int = 250
    activation_order_height: int = 168
    title_bar_height: int = 32
    title_bar_sidebar_width: int = 38
    title_bar_button_width: int = 44
    title_bar_button_inset: int = 8
    title_bar_icon_size: int = 15
    title_bar_maximize_icon_size: int = 13
    overflow_button: int = 30
    about_icon: int = 16
    reorder_item_height: int = 44
    approval_card_max_width: int = 640


@dataclass(frozen=True)
class PopoverMetrics:
    outer_padding: int = 2
    content_padding: int = 2
    item_horizontal: int = 8
    item_vertical: int = 4
    item_gap: int = 2
    radius: int = 14
    item_radius: int = 5
    model_row_vertical: int = 7
    model_controls_min_width: int = 258
    thinking_track_height: int = 24
    thinking_thumb_size: int = 28
    thinking_mark_size: int = 4


@dataclass(frozen=True)
class DialogMetrics:
    backdrop_blur_radius: int = 24
    backdrop_saturation: float = 1.2
    compact_border: int = 1
    compact_icon_gap: int = 10
    compact_header_right: int = 32
    compact_detail_indent: int = 29
    compact_editor_height: int = 120
    compact_width: int = 340
    compact_padding: int = 13
    compact_gap: int = 6
    compact_action_gap: int = 12
    compact_icon: int = 19
    compact_close_icon: int = 16
    compact_close_width: int = 40
    compact_close_height: int = 38
    compact_radius: int = 20
    compact_button_horizontal: int = 11
    compact_button_vertical: int = 7
    minimum_width: int = 480
    outer_padding: int = 24
    gap: int = 14
    panel_horizontal: int = 18
    panel_vertical: int = 14
    icon_gap: int = 12
    icon_size: int = 24
    button_horizontal: int = 18
    button_vertical: int = 9


@dataclass(frozen=True)
class ToastMetrics:
    horizontal_padding: int = 7
    vertical_padding: int = 5
    text_vertical_padding: int = 2
    background_opacity: int = 230


@dataclass(frozen=True)
class TooltipMetrics:
    max_text_width: int = 300
    horizontal_padding: int = 10
    vertical_padding: int = 6
    shadow_offset: int = 2


@dataclass(frozen=True)
class ScreenshotMetrics:
    width: int = 324
    height: int = 222
    card_padding: int = 6
    card_radius: int = 10
    header_height: int = 27
    stack_peek: int = 24
    max_stack_gutter: int = 144
    stack_scale_step: float = 0.9995
    shadow_offset_y: int = 2
    shadow_strokes: tuple[tuple[int, int], ...] = ((8, 10), (5, 16), (2, 24))
    navigation_button: int = 20
    navigation_icon: int = 12
    counter_font_size: int = 9


@dataclass(frozen=True)
class PointerTrailMetrics:
    lifetime_seconds: float = 0.42
    max_segments: int = 120
    layers: tuple[tuple[int, int], ...] = ((14, 22), (8, 55), (3, 210))


@dataclass(frozen=True)
class SettingsMetrics:
    sidebar_horizontal: int = 14
    sidebar_top: int = 20
    sidebar_bottom: int = 16
    group_item_gap: int = 2
    microphone_gap: int = 8
    key_action_gap: int = 10
    row_control_gap: int = 16
    dropdown_item_vertical: int = 4
    dropdown_item_horizontal: int = 10
    dropdown_vertical: int = 6
    dropdown_right: int = 27
    dropdown_left: int = 11
    dropdown_height: int = 18
    slider_track_height: int = 6
    slider_track_radius: int = 3
    slider_thumb_size: int = 16
    slider_thumb_radius: int = 9
    slider_focused_thumb_size: int = 14
    slider_thumb_margin: int = -6
    dropdown_popup_padding: int = 5
    model_popup_frame_allowance: int = 14


@dataclass(frozen=True)
class WindowMetrics:
    content_horizontal: int = 16
    content_vertical: int = 12
    content_gap: int = 12
    brand_gap: int = 6
    conversation_indent: int = 10
    conversation_chevron_size: int = 12
    conversation_chevron_gap: int = 6
    activity_chevron_gap: int = 1
    queue_horizontal: int = 8
    queue_top: int = 2
    queue_bottom: int = 16
    queue_row_height: int = 38
    shortcut_separator_gap: int = 3
    menu_item_vertical: int = 7
    menu_item_left: int = 12
    menu_item_right: int = 28
    title_bar_left_padding: int = 4
    queue_action_gap: int = 8
    menu_outer_padding: int = 5
    approval_row_vertical: int = 6
    approval_row_horizontal: int = 10
    diagnostics_radius: int = 7
    diagnostics_vertical: int = 6
    diagnostics_horizontal: int = 8
    about_outer: int = 28
    about_bottom: int = 24
    about_item_gap: int = 5
    activation_hint_gap: int = 6
    tooltip_left: int = 9
    tooltip_right: int = 6
    tooltip_vertical: int = 5
    tooltip_gap: int = 7
    empty_hint_vertical: int = 6
    empty_hint_horizontal: int = 8
    conversation_item_vertical: int = 1
    conversation_item_horizontal: int = 10
    nav_item_top: int = 7
    nav_item_bottom: int = 8
    queue_action_padding: int = 4
    approval_menu_padding: int = 4
    approval_heading_top: int = 4
    approval_heading_horizontal: int = 8
    approval_heading_bottom: int = 3
    message_text_vertical: int = 4
    message_text_horizontal: int = 2
    user_message_vertical: int = 12
    user_message_horizontal: int = 14
    user_message_wrap_allowance: int = 8
    menu_bar_vertical: int = 3
    menu_bar_horizontal: int = 12
    menu_separator_vertical: int = 5
    menu_separator_horizontal: int = 8
    approval_card_horizontal: int = 16
    approval_card_vertical: int = 14
    approval_card_gap: int = 10
    activity_row_min_height: int = 24
    activity_indent: int = 12
    activity_detail_max_height: int = 180
    activity_bottom: int = 0



@dataclass(frozen=True)
class PlanGraphMetrics:
    columns: int = 3
    node_width: int = 154
    node_horizontal_padding: int = 8
    node_vertical_padding: int = 6
    column_gap: int = 34
    row_gap: int = 20
    outer_padding: int = 10
    branch_lane_gap: int = 8
    arrow_size: int = 4
    arrow_stroke: float = 1.0
    node_radius: int = 9
    label_width: int = 170
    max_view_height: int = 300


PLAN_GRAPH = PlanGraphMetrics()
SPACING = Spacing()
TYPE = Typography()
CORNERS = Corners()
CONTROL_SIZE = ControlSize()
POPOVER = PopoverMetrics()

DIALOG = DialogMetrics()
TOAST = ToastMetrics()
TOOLTIP = TooltipMetrics()
SCREENSHOT = ScreenshotMetrics()
POINTER_TRAIL = PointerTrailMetrics()
SETTINGS = SettingsMetrics()
WINDOW = WindowMetrics()
