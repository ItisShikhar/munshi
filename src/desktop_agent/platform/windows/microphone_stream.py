"""Receive native audio packets and buffer them for microphone workers."""

from contextlib import contextmanager
from queue import Empty, Full, Queue
from threading import Event


@contextmanager
def open_microphone_stream(sounddevice, device_index, sample_rate):
    import numpy as np

    # WASAPI blocking reads can introduce discontinuities between successive
    # reads. Let the host deliver its own packet sizes via the callback.
    packets = Queue(maxsize=128)
    dropped = Event()
    pending = bytearray()

    def capture(indata, frames, time_info, status):
        if status.input_overflow:
            dropped.set()
        try:
            packets.put_nowait(indata.tobytes())
        except Full:
            dropped.set()

    def read(frame_count):
        byte_count = frame_count * 2
        while len(pending) < byte_count:
            if dropped.is_set():
                raise RuntimeError("Microphone capture lost input frames")
            try:
                pending.extend(packets.get(timeout=1))
            except Empty:
                raise RuntimeError("Microphone stopped delivering input frames") from None
        if dropped.is_set():
            raise RuntimeError("Microphone capture lost input frames")
        block = bytes(pending[:byte_count])
        del pending[:byte_count]
        return np.frombuffer(block, dtype="<i2").reshape(-1, 1)

    with sounddevice.InputStream(
        device=device_index,
        samplerate=sample_rate,
        channels=1,
        dtype="int16",
        blocksize=0,
        callback=capture,
    ) as stream:
        yield read, round(stream.samplerate)
