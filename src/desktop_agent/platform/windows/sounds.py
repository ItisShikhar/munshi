"""Play short bundled feedback cues without blocking the interface."""

import logging
import os
from pathlib import Path

_SOUNDS = {
    "error": "error_1_11labs.wav",
    "completed": "deactivation.wav",
    "permission": "permission_1_11labs.wav",
}


def play_feedback_sound(cue: str) -> None:
    """Play a known cue on Windows; a missing sound must not interrupt a task."""
    if os.name != "nt" or cue not in _SOUNDS:
        return
    sound = Path(__file__).resolve().parents[2] / "assets" / "sounds" / _SOUNDS[cue]
    try:
        import winsound

        winsound.PlaySound(
            str(sound), winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT
        )
    except (OSError, RuntimeError):
        logging.getLogger(__name__).warning("Could not play feedback sound: %s", cue)
