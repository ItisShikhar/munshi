"""Bounded Unicode keyboard input for the focused Windows application."""

import ctypes
import os
import time
import unicodedata
from ctypes import wintypes

from desktop_agent.domain.desktop_action import TextEditMode
from desktop_agent.domain.text_limits import MAX_DESKTOP_TEXT_CHARACTERS


class _KeyboardInput(ctypes.Structure):
    _fields_ = (
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    )


class _MouseInput(ctypes.Structure):
    _fields_ = (
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    )


class _HardwareInput(ctypes.Structure):
    _fields_ = (
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    )


class _InputUnion(ctypes.Union):
    # INPUT is a tagged union. Its size must cover MOUSEINPUT even when this
    # caller only sends KEYBDINPUT events.
    _fields_ = (
        ("mi", _MouseInput),
        ("ki", _KeyboardInput),
        ("hi", _HardwareInput),
    )


class _Input(ctypes.Structure):
    _anonymous_ = ("union",)
    _fields_ = (("type", wintypes.DWORD), ("union", _InputUnion))


_EXPECTED_INPUT_SIZES_BY_POINTER_SIZE = {4: 28, 8: 40}
_POINTER_SIZE = ctypes.sizeof(ctypes.c_void_p)
try:
    _EXPECTED_INPUT_SIZE = _EXPECTED_INPUT_SIZES_BY_POINTER_SIZE[_POINTER_SIZE]
except KeyError as exc:
    raise RuntimeError(f"Unsupported Windows pointer size: {_POINTER_SIZE} bytes.") from exc
if ctypes.sizeof(_Input) != _EXPECTED_INPUT_SIZE:
    raise RuntimeError(
        f"Windows INPUT structure has invalid size {ctypes.sizeof(_Input)}; "
        f"expected {_EXPECTED_INPUT_SIZE}."
    )


class WindowsTextInputError(OSError):
    """Describe a partial SendInput failure without including typed content."""

    def __init__(self, error_code: int, characters_sent: int, *, input_may_be_partial: bool = False) -> None:
        super().__init__(error_code, "Windows rejected simulated keyboard input.")
        self.characters_sent = characters_sent
        self.input_may_be_partial = input_may_be_partial or characters_sent > 0


