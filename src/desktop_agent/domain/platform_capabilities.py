"""Portable, model-readable availability of host platform capabilities."""

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType


@dataclass(frozen=True, slots=True)
class CapabilityAvailability:
    available: bool
    reason_code: str | None = None


@dataclass(frozen=True, slots=True)
class PlatformCapabilityReport:
    platform: str
    supported: bool
    capabilities: Mapping[str, CapabilityAvailability]

    def __post_init__(self) -> None:
        object.__setattr__(self, "capabilities", MappingProxyType(dict(self.capabilities)))

    def is_available(self, capability: str) -> bool:
        state = self.capabilities.get(capability)
        return state is not None and state.available

    def as_context(self) -> dict[str, object]:
        """Return bounded, non-sensitive capability facts for planner context."""
        return {
            "platform": self.platform,
            "supported": self.supported,
            "capabilities": {
                name: {
                    "available": state.available,
                    **({"reason": state.reason_code} if state.reason_code else {}),
                }
                for name, state in sorted(self.capabilities.items())
            },
        }


CAPABILITY_NAMES = (
    "screen_capture",
    "window_capture",
    "image_processing",
    "window_management",
    "application_discovery",
    "application_launch",
    "ui_automation",
    "pointer_input",
    "keyboard_input",
    "text_input",
    "local_ocr",
    "local_ui_detection",
    "desktop_item_lookup",
    "microphone_capture",
    "global_hotkey",
    "media_session_verification",
    "process_audio_metering",
    "secure_credential_storage",
)


def unavailable_platform_report(platform: str) -> PlatformCapabilityReport:
    """Describe a platform for which this build has no concrete adapter."""
    return PlatformCapabilityReport(
        platform=platform,
        supported=False,
        capabilities={
            name: CapabilityAvailability(False, "platform_adapter_not_implemented")
            for name in CAPABILITY_NAMES
        },
    )
