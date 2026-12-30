"""Select one platform adapter set without importing an OS backend eagerly."""

import sys
from importlib.util import find_spec
from typing import Protocol

from desktop_agent.domain.platform_capabilities import (
    CapabilityAvailability,
    PlatformCapabilityReport,
    unavailable_platform_report,
)


class _UnavailableSecretStore:
    """Keep Settings usable when secure credential storage is not installed."""

    @staticmethod
    def _raise() -> None:
        from desktop_agent.application.errors import SecureStorageUnavailable

        raise SecureStorageUnavailable("Secure credential storage is unavailable.")

    def get(self, _provider):
        self._raise()

    def set(self, _provider, _secret: str) -> None:
        self._raise()

    def delete(self, _provider) -> None:
        self._raise()


class PlatformAdapterFactory(Protocol):
    platform_id: str
    supported: bool
    capabilities: PlatformCapabilityReport

    def enable_process_dpi_awareness(self) -> None: ...

    def ensure_elevated(self) -> bool: ...

    def create_secret_store(self): ...

    def create_audio_device_catalog(self): ...

    def create_window_manager(self): ...

    def create_application_catalog_monitor(self, **kwargs): ...

    def create_pointer_input(self, movement_duration_provider, easing_provider=None): ...

    def create_cursor_session(self): ...

    def create_ui_automation(self, diagnostics): ...

    def create_task_view_activation(self, observer, pointer, diagnostics, present_cursor): ...

    def create_screen_capture(self): ...

    def create_text_input(self): ...

    def create_media_session_verifier(self): ...

    def observe_process_audio(self, process_id: int, duration_seconds: float): ...

    def create_hotkey_listener(self, gesture_provider=None): ...

    def create_audio_capture_worker(self, device): ...

    def create_audio_level_worker(self, device): ...

    def locate_desktop_item(self, name: str): ...


def _module_available(name: str) -> bool:
    try:
        return find_spec(name) is not None
    except (ImportError, ValueError, ModuleNotFoundError):
        return False


def _ui_model_available() -> bool:
    try:
        from desktop_agent.infrastructure.model_packs import model_directory

        assets = model_directory("ui_tag")
        return assets.joinpath("uitag_yolo_ui.onnx").is_file()
    except (ImportError, OSError, TypeError, ModuleNotFoundError):
        return False


