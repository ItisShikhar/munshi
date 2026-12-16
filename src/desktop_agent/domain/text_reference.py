"""Exact, bounded references to text supplied in the current user request."""

from pydantic import BaseModel, ConfigDict, Field

from desktop_agent.domain.text_limits import MAX_DESKTOP_TEXT_CHARACTERS


class UserTextReference(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    start: str = Field(min_length=1, max_length=100)
    end: str = Field(min_length=1, max_length=100)

    def resolve(self, request: str) -> str:
        if not isinstance(request, str):
            raise ValueError("text_reference_ambiguous_or_missing")
        start = request.find(self.start)
        end_start = request.find(self.end)
        if (start < 0 or end_start < 0 or request.find(self.start, start + 1) >= 0
                or request.find(self.end, end_start + 1) >= 0):
            raise ValueError("text_reference_ambiguous_or_missing")
        end = end_start + len(self.end)
        if end <= start or end < start + len(self.start):
            raise ValueError("text_reference_invalid_order")
        text = request[start:end]
        if not text.strip() or len(text) > MAX_DESKTOP_TEXT_CHARACTERS:
            raise ValueError("text_reference_length_invalid")
        return text


def resolve_user_text(text: str | None, reference: UserTextReference | dict | None, request: str) -> str:
    """Resolve exactly one form without changing any user-supplied characters."""
    if (text is None) == (reference is None):
        raise ValueError("text_or_reference_required")
    if reference is not None:
        return UserTextReference.model_validate(reference).resolve(request)
    if not isinstance(text, str) or not text.strip() or len(text) > MAX_DESKTOP_TEXT_CHARACTERS:
        raise ValueError("text_length_invalid")
    return text
