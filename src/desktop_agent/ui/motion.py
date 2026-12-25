"""Shared reduced-motion preference for decorative interface animation."""

import ctypes
import subprocess
import sys
from time import monotonic

# Named UI timings in milliseconds. Expression-specific mascot timing remains local.
PANE_TRANSITION_MS = 180
CHEVRON_DURATION_MS = 180
MODAL_DURATION_MS = 180
SCREENSHOT_TRANSITION_MS = 300
TOOLTIP_FADE_MS = 140
QUICK_INPUT_RELEASE_MS = 550
QUICK_INPUT_CONFIRMATION_MS = 260
QUICK_INPUT_FLING_LOOKAHEAD_SECONDS = 0.16
QUICK_INPUT_FLING_SAMPLE_SECONDS = 0.12
QUICK_INPUT_SPRING_DECAY = 10.5
QUICK_INPUT_SPRING_FREQUENCY = 18.0
QUICK_INPUT_BACKDROP_REFRESH_MS = 66
IN_APP_TOAST_FADE_MS = 180
IN_APP_TOAST_HOLD_MS = 2200

_preference = "system"
_checked_at = 0.0
_system_reduced = False


def set_motion_preference(value: str) -> None:
    global _preference, _checked_at
    _preference = value if value in {"system", "on", "off"} else "system"
    _checked_at = 0.0


def _system_reduce_motion() -> bool:
    if sys.platform == "win32":
        enabled = ctypes.c_int()
        try:
            ok = ctypes.windll.user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(enabled), 0)
            return bool(ok and not enabled.value)
        except (AttributeError, OSError):
            return False
    if sys.platform == "darwin":
        try:
            from AppKit import NSWorkspace

            return bool(NSWorkspace.sharedWorkspace().accessibilityDisplayShouldReduceMotion())
        except (ImportError, AttributeError):
            try:
                result = subprocess.run(
                    ["defaults", "read", "com.apple.universalaccess", "reduceMotion"],
                    capture_output=True,
                    text=True,
                    timeout=1,
                    check=False,
                )
                return result.returncode == 0 and result.stdout.strip().lower() in {"1", "true"}
            except (OSError, subprocess.SubprocessError):
                return False
    return False


def reduce_motion() -> bool:
    global _checked_at, _system_reduced
    if _preference != "system":
        return _preference == "on"
    now = monotonic()
    if not _checked_at or now - _checked_at >= 1:
        _system_reduced = _system_reduce_motion()
        _checked_at = now
    return _system_reduced
