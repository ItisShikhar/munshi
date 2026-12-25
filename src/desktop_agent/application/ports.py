"""Interfaces used by application services to reach infrastructure."""

from collections.abc import Callable
from pathlib import Path
from typing import Protocol

from desktop_agent.application.ocr_context import OcrTargetAmbiguity
from desktop_agent.application.screen_text import ScreenTextMap
from desktop_agent.domain.application_selection import ApplicationSelection
from desktop_agent.domain.audio_device import AudioInputDevice
from desktop_agent.domain.desktop_action import (
    ControlTarget,
    DesktopObservation,
    RequestPlan,
    TextEditMode,
    VerificationArtifact,
    WindowActivation,
    WindowObservation,
)
from desktop_agent.domain.providers import Provider
from desktop_agent.domain.screen_capture import (
    CapturedScreen,
    NativeOcrResult,
    VisualImageContext,
    VisualTargetProposal,
)
from desktop_agent.domain.settings import AppSettings
from desktop_agent.domain.voice_request import PointerWindowContext


class SettingsRepository(Protocol):
    """Persistence interface for non-secret application preferences."""

    def load(self) -> AppSettings: ...

    def save(self, settings: AppSettings) -> None: ...


class SecretStore(Protocol):
    """Secure storage interface for provider keys."""

    def get(self, provider: Provider) -> str | None: ...

    def set(self, provider: Provider, secret: str) -> None: ...

    def delete(self, provider: Provider) -> None: ...


class ModelConnectionTester(Protocol):
    """Provider adapter used only for an explicit, content-free connection check."""

    def check(self, provider: Provider, model_id: str, api_key: str) -> None: ...


class AudioInputDeviceCatalog(Protocol):
    """Platform adapter that lists available microphone inputs."""

    def list_input_devices(self) -> tuple[AudioInputDevice, ...]: ...


class VoiceRequestDiagnostics(Protocol):
    """Store explicitly requested local voice-request diagnostics."""

    def begin_request(self) -> str: ...

    def record_event(self, request_id: str, event: str, **details: object) -> None: ...

    def record_usage(
        self,
        request_id: str,
        stage: str,
        model_id: str,
        usage: dict,
        provider: str = "openrouter",
    ) -> None: ...

    def save_decision_exchange(
        self,
        request_id: str,
        stage: str,
        request_payload: dict[str, object],
        response_payload: object | None,
        *,
        error: dict[str, object] | None = None,
    ) -> Path: ...

    def usage_totals(self) -> dict[str, int]: ...

    def save_transcript(self, request_id: str, transcript: str) -> Path | None: ...

    def queue_audio_recording(self, request_id: str, audio_wav: bytes) -> bool: ...

    def save_answer(self, request_id: str, answer: str) -> Path | None: ...

    def save_image(
        self,
        request_id: str,
        image_bytes: bytes,
        mime_type: str,
        file_name: str,
        width: int,
        height: int,
        *,
        local_diagnostic: bool = False,
        activity_label: str | None = None,
        activity_process_id: int | None = None,
    ) -> Path: ...

    def request_directory(self, request_id: str) -> Path | None: ...


class SpeechTranscriber(Protocol):
    """Convert one bounded audio request into text."""

    def transcribe(self, audio_wav: bytes, api_key: str, model_id: str) -> str: ...


class DesktopActionHandler(Protocol):
    """Plan, resolve named apps, and execute one bounded action for LangGraph."""

    def capture_foreground_identity(self) -> tuple[int, int] | None: ...

    def capture_pointer_window(self) -> PointerWindowContext | None: ...

    def plan_request(
        self,
        transcript: str,
        api_key: str,
        model_id: str,
        *,
        pointer_window: PointerWindowContext | None = None,
    ) -> RequestPlan | None: ...

    def resolve_application(
        self,
        transcript: str,
        plan: RequestPlan,
        api_key: str,
        model_id: str,
    ) -> RequestPlan: ...

    def handle_desktop_request(
        self,
        transcript: str,
        plan: RequestPlan,
        api_key: str,
        model_id: str,
        request_id: str,
        *,
        expected_foreground_identity: tuple[int, int] | None,
        pointer_animation_enabled: bool,
        use_native_cursor: bool,
        screenshot_foreground_retry_count: int = 5,
    ) -> tuple[str, tuple[tuple[int, int], tuple[int, int]] | None]: ...


