"""Values that describe an available audio input on this machine."""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class AudioInputDevice:
    """Stable-enough identity for selecting and re-resolving an input device."""

    index: int
    name: str
    host_api: str

    @property
    def display_name(self) -> str:
        """Return a label that helps distinguish devices with similar names."""
        return f"{self.name} - {self.host_api} (device {self.index})"
