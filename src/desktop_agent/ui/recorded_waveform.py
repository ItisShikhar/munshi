"""Compact, non-playable waveform summaries for recorded voice messages."""

import io
import wave

import numpy as np
from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QWidget

from desktop_agent.i18n import translate


def waveform_peaks(audio_wav: bytes, bars: int = 56) -> tuple[float, ...]:
    """Extract a bounded visual summary without retaining the recording."""
    try:
        with wave.open(io.BytesIO(audio_wav), "rb") as source:
            if source.getsampwidth() != 2 or source.getnchannels() < 1:
                return ()
            channels = source.getnchannels()
            samples = np.frombuffer(source.readframes(source.getnframes()), dtype="<i2")
        if not samples.size or samples.size % channels:
            return ()
        frames = np.abs(samples.astype(np.int32).reshape(-1, channels)).max(axis=1)
        chunks = np.array_split(frames, min(bars, len(frames)))
        peaks = [float(chunk.max()) for chunk in chunks]
        maximum = max(peaks, default=0.0)
        return tuple(peak / maximum for peak in peaks) if maximum else tuple(0.0 for _ in peaks)
    except (EOFError, OSError, ValueError, wave.Error):
        return ()


class RecordedWaveform(QWidget):
    """Draw only a static audio shape; this widget has no playback controls."""

    def __init__(self, peaks, color: str, parent=None):
        super().__init__(parent)
        self._peaks = tuple(peaks)
        self._color = QColor(color)
        self.setObjectName("recordedVoiceWaveform")
        self.setAccessibleName(translate("Recorded voice waveform"))
        self.setMinimumWidth(180)
        self.setFixedHeight(28)

    def paintEvent(self, event):
        del event
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(self._color)
        peaks = self._peaks or (0.0,) * 40
        spacing = self.width() / max(1, len(peaks))
        bar_width = max(1.0, min(2.5, spacing * 0.55))
        for index, level in enumerate(peaks):
            height = max(2.0, min(1.0, level) * (self.height() - 4))
            painter.drawRoundedRect(QRectF(index * spacing, (self.height() - height) / 2, bar_width, height), 1, 1)
        painter.end()