class WindowsPlatformAdapterFactory:
    """Lazily construct Windows implementations behind shared application ports."""

    platform_id = "windows"
    supported = True

    def __init__(self) -> None:
        self.capabilities = self._capability_report()

    @staticmethod
    def _capability_report() -> PlatformCapabilityReport:
        states = {
            "screen_capture": CapabilityAvailability(
                _module_available("PIL.ImageGrab"),
                None if _module_available("PIL.ImageGrab") else "image_capture_dependency_missing",
            ),
            "window_capture": CapabilityAvailability(
                _module_available("windows_capture"),
                None
                if _module_available("windows_capture")
                else "window_capture_dependency_missing",
            ),
            "image_processing": CapabilityAvailability(
                _module_available("pyvips"),
                None if _module_available("pyvips") else "image_processing_dependency_missing",
            ),
            "window_management": CapabilityAvailability(True),
            "application_discovery": CapabilityAvailability(True),
            "application_launch": CapabilityAvailability(True),
            "ui_automation": CapabilityAvailability(
                _module_available("pywinauto"),
                None if _module_available("pywinauto") else "uia_dependency_missing",
            ),
            "pointer_input": CapabilityAvailability(True),
            "keyboard_input": CapabilityAvailability(True),
            "text_input": CapabilityAvailability(True),
            "local_ocr": CapabilityAvailability(
                _module_available("winrt.windows.media.ocr"),
                None if _module_available("winrt.windows.media.ocr") else "ocr_dependency_missing",
            ),
            "local_ui_detection": CapabilityAvailability(
                _module_available("onnxruntime") and _ui_model_available(),
                None
                if _module_available("onnxruntime") and _ui_model_available()
                else "ui_detection_model_or_runtime_missing",
            ),
            "desktop_item_lookup": CapabilityAvailability(
                _module_available("win32com.shell"),
                None
                if _module_available("win32com.shell")
                else "shell_automation_dependency_missing",
            ),
            "microphone_capture": CapabilityAvailability(
                _module_available("sounddevice"),
                None if _module_available("sounddevice") else "audio_dependency_missing",
            ),
            "global_hotkey": CapabilityAvailability(
                _module_available("pynput.keyboard"),
                None if _module_available("pynput.keyboard") else "hotkey_dependency_missing",
            ),
            "media_session_verification": CapabilityAvailability(
                _module_available("winrt.windows.media.control"),
                None
                if _module_available("winrt.windows.media.control")
                else "media_session_dependency_missing",
            ),
            "process_audio_metering": CapabilityAvailability(
                _module_available("pycaw"),
                None if _module_available("pycaw") else "audio_meter_dependency_missing",
            ),
            "secure_credential_storage": CapabilityAvailability(
                _module_available("keyring"),
                None if _module_available("keyring") else "credential_store_dependency_missing",
            ),
        }
        return PlatformCapabilityReport(platform="windows", supported=True, capabilities=states)

    def enable_process_dpi_awareness(self) -> None:
        from desktop_agent.platform.windows.dpi_awareness import enable_per_monitor_dpi_awareness

        enable_per_monitor_dpi_awareness()

    def ensure_elevated(self) -> bool:
        from desktop_agent.platform.windows.elevation import ensure_elevated

        return ensure_elevated()

    def create_secret_store(self):
        if not self.capabilities.is_available("secure_credential_storage"):
            return _UnavailableSecretStore()
        from desktop_agent.infrastructure.windows_credential_store import WindowsCredentialStore

        return WindowsCredentialStore()

    def create_audio_device_catalog(self):
        from desktop_agent.platform.windows.audio_devices import WindowsAudioInputDeviceCatalog

        return WindowsAudioInputDeviceCatalog()

    def create_window_manager(self):
        from desktop_agent.platform.windows.window_manager import WindowsWindowManager

        return WindowsWindowManager()

    def create_application_catalog_monitor(self, **kwargs):
        from desktop_agent.platform.windows.application_catalog_monitor import (
            WindowsApplicationCatalogMonitor,
        )

        return WindowsApplicationCatalogMonitor(**kwargs)

    def create_pointer_input(self, movement_duration_provider, easing_provider=None):
        from desktop_agent.platform.windows.pointer_input import WindowsPointerInput

        return WindowsPointerInput(
            movement_duration_provider=movement_duration_provider, easing_provider=easing_provider
        )

    def create_cursor_session(self):
        from desktop_agent.platform.windows.cursor_session import CursorSession

        return CursorSession()

    def create_ui_automation(self, diagnostics):
        from desktop_agent.platform.windows.ui_automation import WindowsUIAutomation

        return WindowsUIAutomation(diagnostics=diagnostics)

    def create_task_view_activation(self, observer, pointer, diagnostics, present_cursor):
        from desktop_agent.platform.windows.task_view_activation import WindowsTaskViewActivation

        return WindowsTaskViewActivation(observer, pointer, diagnostics, present_cursor)

    def create_screen_capture(self):
        from desktop_agent.platform.windows.screen_capture import WindowsScreenCapture

        return WindowsScreenCapture()

    def create_text_input(self):
        from desktop_agent.platform.windows.text_input import WindowsTextInput

        return WindowsTextInput()

    def create_media_session_verifier(self):
        from desktop_agent.platform.windows.media_session import WindowsMediaSessionVerifier

        return WindowsMediaSessionVerifier()

    def observe_process_audio(self, process_id: int, duration_seconds: float):
        from desktop_agent.platform.windows.audio_meter import observe_process_audio

        return observe_process_audio(process_id, duration_seconds)

    def create_hotkey_listener(self, gesture_provider=None):
        from desktop_agent.platform.windows.hotkey_listener import DoubleLeftCtrlHotkey

        return DoubleLeftCtrlHotkey(gesture_provider)

    def create_audio_capture_worker(self, device):
        from desktop_agent.platform.windows.audio_capture import AudioCaptureWorker

        return AudioCaptureWorker(device)

    def create_audio_level_worker(self, device):
        from desktop_agent.platform.windows.audio_level_monitor import AudioLevelWorker

        return AudioLevelWorker(device)

    def locate_desktop_item(self, name: str):
        from desktop_agent.platform.windows.desktop_icons import find_desktop_icon

        return find_desktop_icon(name)


class UnsupportedPlatformAdapterFactory:
    """Provide explicit unavailability instead of importing Windows APIs elsewhere."""

    supported = False

    def __init__(self, platform_id: str) -> None:
        self.platform_id = platform_id
        self.capabilities = unavailable_platform_report(platform_id)


def select_platform_adapter(
    platform_id: str | None = None,
) -> PlatformAdapterFactory | UnsupportedPlatformAdapterFactory:
    """Select the native adapter factory for the running or explicitly named OS."""
    current = platform_id or sys.platform
    if current == "win32":
        return WindowsPlatformAdapterFactory()
    return UnsupportedPlatformAdapterFactory(current)
