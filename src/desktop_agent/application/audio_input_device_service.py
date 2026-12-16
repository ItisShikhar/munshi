"""Use case for listing available microphone inputs."""

from desktop_agent.application.errors import AudioDeviceError
from desktop_agent.application.ports import AudioInputDeviceCatalog
from desktop_agent.domain.audio_device import AudioInputDevice


class AudioInputDeviceService:
    """Expose a safe device inventory to Settings without importing audio libraries."""

    def __init__(self, catalog: AudioInputDeviceCatalog) -> None:
        self._catalog = catalog

    def list_available(self) -> tuple[AudioInputDevice, ...]:
        """Return input devices or a safe message when the audio backend is unavailable."""
        try:
            return self._catalog.list_input_devices()
        except ModuleNotFoundError:
            raise AudioDeviceError(
                "Microphone support is not installed. Run start_munshi.bat and try again."
            ) from None
        except Exception:
            raise AudioDeviceError(
                "Munshi could not list microphones. Check the Windows input devices and retry."
            ) from None