class WindowsTextInput:
    """Send user-authorized text as paced Unicode keystrokes, without clipboard use."""

    _INPUT_KEYBOARD = 1
    _KEYEVENTF_KEYUP = 0x0002
    _KEYEVENTF_UNICODE = 0x0004
    _VK_CONTROL = 0x11
    _VK_A = 0x41
    _VK_HOME = 0x24
    _VK_END = 0x23
    _VK_RETURN = 0x0D
    _KEY_MODIFIERS = {"CTRL": 0x11, "ALT": 0x12, "SHIFT": 0x10, "WIN": 0x5B}
    _KEY_SPECIALS = {
        "ENTER": 0x0D,
        "ESC": 0x1B,
        "ESCAPE": 0x1B,
        "TAB": 0x09,
        "BACKSPACE": 0x08,
        "DELETE": 0x2E,
        "INSERT": 0x2D,
        "HOME": 0x24,
        "END": 0x23,
        "PAGEUP": 0x21,
        "PAGEDOWN": 0x22,
        "SPACE": 0x20,
        "UP": 0x26,
        "DOWN": 0x28,
        "LEFT": 0x25,
        "RIGHT": 0x27,
    }
    _SHORT_TEXT_LIMIT = 12
    _MAX_TEXT_LENGTH = MAX_DESKTOP_TEXT_CHARACTERS
    _SHORT_TEXT_DURATION_SECONDS = 0.5
    _LONG_TEXT_DURATION_CAP_SECONDS = 3.0
    _DURATION_PER_CHARACTER_SECONDS = 0.03
    _LONG_TEXT_FEEDBACK_INTERVAL_SECONDS = 0.1
    _SHORT_TEXT_FEEDBACK_LIMIT = 120

    def __init__(self) -> None:
        if os.name != "nt":
            raise OSError("Windows keyboard input is only available on Windows.")
        self._user32 = ctypes.WinDLL("user32", use_last_error=True)
        self._send_input = self._user32.SendInput
        self._send_input.argtypes = (wintypes.UINT, ctypes.POINTER(_Input), ctypes.c_int)
        self._send_input.restype = wintypes.UINT
        self._action_feedback = None

    def set_action_feedback(self, callback) -> None:
        self._action_feedback = callback

    def set_action_approval(self, callback) -> None:
        self._action_approval = callback

    def _approve_action(self, title: str, detail: str) -> None:
        callback = getattr(self, "_action_approval", None)
        if callback is not None:
            callback(title, detail)

    def _show_keys(self, keys: list[str]) -> None:
        callback = getattr(self, "_action_feedback", None)
        if callback is not None:
            callback(keys)

    def type_text(self, text: str, *, mode: TextEditMode = TextEditMode.UPDATE, preflight=None) -> int:
        """Apply request text to the focused field using update, append, or prepend.

        Short terms complete in at most 0.5 seconds. Longer input is paced to finish
        within approximately 3 seconds, excluding Windows scheduling delays.
        """
        if not isinstance(text, str) or not text or len(text) > self._MAX_TEXT_LENGTH:
            raise ValueError(f"Text input must contain between 1 and {self._MAX_TEXT_LENGTH:,} characters.")
        if any(unicodedata.category(character) == "Cc" and character not in "\n\r\t" for character in text):
            raise ValueError("Text input supports line breaks and tabs, but not other control characters.")

        self._approve_action("Type text", text)
        if mode is TextEditMode.REPLACE_SELECTION and preflight is None:
            raise ValueError("selection_preflight_required")
        if preflight is not None:
            preflight()
        self._position_caret(mode)
        duration = (
            self._SHORT_TEXT_DURATION_SECONDS
            if len(text) <= self._SHORT_TEXT_LIMIT
            else min(
                self._LONG_TEXT_DURATION_CAP_SECONDS,
                len(text) * self._DURATION_PER_CHARACTER_SECONDS,
            )
        )
        interval = duration / max(1, len(text) - 1)
        sent_characters = 0
        next_feedback_at = 0.0
        for index, character in enumerate(text):
            encoded = character.encode("utf-16-le")
            code_units = (
                int.from_bytes(encoded[offset : offset + 2], "little")
                for offset in range(0, len(encoded), 2)
            )
            sent_units = 0
            for code_unit in code_units:
                inputs = (_Input * 2)(
                    _Input(
                        type=self._INPUT_KEYBOARD,
                        ki=_KeyboardInput(0, code_unit, self._KEYEVENTF_UNICODE, 0, 0),
                    ),
                    _Input(
                        type=self._INPUT_KEYBOARD,
                        ki=_KeyboardInput(
                            0,
                            code_unit,
                            self._KEYEVENTF_UNICODE | self._KEYEVENTF_KEYUP,
                            0,
                            0,
                        ),
                    ),
                )
                inserted = self._send_input(len(inputs), inputs, ctypes.sizeof(_Input))
                if inserted != len(inputs):
                    raise WindowsTextInputError(
                        ctypes.get_last_error(),
                        sent_characters,
                        input_may_be_partial=sent_units > 0 or inserted > 0,
                    )
                sent_units += 1
            sent_characters += 1
            now = time.monotonic()
            if (len(text) <= self._SHORT_TEXT_FEEDBACK_LIMIT or now >= next_feedback_at
                    or index + 1 == len(text)):
                self._show_keys([character])
                next_feedback_at = now + self._LONG_TEXT_FEEDBACK_INTERVAL_SECONDS
            if index + 1 < len(text):
                time.sleep(interval)
        return sent_characters

    def press_keys(self, keys: list[str], *, allow_plain_key: bool = False) -> list[str]:
        """Press a bounded key chord made only from named virtual keys."""
        if not isinstance(keys, list) or not 1 <= len(keys) <= 4:
            raise ValueError("A key chord must contain between one and four keys.")
        normalized = [key.strip().upper() if isinstance(key, str) else "" for key in keys]
        if any(not key for key in normalized) or len(set(normalized)) != len(normalized):
            raise ValueError("The key chord contains an empty or duplicate key.")
        modifiers = normalized[:-1]
        key_name = normalized[-1]
        if any(key not in self._KEY_MODIFIERS for key in modifiers):
            raise ValueError("Modifiers must come first in a key chord.")
        if key_name in self._KEY_MODIFIERS:
            raise ValueError("A key chord must end with a non-modifier key.")
        if (
            (len(key_name) == 1 and key_name.isalnum())
            and not allow_plain_key
            and not any(key in {"CTRL", "ALT", "WIN"} for key in modifiers)
        ):
            raise ValueError("Use text input for printable characters instead of press_keys.")
        virtual_key = self._virtual_key(key_name)
        self._approve_action("Press keys", " + ".join(normalized))
        held: list[int] = []
        try:
            for modifier in modifiers:
                code = self._KEY_MODIFIERS[modifier]
                self._send_virtual_key(code, key_up=False)
                held.append(code)
            self._send_virtual_key(virtual_key, key_up=False)
            held.append(virtual_key)
            self._send_virtual_key(virtual_key, key_up=True)
            held.pop()
        finally:
            for code in reversed(held):
                self._send_virtual_key(code, key_up=True)
        self._show_keys(normalized)
        return normalized

    @classmethod
    def _virtual_key(cls, name: str) -> int:
        if name in cls._KEY_SPECIALS:
            return cls._KEY_SPECIALS[name]
        if len(name) == 1 and ("A" <= name <= "Z" or "0" <= name <= "9"):
            return ord(name)
        if name.startswith("F") and name[1:].isdigit() and 1 <= int(name[1:]) <= 12:
            return 0x70 + int(name[1:]) - 1
        raise ValueError("The key name is not supported.")

    def submit_search(self) -> None:
        """Send Enter to the focused search field after the caller validates it."""
        self._approve_action("Press keys", "ENTER")
        self._send_virtual_key(self._VK_RETURN)
        self._send_virtual_key(self._VK_RETURN, key_up=True)
        self._show_keys(["ENTER"])

    def _position_caret(self, mode: TextEditMode) -> None:
        """Select existing field text or move to its edge before insertion."""
        if mode is TextEditMode.REPLACE_SELECTION:
            return
        if mode is TextEditMode.UPDATE:
            self._send_virtual_key(self._VK_CONTROL, key_up=False)
            try:
                self._send_virtual_key(self._VK_A, key_up=False)
            finally:
                self._send_virtual_key(self._VK_A, key_up=True)
                self._send_virtual_key(self._VK_CONTROL, key_up=True)
        elif mode is TextEditMode.APPEND:
            self._send_virtual_key(self._VK_CONTROL, key_up=False)
            try:
                try:
                    self._send_virtual_key(self._VK_END)
                finally:
                    self._send_virtual_key(self._VK_END, key_up=True)
            finally:
                self._send_virtual_key(self._VK_CONTROL, key_up=True)
        elif mode is TextEditMode.PREPEND:
            self._send_virtual_key(self._VK_CONTROL, key_up=False)
            try:
                try:
                    self._send_virtual_key(self._VK_HOME)
                finally:
                    self._send_virtual_key(self._VK_HOME, key_up=True)
            finally:
                self._send_virtual_key(self._VK_CONTROL, key_up=True)
        else:
            raise ValueError(f"Unsupported text edit mode: {mode!r}.")
        self._show_keys(
            {
                TextEditMode.UPDATE: ["CTRL", "A"],
                TextEditMode.APPEND: ["CTRL", "END"],
                TextEditMode.PREPEND: ["CTRL", "HOME"],
            }[mode]
        )

    def _send_virtual_key(self, virtual_key: int, *, key_up: bool = False) -> None:
        """Send one virtual key event and fail if Windows rejects it."""
        flags = self._KEYEVENTF_KEYUP if key_up else 0
        input_event = _Input(
            type=self._INPUT_KEYBOARD,
            ki=_KeyboardInput(virtual_key, 0, flags, 0, 0),
        )
        inserted = self._send_input(1, ctypes.byref(input_event), ctypes.sizeof(_Input))
        if inserted != 1:
            raise WindowsTextInputError(ctypes.get_last_error(), 0)
