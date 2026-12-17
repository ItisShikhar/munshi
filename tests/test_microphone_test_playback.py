"""Microphone tests retain local recordings for playback after stopping."""

import io
import os
import sys
import types
import unittest
import wave
from contextlib import nullcontext
from unittest.mock import patch

import numpy as np

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication

from desktop_agent.platform.windows.audio_level_monitor import AudioLevelWorker
from desktop_agent.ui.microphone_level_meter import MicrophoneLevelMeter
from desktop_agent.ui.microphone_test_playback import MicrophonePlaybackWorker
from desktop_agent.ui.settings_controls import SettingsTertiaryIconButton


class FakeWorker(QObject):
    ready = Signal()
    level_changed = Signal(int)
    failed = Signal(str)
    recorded = Signal(bytes)
    finished = Signal()

    def __init__(self):
        super().__init__()
        self.running = False

    def isRunning(self):
        return self.running

    def start(self):
        self.running = True
        self.ready.emit()

    def stop(self):
        self.running = False


class MicrophoneTestPlaybackTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_worker_saves_exact_input_in_memory_on_stop(self):
        worker = AudioLevelWorker()
        recorded = []
        worker.recorded.connect(recorded.append)
        samples = np.array([[100], [-500], [200]], dtype=np.int16)

        class Stream:
            def read(self, _frames):
                worker.stop()
                return samples

        with patch("desktop_agent.platform.windows.audio_level_monitor.open_microphone_stream", return_value=nullcontext((Stream().read, 48000))), \
             patch("desktop_agent.platform.windows.audio_level_monitor.resolve_input_device_index", return_value=0), \
             patch("desktop_agent.platform.windows.audio_level_monitor.supported_input_sample_rate", return_value=48000):
            worker._sample_levels()
        self.assertEqual(len(recorded), 1)
        with wave.open(io.BytesIO(recorded[0]), "rb") as audio:
            self.assertEqual(audio.getframerate(), 48000)
            self.assertEqual(audio.readframes(audio.getnframes()), samples.astype("<i2").tobytes())

    def test_preview_shows_after_recording_finishes(self):
        worker = FakeWorker()
        widget = MicrophoneLevelMeter(lambda: None, lambda _device: worker)
        widget._toggle_test()
        audio = io.BytesIO()
        with wave.open(audio, "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(16000)
            wav.writeframes(np.array([0, 1000, -2000], dtype="<i2").tobytes())
        worker.stop()
        worker.recorded.emit(audio.getvalue())
        worker.finished.emit()
        self.assertFalse(widget.preview.isHidden())
        self.assertFalse(widget.boost_controls.isHidden())
        self.assertFalse(widget.boost_switch.isChecked())
        self.assertIsInstance(widget.play_button, SettingsTertiaryIconButton)
        self.assertEqual(widget.play_button.toolTip(), "Play recording")
        widget._playback_worker = object()
        widget._update_play_button()
        self.assertEqual(widget.play_button._icon_name, "pause")
        self.assertEqual(widget.play_button.toolTip(), "Pause playback")
        widget._playback_worker = None
        self.assertEqual(widget._recording, audio.getvalue())
        self.assertTrue(widget.waveform._peaks)
        widget._on_playback_position(3.0, 4.0)
        self.assertEqual(widget.waveform._progress, 0.75)
        self.assertEqual(widget.playback_time.text(), "0:03 / 0:04")
        widget.close()

    def test_playback_boosts_quiet_samples_and_uses_windows_default_output(self):
        data = io.BytesIO()
        samples = np.array([200, -400, 100], dtype="<i2")
        with wave.open(data, "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(16000)
            wav.writeframes(samples.tobytes())
        output = []

        options = []

        class Stream:
            def __init__(self, **kwargs):
                options.append(kwargs)

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                pass

            def write(self, block):
                output.extend(block.flatten().tolist())

        sounddevice = types.SimpleNamespace(
            OutputStream=Stream,
            query_hostapis=lambda: [{"name": "Windows WASAPI", "default_output_device": 7}],
            check_output_settings=lambda **_kwargs: None,
        )
        worker = MicrophonePlaybackWorker(data.getvalue(), boost_enabled=True)
        positions = []
        worker.position_changed.connect(lambda position, duration: positions.append((position, duration)))
        with patch.dict(sys.modules, {"sounddevice": sounddevice}):
            worker.run()
        self.assertEqual(output, np.repeat(samples * 20, 2).tolist())
        self.assertEqual(options[0]["device"], 7)
        self.assertEqual(options[0]["channels"], 2)
        self.assertEqual(positions[0], (0.0, 3 / 16000))
        self.assertEqual(positions[-1], (3 / 16000, 3 / 16000))
        output.clear()
        unprocessed = MicrophonePlaybackWorker(data.getvalue())
        with patch.dict(sys.modules, {"sounddevice": sounddevice}):
            unprocessed.run()
        self.assertEqual(output, np.repeat(samples, 2).tolist())

    def test_boost_switch_takes_effect_during_playback(self):
        data = io.BytesIO()
        with wave.open(data, "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(16000)
            wav.writeframes(np.full(2048, 100, dtype="<i2").tobytes())
        worker = MicrophonePlaybackWorker(data.getvalue())
        output = []

        class Stream:
            def __init__(self, **_kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                pass

            def write(self, block):
                output.append(block.copy())
                worker.set_boost_enabled(True)

        sounddevice = types.SimpleNamespace(
            OutputStream=Stream,
            query_hostapis=lambda: [],
        )
        with patch.dict(sys.modules, {"sounddevice": sounddevice}):
            worker.run()
        self.assertTrue(np.all(output[0] == 100))
        self.assertTrue(np.all(output[1] == 2000))

    def test_pause_and_resume_preserve_playback_state(self):
        worker = MicrophonePlaybackWorker(b"")
        self.assertTrue(worker._resume_requested.is_set())
        worker.pause()
        self.assertFalse(worker._resume_requested.is_set())
        worker.resume()
        self.assertTrue(worker._resume_requested.is_set())
        worker.pause()
        worker.stop()
        self.assertTrue(worker._stop_requested.is_set())
        self.assertTrue(worker._resume_requested.is_set())
