"""Bounded microphone capture with local silence detection and cancellation."""

import io
import math
import threading
import time
import wave
from collections import deque

from PySide6.QtCore import QThread, Signal

from desktop_agent.domain.audio_device import AudioInputDevice
from desktop_agent.domain.speech_endpoint import Endpoint, SpeechEndpoint
from desktop_agent.platform.windows.audio_devices import (
    SelectedAudioDeviceUnavailable,
    resolve_input_device_index,
    supported_input_sample_rate,
)
from desktop_agent.platform.windows.microphone_stream import open_microphone_stream


class AudioCaptureWorker(QThread):
    """Capture one utterance off the UI thread and keep its WAV bytes in memory."""

    captured = Signal(bytes)
    ready = Signal()
    level_changed = Signal(float)
    audio_chunk = Signal(bytes, int)
    no_speech = Signal()
    cancelled = Signal()
    failed = Signal(str)

    _SAMPLE_RATE = 16_000
    _BLOCK_FRAMES = 512
    _PRE_SPEECH_SECONDS = 0.75
    _INITIAL_SILENCE_SECONDS = 5.0
    _MIN_SPEECH_SECONDS = 0.3
    _RMS_THRESHOLD = 280.0

    def __init__(self, device: AudioInputDevice | None = None) -> None:
        super().__init__()
        self._device = device
        self._cancel_requested = threading.Event()
        self._finish_requested = threading.Event()
        self._selection_active = threading.Event()
        self._manual_finish = False
        self._live_transcription = False
        self._endpoint = SpeechEndpoint()
        self.endpoint: Endpoint | None = None
        self.speech_detected = False
        self.speech_active = False

    def set_live_transcription(self, enabled: bool) -> None:
        """Retain the full recording until the live transcript confirms speech."""
        self._live_transcription = enabled

    def set_manual_finish(self, enabled: bool) -> None:
        """Keep recording until Stop when the composer is available."""
        self._manual_finish = enabled

    def set_live_transcript(self, text: str) -> None:
        self._endpoint.update_transcript(text)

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
        noise_levels: list[float] = []
        audio_blocks: list[object] = []
        live_blocks: list[object] = []
        speech_frames = 0
        threshold = self._RMS_THRESHOLD
        stream_audio = bytearray()

        with open_microphone_stream(sd, device_index, sample_rate) as (read, sample_rate):
            pre_roll: deque[object] = deque(
                maxlen=math.ceil(sample_rate * self._PRE_SPEECH_SECONDS / self._BLOCK_FRAMES)
            )
            self.ready.emit()
            while not self._cancel_requested.is_set() and not self._finish_requested.is_set():
                now = time.monotonic()
                elapsed = now - started_at
                block = read(self._BLOCK_FRAMES)
                if self._live_transcription:
                    live_blocks.append(block.copy())
                stream_audio.extend(block.astype("<i2", copy=False).tobytes())
                if len(stream_audio) >= sample_rate // 5:
                    self.audio_chunk.emit(bytes(stream_audio), sample_rate)
                    stream_audio.clear()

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
                    self.speech_active = rms >= threshold
                    if self.speech_active:
                        self._endpoint.observe(now, voiced=True, level=rms)
                        speech_started_at = now
                        audio_blocks.extend(pre_roll)
                        speech_frames += block.shape[0]
                    elif not self._manual_finish and elapsed >= self._INITIAL_SILENCE_SECONDS:
                        if not self._selection_active.is_set():
                            if self._live_transcription:
                                break
                            return None
                    continue

                audio_blocks.append(block.copy())
                self.speech_active = rms >= threshold
                if self.speech_active:
                    speech_frames += block.shape[0]
                decision = self._endpoint.observe(now, voiced=self.speech_active, level=rms)
                if (
                    decision is not None and not self._manual_finish
                    and not self._selection_active.is_set() and not self._finish_requested.is_set()
                ):
                    self.endpoint = decision
                    break

        if stream_audio and not self._cancel_requested.is_set():
            self.audio_chunk.emit(bytes(stream_audio), sample_rate)
        if self._cancel_requested.is_set():
            return None
        self.speech_detected = (
            speech_started_at is not None and speech_frames / sample_rate >= self._MIN_SPEECH_SECONDS
        )
        if not self.speech_detected and not (self._live_transcription and live_blocks):
            return None

        samples = np.concatenate(live_blocks if self._live_transcription else audio_blocks, axis=0).astype("<i2", copy=False)
        buffer = io.BytesIO()
        with wave.open(buffer, "wb") as wav_file:
            wav_file.setnchannels(1)
            wav_file.setsampwidth(2)
            wav_file.setframerate(sample_rate)
            wav_file.writeframes(samples.tobytes())
        return buffer.getvalue()
