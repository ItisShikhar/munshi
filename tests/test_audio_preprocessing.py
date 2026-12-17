"""Preserve the start of speech and safely prepare quiet recordings."""

import io
import unittest
import wave
from types import SimpleNamespace
from contextlib import nullcontext
from unittest.mock import patch

import numpy as np

from desktop_agent.infrastructure.audio_preprocessing import boost_quiet_wav
from desktop_agent.platform.windows.audio_capture import AudioCaptureWorker
from desktop_agent.platform.windows.microphone_stream import open_microphone_stream


def make_wav(samples, rate=16000):
    output = io.BytesIO()
    with wave.open(output, "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(rate)
        audio.writeframes(np.asarray(samples, dtype="<i2").tobytes())
    return output.getvalue()


def unpack(audio):
    with wave.open(io.BytesIO(audio), "rb") as source:
        return source.getframerate(), np.frombuffer(source.readframes(source.getnframes()), dtype="<i2")


class AudioPreprocessingTests(unittest.TestCase):

    def test_capture_preserves_samples_across_native_packet_boundaries(self):
        samples = np.arange(480 * 3, dtype="<i2").reshape(-1, 1)

        class InputStream:
            samplerate = 48000

            def __init__(self, *, callback, blocksize, **kwargs):
                self.callback = callback
                self.blocksize = blocksize

            def __enter__(self):
                for packet in np.split(samples, 3):
                    status = SimpleNamespace(input_overflow=False)
                    self.callback(packet, len(packet), None, status)
                return self

            def __exit__(self, *_args):
                pass

        sounddevice = SimpleNamespace(InputStream=InputStream)
        with open_microphone_stream(sounddevice, 23, 48000) as (read, rate):
            captured = np.concatenate((read(512), read(512), read(416)))
        self.assertEqual(rate, 48000)
        np.testing.assert_array_equal(captured, samples)

    def test_quiet_audio_boost_is_bounded_and_preserves_format(self):
        original = make_wav([0, 500, -1000, 250], rate=48000)
        rate, samples = unpack(boost_quiet_wav(original))
        self.assertEqual(rate, 48000)
        self.assertEqual(samples.tolist(), [0, 3000, -6000, 1500])
        self.assertEqual(unpack(original)[1].tolist(), [0, 500, -1000, 250])

    def test_loud_and_silent_audio_are_not_boosted(self):
        for samples in ([0, 20000, -32768], [0, 1, -1]):
            original = make_wav(samples)
            self.assertEqual(boost_quiet_wav(original), original)

    def test_prespeech_buffer_has_the_same_duration_at_both_sample_rates(self):
        for rate in (16000, 48000):
            worker = AudioCaptureWorker()
            worker.set_manual_finish(True)
            reads = [0]

            class Stream:
                def read(self, count):
                    reads[0] += 1
                    if reads[0] == 150:
                        worker.finish()
                    level = 0 if reads[0] <= 100 else 2000
                    return np.full((count, 1), level, dtype=np.int16)

            with patch("desktop_agent.platform.windows.audio_capture.open_microphone_stream", return_value=nullcontext((Stream().read, rate))), \
                 patch("desktop_agent.platform.windows.audio_capture.resolve_input_device_index", return_value=0), \
                 patch("desktop_agent.platform.windows.audio_capture.supported_input_sample_rate", return_value=rate):
                audio = worker._record_utterance()
            _, samples = unpack(audio)
            leading_silence = int(np.flatnonzero(samples)[0]) / rate
            self.assertGreaterEqual(leading_silence, 0.70)
            self.assertLessEqual(leading_silence, 0.77)

    def test_live_capture_retains_quiet_audio_even_if_local_vad_misses_it(self):
        worker = AudioCaptureWorker()
        worker.set_manual_finish(True)
        worker.set_live_transcription(True)
        reads = [0]

        class Stream:
            def read(self, count):
                reads[0] += 1
                if reads[0] == 30:
                    worker.finish()
                return np.full((count, 1), 100, dtype=np.int16)

        with patch("desktop_agent.platform.windows.audio_capture.open_microphone_stream", return_value=nullcontext((Stream().read, 16000))), \
             patch("desktop_agent.platform.windows.audio_capture.resolve_input_device_index", return_value=0), \
             patch("desktop_agent.platform.windows.audio_capture.supported_input_sample_rate", return_value=16000):
            audio = worker._record_utterance()
        self.assertFalse(worker.speech_detected)
        _, samples = unpack(audio)
        self.assertEqual(len(samples), 30 * 512)
        self.assertTrue(np.all(samples == 100))