class ApplicationSelector(Protocol):
    """Select an application name from trusted local catalog entries."""

    def select_application(
        self,
        transcript: str,
        requested_application: str,
        application_names: tuple[str, ...],
        api_key: str,
        catalog_status: str,
    ) -> ApplicationSelection: ...


class DesktopUIAutomation(Protocol):
    """Read a bounded action context from the foreground app and supported system UI."""

    def foreground_identity(self) -> tuple[int, int]: ...

    def window_bounds(
        self,
        expected_identity: tuple[int, int],
    ) -> tuple[int, int, int, int]: ...

    def window_bounds_for_identity(
        self,
        identity: tuple[int, int],
    ) -> tuple[int, int, int, int]: ...

    def window_identities_at_screen_point(
        self,
        point: tuple[int, int],
    ) -> tuple[tuple[int, int], ...]: ...

    def uia_element_belongs_to_window_at_point(
        self,
        point: tuple[int, int],
        identity: tuple[int, int],
        element_process_id: int,
    ) -> bool: ...

    def focused_text_control(self, identity: tuple[int, int]) -> dict[str, object] | None: ...

    def window_title_for_identity(self, identity: tuple[int, int]) -> str: ...

    def caption_point_is_safe(
        self,
        identity: tuple[int, int],
        point: tuple[int, int],
    ) -> bool: ...

    def observe_foreground(self) -> WindowObservation: ...

    def observe_system_controls(self) -> WindowObservation: ...

    def observe_start_menu(
        self,
        identity: tuple[int, int] | None = None,
    ) -> WindowObservation | None: ...

    def visible_surface_identities(
        self,
        anchor: tuple[int, int] | None = None,
    ) -> tuple[tuple[int, int], ...]: ...

    def surface_owns_point(
        self,
        identity: tuple[int, int],
        point: tuple[int, int],
    ) -> bool: ...

    def surface_owner_identity(self, identity: tuple[int, int]) -> tuple[int, int] | None: ...

    def keyboard_surface_identity(self) -> tuple[int, int] | None: ...

    def focused_surface_edit(self, identity: tuple[int, int]) -> dict[str, object] | None: ...

    def observe_action_context(
        self,
        target_identity: tuple[int, int] | None = None,
    ) -> DesktopObservation: ...

    def target_at_point(self, target_id: str, point: tuple[int, int]) -> bool: ...

    def hit_test_at_point(self, point: tuple[int, int]) -> tuple[dict[str, object], ...]: ...

    def element_at_point(self, point: tuple[int, int]) -> dict[str, object]: ...

    def validate_cached_target(
        self,
        target_id: str,
        expected_foreground_identity: tuple[int, int],
    ) -> str | None: ...

    def invoke_target(
        self,
        target_id: str,
        expected_foreground_identity: tuple[int, int],
    ) -> None: ...


class DesktopActionPlanner(Protocol):
    """Use typed LLM tool choices to route requests and propose UIA target IDs."""

    def plan_request(
        self,
        transcript: str,
        api_key: str,
        model_id: str,
        environment_context: str,
        *,
        initial_screens: tuple[CapturedScreen, ...] = (),
    ) -> RequestPlan | None: ...

    def verify_ocr_text(
        self,
        transcript: str,
        goal: str,
        application: str | None,
        evidence: dict[str, object],
        api_key: str,
    ) -> str | None: ...

    def propose_visual_target(
        self,
        transcript: str,
        goal: str,
        completed_steps: tuple[str, ...],
        screens: tuple[CapturedScreen, ...],
        api_key: str,
        model_id: str,
        environment_context: str,
        *,
        allow_completion: bool = False,
        allow_text_input: bool = False,
        require_text_entry: bool = False,
        hovered_target: bool = False,
        allow_search_submit: bool = False,
        allow_local_sequences: bool = True,
        teaching_mode: bool = False,
        previous_action_screens: tuple[CapturedScreen, ...] = (),
        ocr_window_id: str | None = None,
        verification_artifact: VerificationArtifact = VerificationArtifact.SCREENSHOT,
        screen_text: ScreenTextMap | None = None,
        require_pixel_verification: bool = False,
        prepare_images: Callable[[], VisualImageContext] | None = None,
        ocr_ambiguity: OcrTargetAmbiguity | None = None,
    ) -> VisualTargetProposal | None: ...


