"""Small Settings control for checking a microphone input level locally."""

import io
import wave
from collections.abc import Callable

from PySide6.QtCore import QEvent, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPalette
from pyside6_shadcn_widgets.components import Switch as ShadcnSwitch
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QSizePolicy,
    QStyle,
    QStyleOptionButton,
    QVBoxLayout,
    QWidget,
)

from desktop_agent.domain.audio_device import AudioInputDevice
from desktop_agent.i18n import translate
from desktop_agent.ui.design_tokens import CONTROL_SIZE, SPACING
from desktop_agent.ui.settings_controls import SettingsButton, SettingsTertiaryIconButton
from desktop_agent.ui.microphone_test_playback import MicrophonePlaybackWorker
from desktop_agent.ui.recorded_waveform import RecordedWaveform, waveform_peaks
from desktop_agent.ui.theme import feature_color


class _SegmentedInputLevel(QProgressBar):
    """Display the live microphone level while retaining Qt's accessible value."""

    def __init__(self) -> None:
        super().__init__()
        self.setRange(0, 100)
        self.setValue(0)
        self.setTextVisible(False)
        self.setAccessibleName(translate("Microphone input level"))
        self.setMinimumWidth(100)
        self.setFixedHeight(CONTROL_SIZE.microphone_meter_height)

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        dark = self.palette().color(QPalette.ColorRole.Window).lightness() < 128
        active_color = QColor(feature_color("meter_active", dark))
        inactive_color = QColor(feature_color("meter_inactive", dark))
        count = 20
        gap = 3
        width = (self.width() - gap * (count - 1)) / count
        height = 10
        top = (self.height() - height) / 2
        active_count = (max(0, self.value()) * count + 99) // 100
        for index in range(count):
            x = index * (width + gap)
            if self.isRightToLeft():
                x = self.width() - width - x
            painter.setBrush(active_color if index < active_count else inactive_color)
            painter.drawRoundedRect(QRectF(x, top, width, height), 2, 2)


class _TestStatusLabel(QLabel):
    """Reserve one line, with the full message available on hover."""

    def __init__(self) -> None:
        super().__init__()
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)

    def sizeHint(self) -> QSize:
        self.ensurePolished()
        return QSize(0, self.fontMetrics().height())

    def minimumSizeHint(self) -> QSize:
        return self.sizeHint()

    def setText(self, text: str) -> None:
        super().setText(text)
        self.setToolTip(text)

    def paintEvent(self, event) -> None:
        rect = self.contentsRect()
        message = self.fontMetrics().elidedText(
            " ".join(self.text().splitlines()), Qt.TextElideMode.ElideRight, rect.width()
        )
        with QPainter(self) as painter:
            self.style().drawItemText(
                painter,
                rect,
                int(Qt.AlignmentFlag.AlignLeading | Qt.AlignmentFlag.AlignVCenter),
                self.palette(),
                self.isEnabled(),
                message,
                QPalette.ColorRole.WindowText,
            )


class _MicrophoneTestButton(SettingsButton):
    """Size the button for both labels so it never moves the meter."""

    def __init__(self) -> None:
        super().__init__(translate("Test microphone"))
        self._idle_text = self.text()
        self._running_text = translate("Stop test")

    def show_running(self, running: bool) -> None:
        self.setText(self._running_text if running else self._idle_text)

    def sizeHint(self) -> QSize:
        self.ensurePolished()
        option = QStyleOptionButton()
        self.initStyleOption(option)
        option.text = max(
            (self._idle_text, self._running_text),
            key=option.fontMetrics.horizontalAdvance,
        )
        text_size = option.fontMetrics.size(int(Qt.TextFlag.TextShowMnemonic), option.text)
        return self.style().sizeFromContents(
            QStyle.ContentsType.CT_PushButton, option, text_size, self
        )


