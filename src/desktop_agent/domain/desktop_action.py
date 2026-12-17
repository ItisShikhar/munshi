"""Values used to inspect and safely target one foreground-window control."""

from dataclasses import dataclass
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from desktop_agent.domain.conditional_plan import ConditionalPlan
from desktop_agent.domain.internal_text import InternalEnglishText

MIN_SETTLE_WAIT_SECONDS = 1.0
DEFAULT_SETTLE_WAIT_SECONDS = 2.5
MAX_SETTLE_WAIT_SECONDS = 8.0


TEACHING_PROHIBITED_LOCAL_TOOLS = frozenset(
    {
        "activate_window",
        "control_media_session",
        "launch_application",
        "minimize_window",
        "move_window",
        "resize_window",
        "restore_window",
    }
)


class LaunchReadinessQuestion(BaseModel):
    """Planner inputs for the fixed English launch readiness question."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    target: InternalEnglishText = Field(
        max_length=120,
        description="Short English name of the control or area. Example: Navigation menu button.",
    )
    action: Literal["click", "select", "open", "press", "type", "focus", "scroll", "use"]


class RequestIntent(StrEnum):
    """The model's proposed route for one voice request."""

    GUIDE = "guide"
    CLICK = "click"
    CLARIFY = "clarify"


class ExecutionStrategy(StrEnum):
    """High-level local-first, visual, or clarification route for a decision."""

    HYBRID = "hybrid"
    VISUAL = "visual"
    CLARIFY = "clarify"


class VerificationArtifact(StrEnum):
    """Evidence the planner prefers for its final verification."""

    OCR_TEXT = "ocr_text"
    SCREENSHOT = "screenshot"
    EITHER = "either"


class ActionRisk(StrEnum):
    """Risk category proposed for a single click; local policy decides execution."""

    NAVIGATION = "navigation"
    DATA_CHANGE = "data_change"
    EXTERNAL_COMMIT = "external_commit"
    MEDIA_PLAYBACK = "media_playback"
    UNKNOWN = "unknown"


class TextEditMode(StrEnum):
    """How Munshi applies requested text to an already focused field."""

    UPDATE = "update"
    APPEND = "append"
    PREPEND = "prepend"
    REPLACE_SELECTION = "replace_selection"


@dataclass(frozen=True, slots=True)
class RequestPlan:
    """A model-selected route, never an executable OS command."""

    intent: RequestIntent
    execution_strategy: ExecutionStrategy = ExecutionStrategy.VISUAL
    target_description: str | None = None
    message: str | None = None
    success_message: str | None = None
    environment_context: str = ""
    application_reference: str | None = None
    launch_app_if_missing: bool = False
    teaching_mode: bool = False
    allow_media_playback: bool = False
    needs_desktop: bool = False
    local_plan: ConditionalPlan | None = None
    playback_is_complete_goal: bool = False
    effective_request: str | None = None
    prepared_text: str | None = None
    text_edit_mode: TextEditMode = TextEditMode.UPDATE
    verification_artifact: VerificationArtifact = VerificationArtifact.SCREENSHOT
    readiness_question: LaunchReadinessQuestion | None = None
    original_request: str | None = None
    clarification_options: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ActionProposal:
    """One model-proposed target ID and its declared action risk."""

    target_id: str | None = None
    risk: ActionRisk = ActionRisk.UNKNOWN
    message: str | None = None
    complete: bool = False
    visual_fallback: bool = False
    text_to_type: str | None = None
    text_edit_mode: TextEditMode = TextEditMode.UPDATE


@dataclass(frozen=True, slots=True)
class ControlTarget:
    """A short-lived UI Automation control candidate."""

    target_id: str
    name: str
    control_type: str
    automation_id: str
    enabled: bool
    rectangle: tuple[int, int, int, int]
    focused: bool = False
    current_value: str | None = None
    process_id: int | None = None
    companion_message: str | None = None


@dataclass(frozen=True, slots=True)
class WindowObservation:
    """A bounded snapshot of one foreground or supported system window."""

    handle: int
    process_id: int
    title: str
    rectangle: tuple[int, int, int, int]
    controls: tuple[ControlTarget, ...]
    scope: str = "foreground"


@dataclass(frozen=True, slots=True)
class WindowActivation:
    """Identity of a request-matched app window brought to the foreground."""

    identity: tuple[int, int]
    candidate_count: int
    launched: bool = False
    launch_method: str | None = None
    activated: bool = True


@dataclass(frozen=True, slots=True)
class DesktopObservation:
    """Fresh, bounded controls from the active app and supported system UI."""

    foreground_identity: tuple[int, int]
    windows: tuple[WindowObservation, ...]
