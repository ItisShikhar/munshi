"""Conversation storage selection is explicit and never silently falls back."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from desktop_agent.infrastructure.conversation_history import ConversationHistory
from desktop_agent.infrastructure.conversation_store_factory import create_conversation_store
from desktop_agent.infrastructure.postgres_conversation_history import PostgresConversationHistory


class ConversationStoreFactoryTests(unittest.TestCase):
    def test_defaults_to_local_and_selects_explicit_postgres(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {}, clear=True), patch("desktop_agent.infrastructure.conversation_store_factory.conversation_history_path", return_value=Path("history.sqlite3")):
            env = Path(folder) / ".env"
            self.assertIsInstance(create_conversation_store(env_file=env), ConversationHistory)
            env.write_text("MUNSHI_HISTORY_POSTGRES_DSN=postgresql://example/db?sslmode=verify-full\n", encoding="utf-8")
            self.assertIsInstance(create_conversation_store(env_file=env), PostgresConversationHistory)
            with patch("sys.frozen", True, create=True):
                self.assertIsInstance(create_conversation_store(env_file=env), ConversationHistory)


if __name__ == "__main__":
    unittest.main()