class MicrophoneLevelMeter(QWidget):
    """Record a bounded local microphone test and allow its playback."""

    running_changed = Signal(bool)

    def __init__(
        self,
        device_provider: Callable[[], AudioInputDevice | None],
        worker_factory: Callable[[AudioInputDevice | None], object] | None = None,
        parent: QWidget | None = None,
        *,
        switch_factory=None,
    ) -> None:
        super().__init__(parent)
        self._device_provider = device_provider
        self._worker_factory = worker_factory
        self._worker: object | None = None
        self._stop_requested = False
        self._worker_error: str | None = None
        self._recording: bytes | None = None
        self._playback_worker = None
        self._playback_paused = False

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(SPACING.icon_gap)

        controls = QHBoxLayout()
        controls.setSpacing(SPACING.medium)
        self.level_bar = _SegmentedInputLevel()
        controls.addWidget(self.level_bar, 1)
        self.test_button = _MicrophoneTestButton()
        self.test_button.setEnabled(worker_factory is not None)
        self.test_button.clicked.connect(self._toggle_test)
        controls.addWidget(self.test_button)
        root.addLayout(controls)

        self.status_label = _TestStatusLabel()
        self.status_label.setObjectName("settingsNote")
        if worker_factory is None:
            self.status_label.setText(translate("Microphone testing is unavailable."))
        root.addWidget(self.status_label)
        self.preview = QWidget()
        preview_layout = QHBoxLayout(self.preview)
        preview_layout.setContentsMargins(0, 0, 0, 0)
        preview_layout.setSpacing(SPACING.medium)
        self.waveform = RecordedWaveform((), feature_color("meter_active", True))
        preview_layout.addWidget(self.waveform, 1)
        self.playback_time = QLabel("0:00 / 0:00")
        self.playback_time.setObjectName("settingsNote")
        preview_layout.addWidget(self.playback_time)
        self.play_button = SettingsTertiaryIconButton("play", translate("Play recording"))
        self.play_button.clicked.connect(self._toggle_playback)
        preview_layout.addWidget(self.play_button)
        self.preview.hide()
        root.addWidget(self.preview)

        self.boost_controls = QWidget()
        boost_layout = QHBoxLayout(self.boost_controls)
        boost_layout.setContentsMargins(0, 0, 0, 0)
        boost_layout.setSpacing(SPACING.compact)
        self.boost_label = QLabel(translate("Auto volume boost"))
        self.boost_label.setObjectName("settingsNote")
        boost_layout.addWidget(self.boost_label)
        boost_layout.addStretch(1)
        self.boost_switch = switch_factory("Auto volume boost") if switch_factory else ShadcnSwitch()
        self.boost_switch.setAccessibleName(translate("Auto volume boost"))
        self.boost_switch.setChecked(False)
        self.boost_switch.toggled.connect(self._set_playback_boost)
        boost_layout.addWidget(self.boost_switch)
        self.boost_controls.hide()
        root.addWidget(self.boost_controls)
        self._update_waveform_color()

    def _update_play_button(self) -> None:
        playing = self._playback_worker is not None and not self._playback_paused
        self.play_button.set_icon_name("pause" if playing else "play")
        label = translate("Pause playback" if playing else "Play recording")
        self.play_button.setToolTip(label)

    def _update_waveform_color(self) -> None:
        dark = self.palette().color(QPalette.ColorRole.Window).lightness() < 128
        self.waveform.set_playback_colors(feature_color("meter_active", dark), feature_color("meter_inactive", dark))
        self._update_play_button()

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() == QEvent.Type.PaletteChange and hasattr(self, "waveform"):
            self._update_waveform_color()

    def _on_recorded(self, recording: bytes) -> None:
        self._recording = recording
        self.waveform.set_peaks(waveform_peaks(recording))
        try:
            with wave.open(io.BytesIO(recording), "rb") as audio:
                duration = audio.getnframes() / audio.getframerate()
        except (EOFError, OSError, ValueError, wave.Error, ZeroDivisionError):
            duration = 0.0
        self._on_playback_position(0.0, duration)
        self.preview.show()
        self.boost_controls.show()

    def _set_playback_boost(self, enabled: bool) -> None:
        if self._playback_worker is not None:
            self._playback_worker.set_boost_enabled(enabled)

    def _on_playback_position(self, position: float, duration: float) -> None:
        self.waveform.set_progress(position / duration if duration > 0 else 0)
        def format_time(seconds):
            minutes, seconds = divmod(max(0, int(seconds)), 60)
            return f"{minutes}:{seconds:02}"
        self.playback_time.setText(f"{format_time(position)} / {format_time(duration)}")

    def _toggle_playback(self) -> None:
        if self._playback_worker is not None:
            if self._playback_paused:
                self._playback_worker.resume()
                self._playback_paused = False
            else:
                self._playback_worker.pause()
                self._playback_paused = True
            self._update_play_button()
            return
        if self._recording is None:
            return
        worker = MicrophonePlaybackWorker(self._recording, self, boost_enabled=self.boost_switch.isChecked())
        self._playback_worker = worker
        self._playback_paused = False
        self._update_play_button()
        worker.failed.connect(lambda message: self.status_label.setText(translate(message)))
        worker.position_changed.connect(self._on_playback_position)
        worker.finished.connect(self._playback_finished)
        worker.finished.connect(worker.deleteLater)
        worker.start()

    def _playback_finished(self) -> None:
        self._playback_worker = None
        self._playback_paused = False
        self._update_play_button()

    def hideEvent(self, event) -> None:
        if self._playback_worker is not None:
            self._playback_worker.stop()
        super().hideEvent(event)

    def is_running(self) -> bool:
        """Return whether the input stream is open for the local meter."""
        return self._worker is not None and self._worker.isRunning()

    def stop(self) -> None:
        """Request a safe stop before the owning Settings window closes."""
        if self._worker is not None and self._worker.isRunning():
            self._stop_requested = True
            self._worker.stop()

    def stop_and_wait(self, timeout_milliseconds: int) -> bool:
        """Stop the worker and wait briefly before the owning window is destroyed."""
        if self._playback_worker is not None:
            self._playback_worker.stop()
            if not self._playback_worker.wait(timeout_milliseconds):
                return False
        worker = self._worker
        if worker is None or not worker.isRunning():
            return True
        self.stop()
        return worker.wait(timeout_milliseconds)

    def _toggle_test(self) -> None:
        if self._worker_factory is None:
            return
        if self.is_running():
            self.stop()
            self.status_label.setText(translate("Stopping microphone test..."))
            self.test_button.setEnabled(False)
            return

        try:
            device = self._device_provider()
        except ValueError as exc:
            self.status_label.setText(translate(str(exc)))
            return

        self._stop_requested = False
        self._worker_error = None
        if self._playback_worker is not None:
            self._playback_worker.stop()
        self._recording = None
        self.preview.hide()
        self.boost_controls.hide()
        self.level_bar.setValue(0)
        self.status_label.setText(translate("Opening microphone..."))
        self.test_button.show_running(True)

        worker = self._worker_factory(device)
        self._worker = worker
        worker.ready.connect(self._on_ready)
        worker.level_changed.connect(self.level_bar.setValue)
        worker.failed.connect(self._on_failed)
        worker.recorded.connect(self._on_recorded)
        worker.finished.connect(self._on_finished)
        worker.finished.connect(worker.deleteLater)
        self.running_changed.emit(True)
        worker.start()

    def _on_ready(self) -> None:
        self.status_label.setText(translate("Speak now. Stops after 10 seconds."))

    def _on_failed(self, message: str) -> None:
        self._worker_error = message

    def _on_finished(self) -> None:
        self._worker = None
        self.level_bar.setValue(0)
        self.test_button.setEnabled(True)
        self.test_button.show_running(False)
        self.running_changed.emit(False)
        if self._worker_error is not None:
            self.status_label.setText(translate(self._worker_error))
        elif self._stop_requested:
            self.status_label.setText(translate("Microphone test stopped."))
        else:
            self.status_label.setText(translate("Test complete."))
        self._stop_requested = False
