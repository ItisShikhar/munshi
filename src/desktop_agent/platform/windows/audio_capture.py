"""Bounded microphone capture with local silence detection and cancellation."""

import io
import threading
import time
import wave
from collections import deque

from PySide6.QtCore import QThread, Signal

from desktop_agent.domain.audio_device import AudioInputDevice
from desktop_agent.platform.windows.audio_devices import (
    SelectedAudioDeviceUnavailable,
    resolve_input_device_index,
    supported_input_sample_rate,
)


class AudioCaptureWorker(QThread):
    """Capture one utterance off the UI thread and keep its WAV bytes in memory."""

    captured = Signal(bytes)
    ready = Signal()
    level_changed = Signal(float)
    no_speech = Signal()
    cancelled = Signal()
    failed = Signal(str)

    _SAMPLE_RATE = 16_000
    _BLOCK_FRAMES = 512
    _INITIAL_SILENCE_SECONDS = 5.0
    _END_OF_SPEECH_SILENCE_SECONDS = 4.0
    _MIN_SPEECH_SECONDS = 0.3
    _RMS_THRESHOLD = 280.0

    def __init__(self, device: AudioInputDevice | None = None) -> None:
        super().__init__()
        self._device = device
        self._cancel_requested = threading.Event()
        self._finish_requested = threading.Event()
        self._selection_active = threading.Event()
        self._manual_finish = False

    def set_manual_finish(self, enabled: bool) -> None:
        """Keep recording until Stop when the composer is available."""
        self._manual_finish = enabled

    def set_selection_active(self, active: bool) -> None:
        if active:
            self._selection_active.set()
        else:
            self._selection_active.clear()

    def cancel(self) -> None:
        """Ask capture to stop at the next audio block boundary."""
        self._cancel_requested.set()

    def finish(self) -> None:
        """Finish the current utterance and process the speech already captured."""
        self._finish_requested.set()

    def run(self) -> None:
        try:
            recording = self._record_utterance()
        except SelectedAudioDeviceUnavailable:
            self.failed.emit(
                "The selected microphone is no longer available. Choose an available input "
                "in Munshi Settings and try again."
            )
            return
        except ModuleNotFoundError:
            self.failed.emit("Audio dependencies are missing. Run start_munshi.bat to update.")
            return
        except Exception as exc:
            if self._cancel_requested.is_set():
                self.cancelled.emit()
            elif type(exc).__name__ in {"PortAudioError", "OSError"}:
                self.failed.emit(
                    "Munshi could not open the microphone. Check Windows microphone privacy "
                    "settings and choose an available input device in Munshi Settings."
                )
            else:
                self.failed.emit("Microphone capture failed. Check the input device and retry.")
            return

        if self._cancel_requested.is_set():
            self.cancelled.emit()
        elif recording is None:
            self.no_speech.emit()
        else:
            self.captured.emit(recording)

    def _record_utterance(self) -> bytes | None:
        import numpy as np
        import sounddevice as sd

        device_index = resolve_input_device_index(sd, self._device)
        sample_rate = supported_input_sample_rate(sd, device_index, self._SAMPLE_RATE)
        started_at = time.monotonic()
        speech_started_at: float | None = None
        silence_started_at: float | None = None
        noise_levels: list[float] = []
        audio_blocks: list[object] = []
        pre_roll: deque[object] = deque(maxlen=5)
        speech_frames = 0
        threshold = self._RMS_THRESHOLD

        with sd.InputStream(
            device=device_index,
            samplerate=sample_rate,
            channels=1,
            dtype="int16",
            blocksize=self._BLOCK_FRAMES,
        ) as stream:
            self.ready.emit()
            while not self._cancel_requested.is_set() and not self._finish_requested.is_set():
                now = time.monotonic()
                elapsed = now - started_at
                block, overflowed = stream.read(self._BLOCK_FRAMES)
                if overflowed:
                    continue

                values = block.astype(np.float32, copy=False)
                rms = float(np.sqrt(np.mean(values * values)))
                self.level_changed.emit(min(1.0, rms / 4000.0))
                pre_roll.append(block.copy())

                if speech_started_at is None:
                    if len(noise_levels) < 8:
                        noise_levels.append(rms)
                        if len(noise_levels) == 8:
                            threshold = max(
                                self._RMS_THRESHOLD,
                                min(float(np.median(noise_levels)) * 2.5, 1_000.0),
                            )
                    if rms >= threshold:
                        speech_started_at = now
                        audio_blocks.extend(pre_roll)
                        speech_frames += block.shape[0]
                    elif not self._manual_finish and elapsed >= self._INITIAL_SILENCE_SECONDS:
                        if not self._selection_active.is_set():
                            return None
                    continue

                audio_blocks.append(block.copy())
                if rms >= threshold:
                    speech_frames += block.shape[0]
                    silence_started_at = None
                elif silence_started_at is None:
                    silence_started_at = now
                elif not self._manual_finish and now - silence_started_at >= self._END_OF_SPEECH_SILENCE_SECONDS and not self._selection_active.is_set():
                    break

        if self._cancel_requested.is_set():
            return None
        if speech_started_at is None:
            return None
        if speech_frames / sample_rate < self._MIN_SPEECH_SECONDS:
            return None

        samples = np.concatenate(audio_blocks, axis=0).astype("<i2", copy=False)
        buffer = io.BytesIO()
        with wave.open(buffer, "wb") as wav_file:
            wav_file.setnchannels(1)
            wav_file.setsampwidth(2)
            wav_file.setframerate(sample_rate)
            wav_file.writeframes(samples.tobytes())
        return buffer.getvalue()
