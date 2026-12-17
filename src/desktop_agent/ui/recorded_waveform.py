"""Compact, non-playable waveform summaries for recorded voice messages."""

import io
import wave

import numpy as np
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPen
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
        self._muted_color = None
        self._progress = 0.0
        self.setObjectName("recordedVoiceWaveform")
        self.setAccessibleName(translate("Recorded voice waveform"))
        self.setMinimumWidth(180)
        self.setFixedHeight(28)

    def set_color(self, color: str) -> None:
        self._color = QColor(color)
        self.update()

    def set_peaks(self, peaks) -> None:
        self._peaks = tuple(peaks)
        self.update()

    def set_playback_colors(self, active: str, muted: str) -> None:
        self._color = QColor(active)
        self._muted_color = QColor(muted)
        self.update()

    def set_progress(self, progress: float) -> None:
        self._progress = min(1.0, max(0.0, progress))
        self.update()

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
            if self._muted_color is not None:
                painter.setBrush(self._color if index * spacing < self.width() * self._progress else self._muted_color)
            painter.drawRoundedRect(QRectF(index * spacing, (self.height() - height) / 2, bar_width, height), 1, 1)
        if self._muted_color is not None:
            painter.setPen(QPen(self._color, 1.5))
            x = min(self.width() - 1.0, max(1.0, self.width() * self._progress))
            painter.drawLine(QPointF(x, 1), QPointF(x, self.height() - 1))
        painter.end()
