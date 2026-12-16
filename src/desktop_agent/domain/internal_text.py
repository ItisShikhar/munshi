"""Shared string constraints for generated internal instructions."""

import re
from typing import Annotated

from pydantic import StringConstraints

INTERNAL_TEXT_PATTERN = r"^[ -~]+$"
InternalEnglishText = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True,
        min_length=1,
        pattern=INTERNAL_TEXT_PATTERN,
    ),
]


def is_internal_text(value: object, maximum_length: int) -> bool:
    """Check the format. Printable ASCII alone cannot establish language."""
    return (
        isinstance(value, str)
        and 1 <= len(value.strip()) <= maximum_length
        and re.fullmatch(INTERNAL_TEXT_PATTERN, value.strip()) is not None
    )
