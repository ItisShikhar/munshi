"""Safe, user-facing errors from application services."""


class SettingsError(Exception):
    """Base class for settings operations that can be shown without secret data."""


class SecureStorageUnavailable(SettingsError):
    """Raised when the configured secure credential backend cannot be used."""


class SettingsPersistenceError(SettingsError):
    """Raised when non-secret preferences cannot be read or saved."""


class AudioDeviceError(Exception):
    """Raised when microphone inventory is unavailable to the Settings UI."""


class ScreenCaptureError(Exception):
    """Raised when Munshi cannot obtain usable pixels from the selected screen target."""


class VisualTargetPlanningError(Exception):
    """Raised when a vision request or its structured target result is unusable."""

    def __init__(
        self,
        failure_code: str,
        *,
        details: dict[str, int | str | None] | None = None,
    ) -> None:
        super().__init__(failure_code)
        self.failure_code = failure_code
        self.details = details or {}


class ActionPlanningError(Exception):
    """Raised when the LLM cannot produce a valid action plan."""

    def __init__(
        self,
        failure_code: str,
        *,
        exception_type: str | None = None,
        details: dict[str, int | str | None] | None = None,
    ) -> None:
        super().__init__(failure_code)
        self.failure_code = failure_code
        self.exception_type = exception_type
        self.details = details or {}


class WindowActivationError(Exception):
    """Raised when a uniquely matched app window cannot be brought forward."""

    def __init__(self, failure_code: str) -> None:
        super().__init__(failure_code)
        self.failure_code = failure_code


class VoiceRequestError(Exception):
    """Raised for safe, user-facing voice and screen request failures."""


class NativePointerUnavailable(Exception):
    """Raised when Windows rejects pointer movement or click injection."""

    def __init__(
        self,
        target_position: tuple[int, int],
        *,
        cursor_movement_failed: bool,
        origin_position: tuple[int, int] | None = None,
        failure_stage: str | None = None,
        native_details: dict[str, object] | None = None,
    ) -> None:
        super().__init__("Windows rejected native pointer input.")
        self.target_position = target_position
        self.cursor_movement_failed = cursor_movement_failed
        self.origin_position = origin_position
        self.failure_stage = failure_stage
        self.native_details = native_details


class UserInterruptedPointerMove(Exception):
    """Raised when the user moves the pointer during Munshi's animated route."""


def request_error_key(error: Exception) -> str:
    """Map technical failures to stable, localized messages."""
    if isinstance(error, UserInterruptedPointerMove):
        if "cancel" in str(error).casefold():
            return "error.request_cancelled"
        return "error.pointer_interrupted"
    if isinstance(error, NativePointerUnavailable):
        return "error.pointer_unavailable"
    if isinstance(error, ScreenCaptureError):
        return "error.capture_failed"
    if isinstance(error, ActionTargetChanged):
        return "error.target_changed"
    if isinstance(error, TimeoutError) or "timeout" in type(error).__name__.lower():
        return "error.request_timeout"
    if isinstance(error, ConnectionError) or getattr(error, "status_code", None) is not None:
        return "error.provider_unavailable"
    return "error.request_failed"


class ActionTargetChanged(Exception):
    """Raised when a foreground window or control changes before execution."""
