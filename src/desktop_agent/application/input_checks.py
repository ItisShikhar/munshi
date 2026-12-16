"""Shared checks for model-proposed text and the target input window."""


def normalize_text(value: str) -> str:
    return " ".join(value.casefold().split())


def text_is_authorized(text: str, transcript: str, prepared: str | None) -> bool:
    candidate = normalize_text(text)
    return bool(candidate) and (
        candidate in normalize_text(transcript) or candidate == normalize_text(prepared or "")
    )


def text_already_present(mode: str, current: object, requested: str) -> bool:
    return (
        mode == "update"
        and isinstance(current, str)
        and normalize_text(current) == normalize_text(requested)
    )


def input_window_is_current(observer, identity, bounds) -> bool:
    return (
        observer.foreground_identity() == identity
        and observer.window_bounds_for_identity(identity) == bounds
    )
