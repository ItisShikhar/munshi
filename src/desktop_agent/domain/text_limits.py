"""Shared limits for desktop text entry and user requests."""

MAX_DESKTOP_TEXT_CHARACTERS = 10_000
MAX_REQUEST_CHARACTERS = 16_000

# Accessibility snapshots are request-scoped and returned in smaller chunks.
MAX_DOCUMENT_CHARACTERS = 200_000
MAX_DOCUMENT_CHUNK_CHARACTERS = 4_000
