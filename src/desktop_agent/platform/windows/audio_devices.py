"""Windows audio input inventory backed by PortAudio through sounddevice."""

from typing import Any

from desktop_agent.domain.audio_device import AudioInputDevice


class SelectedAudioDeviceUnavailable(Exception):
    """Raised when a saved microphone identity no longer matches the device list."""


class WindowsAudioInputDeviceCatalog:
    """List input-capable devices while keeping PortAudio details platform-local."""

    def list_input_devices(self) -> tuple[AudioInputDevice, ...]:
        """Return microphone devices with their current PortAudio identities."""
        import sounddevice as sd

        host_apis = sd.query_hostapis()
        devices = sd.query_devices()
        results: list[AudioInputDevice] = []
        for index, device in enumerate(devices):
            if int(device.get("max_input_channels", 0)) < 1:
                continue
            host_api_index = int(device.get("hostapi", -1))
            if not 0 <= host_api_index < len(host_apis):
                host_api_name = "Unknown audio system"
            else:
                host_api_name = str(host_apis[host_api_index].get("name", "Unknown audio system"))
            results.append(
                AudioInputDevice(
                    index=index,
                    name=str(device.get("name", "Unnamed microphone")),
                    host_api=host_api_name,
                )
            )
        return tuple(results)


def resolve_input_device_index(
    sounddevice: Any,
    selected_device: AudioInputDevice | None,
) -> int | None:
    """Resolve a saved microphone identity without silently selecting another device."""
    if selected_device is None:
        return None

    try:
        devices = sounddevice.query_devices()
        host_apis = sounddevice.query_hostapis()
    except Exception:
        raise SelectedAudioDeviceUnavailable from None

    matches: list[int] = []
    for index, device in enumerate(devices):
        if int(device.get("max_input_channels", 0)) < 1:
            continue
        host_api_index = int(device.get("hostapi", -1))
        if not 0 <= host_api_index < len(host_apis):
            continue
        name = str(device.get("name", ""))
        host_api = str(host_apis[host_api_index].get("name", ""))
        if name == selected_device.name and host_api == selected_device.host_api:
            matches.append(index)

    if selected_device.index in matches:
        return selected_device.index
    if len(matches) == 1:
        return matches[0]
    raise SelectedAudioDeviceUnavailable


def supported_input_sample_rate(sounddevice, device_index, preferred=16000):
    """Use the preferred rate when supported, otherwise the input's native rate."""
    try:
        sounddevice.check_input_settings(
            device=device_index, samplerate=preferred, channels=1, dtype="int16"
        )
        return preferred
    except Exception:
        device = sounddevice.query_devices(device_index, "input")
        rate = round(device["default_samplerate"])
        sounddevice.check_input_settings(
            device=device_index, samplerate=rate, channels=1, dtype="int16"
        )
        return rate
