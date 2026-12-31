"""Redact recognizable credential text at data export boundaries."""

import re

_REDACTED = "[REDACTED]"
_CREDENTIAL = re.compile(
    r"(?i)\b(?:sk-or-v1-|sk-proj-|sk-ant-|sk-|gh[pousr]_|github_pat_)[a-z0-9_-]{8,}"
    r"|\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"
)
_SECRET_FIELD = (
    r"(?:[A-Z0-9_-]*[_-])?"
    r"(?:API[_-]?KEY|API[_-]?SECRET|CLIENT[_-]?SECRET|ACCESS[_-]?TOKEN|REFRESH[_-]?TOKEN|PASSWORD)"
)
_SECRET_KEY = re.compile(rf"{_SECRET_FIELD}|authorization", re.IGNORECASE)
_SECRET_VALUE = re.compile(
    rf"""(?i)(?<![\w-])({_SECRET_FIELD}["']?\s*[:=]\s*)(?:"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|\[REDACTED\]|[^\s,;}}\]]+)"""
)
_BEARER = re.compile(r"(?i)(\bbearer\s+)[a-z0-9._~+/-]{8,}=*")


def redact_secrets(text: str) -> str:
    if text.startswith("data:image/"):
        return text
    text = _CREDENTIAL.sub(_REDACTED, text)
    text = _BEARER.sub(r"\g<1>" + _REDACTED, text)
    return _SECRET_VALUE.sub(
        lambda match: match[1] + (
            match[0][len(match[1])] + _REDACTED + match[0][len(match[1])]
            if match[0][len(match[1])] in {"'", '"'} else _REDACTED
        ),
        text,
    )


def redact_payload(value):
    """Keep structured diagnostic metadata and replace credential values."""
    if isinstance(value, str):
        return redact_secrets(value)
    if isinstance(value, dict):
        return {
            redact_secrets(key) if isinstance(key, str) else key: (
                _REDACTED if isinstance(key, str) and _SECRET_KEY.fullmatch(key) and item else redact_payload(item)
            )
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [redact_payload(item) for item in value]
    if isinstance(value, tuple):
        return tuple(redact_payload(item) for item in value)
    return value
