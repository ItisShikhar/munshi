"""Conservative checks for transcription output that is not usable speech."""

import re


_SOUND_ANNOTATION = re.compile(
    r"^(?:\*\s*(?:thud|noise|music|silence|inaudible|unintelligible|static)\s*\*"
    r"|\[\s*(?:thud|noise|music|silence|inaudible|unintelligible|static)\s*\]"
    r"|\(\s*(?:thud|noise|music|silence|inaudible|unintelligible|static)\s*\))"
    r"[.!?]*$",
    re.IGNORECASE,
)


def unusable_transcript_reason(transcript: str) -> str | None:
    """Identify only clear corruption or a standalone non-speech annotation."""
    if "\ufffd" in transcript:
        return "invalid_characters"
    if _SOUND_ANNOTATION.fullmatch(transcript.strip()):
        return "non_speech_annotation"
    return None
