"""Opt-in checks against a dedicated, disposable PostgreSQL database.

Requires MUNSHI_HISTORY_TEST_ENABLE=1 plus admin, Alice and Bob DSNs and
MUNSHI_HISTORY_TEST_ALICE_ROLE / MUNSHI_HISTORY_TEST_BOB_ROLE. Never point
these at production. Uses verified TLS and creates the Munshi history schema.
"""
import os
import tempfile
import unittest
from pathlib import Path

from desktop_agent.infrastructure.conversation_history import ConversationHistory
from desktop_agent.infrastructure.history_transfer import transfer_history
from desktop_agent.infrastructure.postgres_conversation_history import (
    PostgresConversationHistory,
    bootstrap_postgres_schema,
    secure_postgres_connection,
)

_ENABLED = os.environ.get("MUNSHI_HISTORY_TEST_ENABLE") == "1"
_NAMES = ("MUNSHI_HISTORY_TEST_ADMIN_DSN", "MUNSHI_HISTORY_TEST_ALICE_DSN", "MUNSHI_HISTORY_TEST_BOB_DSN", "MUNSHI_HISTORY_TEST_ALICE_ROLE", "MUNSHI_HISTORY_TEST_BOB_ROLE")


@unittest.skipUnless(_ENABLED and all(os.environ.get(key) for key in _NAMES), "Dedicated PostgreSQL integration database not configured")
class PostgresHistoryIntegrationTests(unittest.TestCase):
    def test_isolation_transfer_retry_and_cleanup(self):
        import psycopg

        admin = os.environ[_NAMES[0]]
        if psycopg.conninfo.conninfo_to_dict(admin).get("sslmode") != "verify-full":
            self.fail("The integration admin DSN must require verified TLS.")
        with psycopg.connect(admin, connect_timeout=5) as connection:
            if not connection.pgconn.ssl_in_use:
                self.fail("The integration admin connection must use TLS.")
            bootstrap_postgres_schema(connection, os.environ[_NAMES[3]])
            bootstrap_postgres_schema(connection, os.environ[_NAMES[4]])
        alice = PostgresConversationHistory(os.environ[_NAMES[1]])
        bob = PostgresConversationHistory(os.environ[_NAMES[2]])
        self.assertNotEqual(os.environ[_NAMES[3]], os.environ[_NAMES[4]])
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            local = ConversationHistory(root / "source.sqlite3")
            identifier = local.ensure_current()
            local.append_turn(identifier, "private question", "private answer")
            try:
                first = transfer_history(root / "source.sqlite3", root / "backup1.sqlite3", os.environ[_NAMES[1]])
                second = transfer_history(root / "source.sqlite3", root / "backup2.sqlite3", os.environ[_NAMES[1]])
                self.assertEqual((first.conversations_added, first.messages_added), (1, 2))
                self.assertEqual((second.conversations_existing, second.messages_existing), (1, 2))
                self.assertEqual(alice.messages(identifier), [("user", "private question"), ("assistant", "private answer")])
                self.assertFalse(bob.select(identifier))
                self.assertEqual(bob.messages(identifier), [])
                with secure_postgres_connection(os.environ[_NAMES[2]]) as connection:
                    with self.assertRaises(psycopg.Error):
                        with connection.transaction():
                            connection.execute("INSERT INTO munshi_history.conversations (owner, id, title, updated_at) VALUES (%s, %s, %s, now())", (os.environ[_NAMES[3]], identifier, "blocked"))
            finally:
                alice.delete(identifier)


if __name__ == "__main__":
    unittest.main()
