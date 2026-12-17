"""Prepare captured PCM audio for speech recognition."""

import io
import wave

import numpy as np


def boost_quiet_wav(audio_wav: bytes) -> bytes:
    """Raise quiet 16-bit PCM by at most 6x, without clipping or changing raw diagnostics."""
    try:
        with wave.open(io.BytesIO(audio_wav), "rb") as source:
            params = source.getparams()
            if params.sampwidth != 2 or params.comptype != "NONE":
                return audio_wav
            data = source.readframes(params.nframes)
        samples = np.frombuffer(data, dtype="<i2")
        if not samples.size:
            return audio_wav
        peak = int(np.max(np.abs(samples.astype(np.int32))))
        if peak < 32:
            return audio_wav
        gain = min(6.0, 8192.0 / peak)
        if gain <= 1.0:
            return audio_wav
        boosted = np.clip(np.rint(samples.astype(np.float32) * gain), -32768, 32767).astype("<i2")
        output = io.BytesIO()
        with wave.open(output, "wb") as target:
            target.setparams(params)
            target.writeframes(boosted.tobytes())
        return output.getvalue()
    except (EOFError, OSError, ValueError, wave.Error):
        return audio_wav
