"""Short, local-only microphone level sampling for Settings diagnostics."""

import math
import io
import threading
import time
import wave

from PySide6.QtCore import QThread, Signal

from desktop_agent.domain.audio_device import AudioInputDevice
from desktop_agent.platform.windows.audio_devices import (
    SelectedAudioDeviceUnavailable,
    resolve_input_device_index,
    supported_input_sample_rate,
)


class AudioLevelWorker(QThread):
    """Measure and temporarily retain microphone audio for local playback."""

    level_changed = Signal(int)
    ready = Signal()
    failed = Signal(str)
    recorded = Signal(bytes)

    _SAMPLE_RATE = 16_000
    _BLOCK_FRAMES = 512
    _MAX_TEST_SECONDS = 10.0

    def __init__(self, device: AudioInputDevice | None = None) -> None:
        super().__init__()
        self._device = device
        self._stop_requested = threading.Event()

    def stop(self) -> None:
        """Stop sampling at the next audio block boundary."""
        self._stop_requested.set()

    def run(self) -> None:
        try:
            self._sample_levels()
        except SelectedAudioDeviceUnavailable:
            self.failed.emit(
                "The selected microphone is no longer available. Refresh the list or choose "
                "another input."
            )
        except ModuleNotFoundError:
            self.failed.emit("Microphone support is not installed. Run start_munshi.bat.")
        except Exception as exc:
            if type(exc).__name__ in {"PortAudioError", "OSError"}:
                self.failed.emit(
                    "Munshi could not open this microphone. Check Windows microphone privacy "
                    "settings and the selected input."
                )
            else:
                self.failed.emit("The microphone level test failed. Refresh the device list.")
        finally:
            self.level_changed.emit(0)

    def _sample_levels(self) -> None:
        import numpy as np
        import sounddevice as sd

        device_index = resolve_input_device_index(sd, self._device)
        sample_rate = supported_input_sample_rate(sd, device_index, self._SAMPLE_RATE)
        blocks = []
        with sd.InputStream(
            device=device_index,
            samplerate=sample_rate,
            channels=1,
            dtype="int16",
            blocksize=self._BLOCK_FRAMES,
        ) as stream:
            self.ready.emit()
            started_at = time.monotonic()
            while (
                not self._stop_requested.is_set()
                and time.monotonic() - started_at < self._MAX_TEST_SECONDS
            ):
                block, overflowed = stream.read(self._BLOCK_FRAMES)
                if overflowed:
                    continue
                blocks.append(block.copy())
                values = block.astype(np.float32, copy=False)
                rms = float(np.sqrt(np.mean(values * values)))
                decibels_full_scale = 20 * math.log10(max(rms / 32768.0, 1e-6))
                level = int(min(100, max(0, (decibels_full_scale + 60) * (100 / 60))))
                self.level_changed.emit(level)
        if blocks:
            samples = np.concatenate(blocks, axis=0).astype("<i2", copy=False)
            data = io.BytesIO()
            with wave.open(data, "wb") as audio:
                audio.setnchannels(1)
                audio.setsampwidth(2)
                audio.setframerate(sample_rate)
                audio.writeframes(samples.tobytes())
            self.recorded.emit(data.getvalue())
