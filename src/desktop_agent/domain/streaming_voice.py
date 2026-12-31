"""Classify speech boundaries without treating a partial transcript as a full request."""

import re
from collections.abc import Callable

from desktop_agent.domain.voice_request import LocalDesktopCommand

_END_MARKS = ".!！。।… "
_OPEN_CONNECTOR = re.compile(
    r"(?:[,.!?。！？]\s*|\s+)(?:and(?: then)?|then|y(?: luego)?|luego|et(?: puis)?|puis|aur|phir|और|फिर)(?:\s+|$)"
    r"|\s*(?:そして|それから|그리고|그다음에)\s*",
    re.IGNORECASE,
)


def early_launch_prefix(
    text: str, resolve: Callable[[str], LocalDesktopCommand | None],
) -> tuple[str, LocalDesktopCommand, bool] | None:
    """Only resolve a complete local app launch, optionally followed by a second instruction."""
    connector = _OPEN_CONNECTOR.search(text)
    prefix = text[:connector.start()].strip() if connector else text.strip()
    command = resolve(prefix)
    if command is not None and command.action == "open_app":
        return prefix, command, connector is not None
    return None


_POINTER_QUESTION = re.compile(
    r"\b(?:what (?:does (?:this|that) mean|is (?:this|that))|explain (?:this|that)|"
    r"what (?:does|is) (?:this|that) (?:button|icon|warning)|qu[ée] (?:significa|es) (?:esto|eso)|"
    r"que (?:signifie ceci|veut dire ça)|c['’]est quoi ça|yeh kya|iska matlab)\b"
    r"|इसका मतलब|यह क्या|ये क्या|これは何|これはどういう意味|この警告|이게 뭐|무슨 뜻",
    re.IGNORECASE,
)


def is_pointer_question(text: str) -> bool:
    return bool(_POINTER_QUESTION.search(text))


def remaining_speech(final: str, executed_prefix: str) -> str | None:
    """Return the unexecuted text, or None if the final transcript revised the launch."""
    match = re.match(
        r"^" + r"\s+".join(re.escape(word) for word in executed_prefix.rstrip(_END_MARKS).split())
        + r"(?=$|[\s,.!！。।…])",
        final.strip(), re.IGNORECASE,
    )
    if match is None:
        return None
    rest = final.strip()[match.end():]
    connector = _OPEN_CONNECTOR.match(rest)
    if connector is not None:
        return rest[connector.end():].strip()
    if not rest.strip(" ,.!！。।…"):
        return ""
    if rest.lstrip().startswith((",", ".", "!", "。", "！", "।")):
        return rest.lstrip(" ,.!！。।…").strip()
    return None
