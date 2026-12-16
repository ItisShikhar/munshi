"""Select conversation storage explicitly without persisting database credentials."""

import os
import sys
from pathlib import Path

from desktop_agent.application.conversation_store import ConversationStore
from desktop_agent.infrastructure.conversation_history import ConversationHistory
from desktop_agent.infrastructure.paths import conversation_history_path


def create_conversation_store(*, env_file: Path | None = None) -> ConversationStore:
    """Use local history unless an explicit PostgreSQL DSN is configured.

    Source checkouts may supply a development DSN in .env. Frozen builds only
    use the process environment. A configured but unavailable database never
    silently falls back to a different user's local history.
    """
    dsn = os.environ.get("MUNSHI_HISTORY_POSTGRES_DSN", "").strip()
    if not dsn and not getattr(sys, "frozen", False):
        path = env_file or Path(__file__).resolve().parents[3] / ".env"
        if path.is_file():
            from dotenv import dotenv_values
            dsn = (dotenv_values(path, interpolate=False).get("MUNSHI_HISTORY_POSTGRES_DSN") or "").strip()
    if dsn:
        from desktop_agent.infrastructure.postgres_conversation_history import PostgresConversationHistory
        return PostgresConversationHistory(dsn)
    return ConversationHistory(conversation_history_path())
