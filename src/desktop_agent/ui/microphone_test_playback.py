"""Play an in-memory microphone test without writing it to disk."""

import io
import logging
import threading
import wave

import numpy as np
from PySide6.QtCore import QThread, Signal

class MicrophonePlaybackWorker(QThread):
    failed = Signal(str)
    position_changed = Signal(float, float)

    def __init__(self, recording: bytes, parent=None, *, boost_enabled: bool = False):
        super().__init__(parent)
        self._recording = recording
        self._boost_enabled = boost_enabled
        self._stop_requested = threading.Event()
        self._resume_requested = threading.Event()
        self._resume_requested.set()

    def set_boost_enabled(self, enabled: bool) -> None:
        self._boost_enabled = enabled

    def pause(self):
        self._resume_requested.clear()

    def resume(self):
        self._resume_requested.set()

    def stop(self):
        self._stop_requested.set()
        self._resume_requested.set()

    def run(self):
        try:
            import sounddevice as sd

            with wave.open(io.BytesIO(self._recording), "rb") as audio:
                rate = audio.getframerate()
                channels = audio.getnchannels()
                samples = np.frombuffer(audio.readframes(audio.getnframes()), dtype="<i2")
            samples = samples.reshape(-1, channels)
            if channels == 1:
                samples = np.repeat(samples, 2, axis=1)
                channels = 2
            boosted = samples
            if samples.size:
                peak = int(np.max(np.abs(samples.astype(np.int32))))
                if peak >= 32:
                    gain = min(20.0, 27852.0 / peak)
                    if gain > 1.0:
                        boosted = np.clip(np.rint(samples.astype(np.float32) * gain), -32768, 32767).astype("<i2")
            output_device = None
            for api in sd.query_hostapis():
                if api["name"] == "Windows WASAPI" and api["default_output_device"] >= 0:
                    candidate = api["default_output_device"]
                    try:
                        sd.check_output_settings(device=candidate, samplerate=rate, channels=channels, dtype="int16")
                        output_device = candidate
                    except Exception:
                        pass
                    break
            with sd.OutputStream(device=output_device, samplerate=rate, channels=channels, dtype="int16") as stream:
                duration = len(samples) / rate
                self.position_changed.emit(0.0, duration)
                for offset in range(0, len(samples), 1024):
                    while not self._stop_requested.is_set() and not self._resume_requested.wait(0.05):
                        pass
                    if self._stop_requested.is_set():
                        break
                    output = boosted if self._boost_enabled else samples
                    stream.write(output[offset : offset + 1024])
                    self.position_changed.emit(min(offset + 1024, len(samples)) / rate, duration)
        except Exception:
            logging.getLogger(__name__).exception("Microphone test playback failed")
            self.failed.emit("Could not play the microphone recording. Check your audio output.")
