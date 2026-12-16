"""Small Settings control for checking a microphone input level locally."""

from collections.abc import Callable

from PySide6.QtCore import QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPalette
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
from desktop_agent.ui.settings_controls import SettingsButton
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
    """Run an explicit, bounded microphone level check without recording audio."""

    running_changed = Signal(bool)

    def __init__(
        self,
        device_provider: Callable[[], AudioInputDevice | None],
        worker_factory: Callable[[AudioInputDevice | None], object] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._device_provider = device_provider
        self._worker_factory = worker_factory
        self._worker: object | None = None
        self._stop_requested = False
        self._worker_error: str | None = None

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
        self.level_bar.setValue(0)
        self.status_label.setText(translate("Opening microphone..."))
        self.test_button.show_running(True)

        worker = self._worker_factory(device)
        self._worker = worker
        worker.ready.connect(self._on_ready)
        worker.level_changed.connect(self.level_bar.setValue)
        worker.failed.connect(self._on_failed)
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
