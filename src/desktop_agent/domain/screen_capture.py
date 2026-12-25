"""Supported targets for one user-triggered screen capture."""

from dataclasses import dataclass
from enum import StrEnum

from desktop_agent.domain.conditional_plan import ConditionalPlan
from desktop_agent.domain.desktop_action import (
    ActionRisk,
    ExecutionStrategy,
    LaunchReadinessQuestion,
)

MIN_VISUAL_TARGET_CONFIDENCE = 0.65


@dataclass(frozen=True, slots=True)
class OcrLine:
    text: str
    bounds: tuple[int, int, int, int]
    language: str


NativeOcrResult = tuple[tuple[OcrLine, ...], tuple[str, ...], tuple[str, ...], tuple[str, ...]]


class ScreenCaptureTarget(StrEnum):
    """Choose screen context automatically or force one bounded capture target."""

    CONTEXT_AWARE = "context_aware"
    ALL_DISPLAYS = "all_displays"
    PRIMARY_DISPLAY = "primary_display"
    FOREGROUND_WINDOW = "foreground_window"


@dataclass(frozen=True, slots=True)
class CapturedScreen:
    """One labeled, resized image included in a voice request."""

    label: str
    file_name: str
    image_bytes: bytes
    mime_type: str
    width: int
    height: int
    screen_bounds: tuple[int, int, int, int] | None = None
    capture_backend: str = "unknown"
    capture_fallback_reason: str = ""
    snapshot_id: str | None = None

    def map_normalized_center(self, box: tuple[int, int, int, int]) -> tuple[int, int]:
        """Map an image-relative box to its captured desktop rectangle."""
        if self.screen_bounds is None or self.width <= 0 or self.height <= 0:
            raise ValueError("Capture has no valid geometry")
        left, top, right, bottom = self.screen_bounds
        x1, y1, x2, y2 = box
        if right <= left or bottom <= top or not (0 <= x1 < x2 <= 1000 and 0 <= y1 < y2 <= 1000):
            raise ValueError("Invalid capture bounds or target box")
        return (
            min(right - 1, left + round((x1 + x2) * (right - left) / 2000)),
            min(bottom - 1, top + round((y1 + y2) * (bottom - top) / 2000)),
        )

    def map_normalized_rectangle(self, box: tuple[int, int, int, int]) -> tuple[int, int, int, int]:
        """Map an image-relative box to its desktop rectangle."""
        if self.screen_bounds is None or self.width <= 0 or self.height <= 0:
            raise ValueError("Capture has no valid geometry")
        left, top, right, bottom = self.screen_bounds
        x1, y1, x2, y2 = box
        if right <= left or bottom <= top or not (0 <= x1 < x2 <= 1000 and 0 <= y1 < y2 <= 1000):
            raise ValueError("Invalid capture bounds or target box")
        rectangle = (
            left + round(x1 * (right - left) / 1000),
            top + round(y1 * (bottom - top) / 1000),
            left + round(x2 * (right - left) / 1000),
            top + round(y2 * (bottom - top) / 1000),
        )
        if rectangle[0] >= rectangle[2] or rectangle[1] >= rectangle[3]:
            raise ValueError("Target box maps to an empty desktop rectangle")
        return rectangle


@dataclass(frozen=True, slots=True)
class VisualImageContext:
    current: tuple[CapturedScreen, ...]
    previous: tuple[CapturedScreen, ...] = ()
    instructions: str = ""


@dataclass(frozen=True, slots=True)
class VisualTargetProposal:
    """Model decision grounded in one display image, subject to local validation."""

    execution_strategy: ExecutionStrategy = ExecutionStrategy.VISUAL
    screen_index: int = 0
    box_1000: tuple[int, int, int, int] | None = None
    confidence: float = 0.0
    risk: ActionRisk = ActionRisk.UNKNOWN
    description: str = ""
    complete: bool = False
    message: str | None = None
    clarification_reason: str = "other"
    wait_for_interface: bool = False
    text_to_type: str | None = None
    click_then_type: str | None = None
    submit_after_typing: bool = False
    hover_before_action_seconds: float | None = None
    hover_then_keys: tuple[str, ...] | None = None
    hover_then_text: str | None = None
    search_query_to_submit: str | None = None
    target_kind: str = "other"
    needs_desktop_context: bool = False
    action_kind: str = "click"
    scroll_amount: str | None = None
    drag_destination_box_1000: tuple[int, int, int, int] | None = None
    drag_chain: tuple[tuple[int, int, int, int], ...] = ()
    drag_pacing: str = "hover_first"
    ui_state: str = ""
    expected_change: str = ""
    observed_outcome: str = "unverified"
    interface_change: str = "unknown"
    goal_status: str = "unknown"
    action_result: str = "unknown"
    target_matches_goal: str = "unknown"
    post_action_wait_seconds: float | None = None
    local_plan: ConditionalPlan | None = None
    window_action: tuple[str, str] | None = None
    window_arguments: dict[str, int | str] | None = None
    readiness_question: LaunchReadinessQuestion | None = None
    keyboard_keys: tuple[str, ...] | None = None
    keyboard_risk: ActionRisk = ActionRisk.UNKNOWN
    keyboard_description: str = ""
    keyboard_expected_change: str = ""
    additional_screens: tuple[CapturedScreen, ...] = ()
    additional_screen_window_ids: tuple[str | None, ...] = ()
    grounding_method: str = "visual_only"
    visual_only_reason: str | None = None
    screen_text_grounded: bool = False
    screen_icon_label: str | None = None
    screen_icon_label_source: str | None = None
    companion_message: str | None = None
    finish_after_hover: bool = False
