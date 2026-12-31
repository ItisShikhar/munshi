"""Estimate utterance endpoints from audio cadence and the current ASR hypothesis."""

from collections import deque
from enum import Enum
from time import monotonic


class Endpoint(Enum):
    SEND = "send"
    CHECK_FINAL = "check_final"
    REVIEW = "review"


_TERMINAL_MARKS = ".!?。！？।॥؟"


def transcript_boundary(text: str) -> str:
    tail = text.rstrip().rstrip("\"'”’»」』）)]").rstrip()
    if not tail:
        return "unknown"
    if tail.endswith(("...", "…", ",", "،", "、", "，", ":", "：", ";", "；", "\u2013", "\u2014", "-")):
        return "open"
    return "terminal" if tail[-1] in _TERMINAL_MARKS else "unknown"


def permits_automatic_send(endpoint: Endpoint | None, finalized: str, partial: str) -> bool:
    if endpoint is None:
        return True
    if not finalized or endpoint is Endpoint.REVIEW:
        return False
    boundary = transcript_boundary(finalized)
    if boundary == "terminal":
        return True
    if endpoint is not Endpoint.SEND or boundary != "unknown":
        return False
    final_words = finalized.casefold().rstrip(_TERMINAL_MARKS).split()
    partial_words = partial.casefold().rstrip(_TERMINAL_MARKS).split()
    return final_words == partial_words


class SpeechEndpoint:
    """Use independent timing, energy and transcript cues, with a draft fallback."""

    _TERMINAL_PAUSE = 5.8
    _SOFT_PAUSE = 6.4
    _REVIEW_PAUSE = 8.0
    _MAX_PACE_PAUSE = 7.8
    _REVISION_GUARD = 0.9

    def __init__(self) -> None:
        self._hypothesis = ("", 0.0)
        self._speech_start: float | None = None
        self._silence_start: float | None = None
        self._last_resume = 0.0
        self._recent_pauses: deque[float] = deque(maxlen=5)
        self._tail: deque[float] = deque(maxlen=12)

    def update_transcript(self, text: str, now: float | None = None) -> None:
        normalized = " ".join(text.split())
        if normalized != self._hypothesis[0]:
            self._hypothesis = normalized, monotonic() if now is None else now

    def observe(self, now: float, *, voiced: bool, level: float) -> Endpoint | None:
        if voiced:
            if self._speech_start is None:
                self._speech_start = now
            if self._silence_start is not None:
                gap = now - self._silence_start
                if gap >= 0.30:
                    self._recent_pauses.append(gap)
                    self._tail.clear()
                if gap >= 0.60:
                    self._last_resume = now
                self._silence_start = None
            self._tail.append(level)
            return None
        if self._speech_start is None:
            return None
        if self._silence_start is None:
            self._silence_start = now
            return None

        silence = now - self._silence_start
        pace = min(self._MAX_PACE_PAUSE, max(self._recent_pauses, default=0.0) + 1.2)
        text, revised_at = self._hypothesis
        boundary = transcript_boundary(text)
        stable = now - revised_at >= self._REVISION_GUARD
        current = revised_at >= self._last_resume
        spoken_time = self._silence_start - self._speech_start
        if boundary == "terminal" and stable and current:
            pause = self._TERMINAL_PAUSE if spoken_time >= 1.0 and self._voice_settled() else self._SOFT_PAUSE
            if silence >= max(pause, pace):
                return Endpoint.SEND
        if (
            text and boundary == "unknown" and stable and current
            and silence >= max(self._SOFT_PAUSE, pace) and self._voice_settled()
        ):
            return Endpoint.CHECK_FINAL
        if silence >= self._REVIEW_PAUSE:
            if not stable and silence < self._REVIEW_PAUSE + self._REVISION_GUARD:
                return None
            return Endpoint.REVIEW if text and current else Endpoint.CHECK_FINAL
        return None

    def _voice_settled(self) -> bool:
        levels = list(self._tail)
        if len(levels) < 8:
            return False
        return sum(levels[-3:]) / 3 <= max(levels[:-3]) * 0.55
