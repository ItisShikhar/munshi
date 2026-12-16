"""Play short bundled feedback cues without blocking the interface."""

import logging
import os
import threading
import wave
from pathlib import Path

_SOUNDS = {
    "activation": "activation.wav",
    "error": "error_1_11labs.wav",
    "completed": "deactivation.wav",
    "permission": "permission_1_11labs.wav",
}
_FEEDBACK_VOLUME = 0.67


def play_feedback_sound(cue: str) -> None:
    """Play a known cue on Windows; a missing sound must not interrupt a task."""
    if os.name != "nt" or cue not in _SOUNDS:
        return
    sound = Path(__file__).resolve().parents[2] / "assets" / "sounds" / _SOUNDS[cue]
    threading.Thread(target=_play_sound, args=(sound, cue), daemon=True).start()


def _play_sound(sound: Path, cue: str) -> None:
    try:
        import numpy as np
        import sounddevice as sd

        with wave.open(str(sound), "rb") as source:
            if source.getsampwidth() != 2 or source.getcomptype() != "NONE":
                raise ValueError("Unsupported feedback sound format")
            channels = source.getnchannels()
            rate = source.getframerate()
            samples = np.frombuffer(source.readframes(source.getnframes()), dtype="<i2")
        samples = (samples.astype(np.float32).reshape(-1, channels) / 32768.0) * _FEEDBACK_VOLUME
        with sd.OutputStream(samplerate=rate, channels=channels, dtype="float32") as stream:
            stream.write(samples)
    except Exception:
        logging.getLogger(__name__).warning("Could not play feedback sound: %s", cue, exc_info=True)