class DesktopScreenCapture(Protocol):
    """Capture display context for visual target grounding."""

    def launch_readiness_blocker(self, handle: int) -> str | None: ...

    def capture_window(self, handle: int) -> CapturedScreen: ...

    def window_capture_bounds(self, handle: int) -> tuple[int, int, int, int]: ...

    def recognize_native_image(self, image, languages: tuple[str, ...] = ()) -> NativeOcrResult: ...

    def capture_window_region(
        self,
        bounds: tuple[int, int, int, int],
        *,
        timing_callback: Callable[[str, int], None] | None = None,
    ) -> CapturedScreen: ...

    def capture_displays(
        self,
        *,
        timing_callback: Callable[[str, int], None] | None = None,
    ) -> tuple[CapturedScreen, ...]: ...

    def display_bounds(self) -> tuple[tuple[int, int, int, int], ...]: ...


class DesktopWindowManager(Protocol):
    """Activate or launch a named app through visible OS windows and shortcuts."""

    def process_status(self, process_id: int) -> str: ...

    def window_dpi(self, identity: tuple[int, int]) -> int: ...

    def minimize_own_window(self, identity: tuple[int, int]) -> None: ...

    def show_desktop(self) -> tuple[tuple[int, int], ...]: ...

    def is_desktop_window(self, identity: tuple[int, int]) -> bool: ...

    def minimize_window_covering_point(self, point: tuple[int, int]) -> tuple[int, int] | None: ...

    def restore_desktop_windows(self, identities: tuple[tuple[int, int], ...]) -> None: ...

    def set_window_bounds(
        self,
        identity: tuple[int, int],
        expected_bounds: tuple[int, int, int, int],
        new_bounds: tuple[int, int, int, int],
    ) -> tuple[int, int, int, int]: ...

    def application_context(self, *, wait_for_initial: bool = False) -> dict[str, object]: ...

    def wait_for_application_catalog(self, cancel_requested=None) -> bool: ...

    def running_window_context(self) -> list[dict[str, object]]: ...

    def find_referenced_window(
        self,
        application_reference: str,
    ) -> WindowActivation | None: ...

    def activate_window(
        self,
        identity: tuple[int, int],
    ) -> WindowActivation | None: ...

    def activate_referenced_window(
        self,
        application_reference: str,
    ) -> WindowActivation | None: ...

    def launch_application(
        self,
        application_reference: str,
    ) -> WindowActivation | None: ...


class DesktopPointerInput(Protocol):
    """Move the real pointer and dispatch validated pointer actions."""

    def position(self) -> tuple[int, int]: ...

    def move_to_and_click(
        self,
        target: ControlTarget,
        *,
        animate: bool,
        validate_before_click: Callable[[], None],
        click_count: int = 1,
        on_hover: Callable[[], None] | None = None,
        restore_after_action: bool = False,
        timing_callback: Callable[[str, int, bool], None] | None = None,
        dispatch_snapshot_callback: Callable[[str, tuple[int, int], int | None], None]
        | None = None,
    ) -> tuple[int, int]: ...

    def move_to_and_scroll(
        self,
        target: ControlTarget,
        *,
        wheel_delta: int,
        animate: bool,
        validate_before_action: Callable[[], None],
        restore_after_action: bool = False,
        timing_callback: Callable[[str, int, bool], None] | None = None,
    ) -> tuple[int, int]: ...

    def move_to_and_drag(
        self,
        source: ControlTarget,
        destination: ControlTarget,
        *,
        animate: bool,
        validate_before_action: Callable[[], None],
        validate_before_release: Callable[[], None],
        restore_after_action: bool = False,
        timing_callback: Callable[[str, int, bool], None] | None = None,
        fast: bool = False,
    ) -> tuple[int, int]: ...

    def move_to(
        self,
        target: ControlTarget,
        *,
        animate: bool,
        validate_after_move: Callable[[], None],
    ) -> tuple[int, int]: ...


class DesktopTextInput(Protocol):
    """Type bounded user-provided text into the currently focused app control."""

    def type_text(self, text: str, *, mode: TextEditMode = TextEditMode.UPDATE) -> int: ...

    def press_keys(self, keys: list[str]) -> list[str]: ...

    def submit_search(self) -> None: ...
