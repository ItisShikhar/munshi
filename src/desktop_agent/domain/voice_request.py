"""Data transfer values for one bounded voice-and-screen request."""

from dataclasses import dataclass
from typing import Literal

from desktop_agent.domain.audio_device import AudioInputDevice
from desktop_agent.domain.providers import Provider
from desktop_agent.domain.screen_answer import ScreenAnswerStyle
from desktop_agent.domain.screen_capture import CapturedScreen


@dataclass(frozen=True, slots=True)
class PointerWindowContext:
    point: tuple[int, int]
    identity: tuple[int, int]


@dataclass(frozen=True, slots=True)
class RequestTarget:
    foreground_identity: tuple[int, int] | None
    pointer_window: PointerWindowContext | None


@dataclass(frozen=True, slots=True)
class VoiceRequestProfile:
    """Non-secret settings captured at request preflight time."""

    model_id: str
    transcription_model: str
    provider: Provider = Provider.OPENROUTER
    transcription_provider: Provider | None = None
    audio_input_device: AudioInputDevice | None = None
    pointer_animation_enabled: bool = True
    use_native_cursor: bool = True
    screenshot_foreground_retry_count: int = 5
    foreground_identity: tuple[int, int] | None = None
    pointer_window: PointerWindowContext | None = None
    selected_region: tuple[int, int, int, int] | None = None
    selected_evidence: tuple[dict[str, object], tuple[CapturedScreen, ...]] | None = None


@dataclass(frozen=True, slots=True)
class VoiceAnswer:
    """Input text, answer, and diagnostics returned to the UI."""

    transcript: str
    answer: str
    diagnostics_directory: str | None = None
    visual_cursor_route: tuple[tuple[int, int], tuple[int, int]] | None = None
    input_mode: Literal["voice", "text"] = "voice"
    history_error: str | None = None
    failure_stage: str | None = None
    clarification_options: tuple[str, ...] = ()
    needs_clarification: bool = False
    screen_answer_style: ScreenAnswerStyle | None = None
