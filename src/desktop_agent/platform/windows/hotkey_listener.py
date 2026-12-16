"""Listen for the configured activation gesture without recording other keys."""

import time

from pynput import keyboard
from PySide6.QtCore import QObject, QTimer, Signal, Slot


class DoubleLeftCtrlHotkey(QObject):
    """Listen for the selected Ctrl activation and the double-tap cancel gesture."""

    activated = Signal()
    cancelled = Signal()
    control_pressed = Signal()
    control_released = Signal()
    control_chord = Signal()
    escape_pressed = Signal()
    _key_pressed = Signal(object)
    _key_released = Signal(object)

    def __init__(self, gesture_provider=None) -> None:
        super().__init__()
        self._listener: keyboard.Listener | None = None
        self._left_ctrl_down = False
        self._last_left_ctrl_release: float | None = None
        self._double_tap_window_seconds = 0.4
        self._gesture_provider = gesture_provider or (lambda: "double-left-ctrl")
        self._hold_timer = QTimer(self)
        self._hold_timer.setSingleShot(True)
        self._hold_timer.setInterval(700)
        self._hold_timer.timeout.connect(self._activate_hold)
        self._hold_triggered = False
        self._chord_used = False
        self._key_pressed.connect(self._process_press)
        self._key_released.connect(self._process_release)

    def start(self) -> None:
        """Start the low-scope listener if it is not already running."""
        if self._listener is not None and self._listener.is_alive():
            return
        self._listener = keyboard.Listener(
            on_press=self._on_press,
            on_release=self._on_release,
        )
        self._listener.start()

    def stop(self) -> None:
        """Stop the listener during application shutdown."""
        listener, self._listener = self._listener, None
        self._hold_timer.stop()
        if listener is None:
            return
        listener.stop()
        if listener.is_alive():
            listener.join(timeout=1.0)

    def _on_press(self, key: keyboard.Key | keyboard.KeyCode | None) -> None:
        self._key_pressed.emit(key if key in (keyboard.Key.ctrl_l, keyboard.Key.esc) else None)

    def _on_release(self, key: keyboard.Key | keyboard.KeyCode | None) -> None:
        if key == keyboard.Key.ctrl_l:
            self._key_released.emit(key)

    @Slot(object)
    def _process_press(self, key: object) -> None:
        if key == keyboard.Key.esc:
            self.escape_pressed.emit()
        if key != keyboard.Key.ctrl_l:
            if self._left_ctrl_down:
                self._chord_used = True
                self._hold_timer.stop()
                self._last_left_ctrl_release = None
                self.control_chord.emit()
            return
        if self._left_ctrl_down:
            return
        self._left_ctrl_down = True
        self._hold_triggered = False
        self._chord_used = False
        now = time.monotonic()
        previous_release = self._last_left_ctrl_release
        self._last_left_ctrl_release = None
        mode = self._gesture_provider()
        if (
            previous_release is not None
            and now - previous_release <= self._double_tap_window_seconds
        ):
            self._hold_timer.stop()
            if mode == "double-left-ctrl":
                self.activated.emit()
            elif mode == "hold-left-ctrl":
                self.cancelled.emit()
            self._chord_used = True
        elif mode == "hold-left-ctrl":
            self._hold_timer.start()
        self.control_pressed.emit()

    @Slot()
    def _activate_hold(self) -> None:
        if (
            self._left_ctrl_down
            and not self._chord_used
            and not self._hold_triggered
            and self._gesture_provider() == "hold-left-ctrl"
        ):
            self._hold_triggered = True
            self.activated.emit()

    @Slot(object)
    def _process_release(self, key: object) -> None:
        if key != keyboard.Key.ctrl_l or not self._left_ctrl_down:
            return
        self._hold_timer.stop()
        self._left_ctrl_down = False
        self._last_left_ctrl_release = (
            None if self._hold_triggered or self._chord_used else time.monotonic()
        )
        self.control_released.emit()

    @Slot()
    def mark_pointer_gesture(self) -> None:
        if self._left_ctrl_down:
            self._chord_used = True
            self._last_left_ctrl_release = None
            self._hold_timer.stop()
