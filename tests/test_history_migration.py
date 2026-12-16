"""Conversation schema upgrades preserve history and provide recoverable backups."""

import sqlite3
from contextlib import closing
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from desktop_agent.application.conversation_store import HistoryStorageError
from desktop_agent.infrastructure.conversation_history import ConversationHistory, SCHEMA_VERSION


def legacy_database(path):
    db = sqlite3.connect(path)
    db.executescript("""
        CREATE TABLE conversations (id TEXT PRIMARY KEY, title TEXT NOT NULL, updated_at TEXT NOT NULL);
        CREATE TABLE messages (id INTEGER PRIMARY KEY, conversation_id TEXT NOT NULL,
            role TEXT NOT NULL, content TEXT NOT NULL, created_at TEXT NOT NULL,
            FOREIGN KEY (conversation_id) REFERENCES conversations(id) ON DELETE CASCADE);
        INSERT INTO conversations VALUES ('conversation', 'Title', '2026-01-01T00:00:00+00:00');
        INSERT INTO messages VALUES (2, 'conversation', 'user', 'Question', '2026-01-01T00:00:00+00:00');
        INSERT INTO messages VALUES (5, 'conversation', 'assistant', 'Answer', '2026-01-01T00:00:00+00:00');
    """)
    db.close()


class HistoryMigrationTests(unittest.TestCase):
    def test_upgrade_preserves_order_creates_unique_ids_and_verified_backup(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "history.sqlite3"
            legacy_database(path)
            history = ConversationHistory(path)
            self.assertEqual(history.messages("conversation"), [("user", "Question"), ("assistant", "Answer")])
            with closing(sqlite3.connect(path)) as db, db:
                self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], SCHEMA_VERSION)
                rows = db.execute("SELECT id, message_uuid FROM messages ORDER BY id").fetchall()
                self.assertEqual([row[0] for row in rows], [2, 5])
                self.assertEqual(len({row[1] for row in rows}), 2)
                self.assertTrue(all(len(row[1]) == 32 for row in rows))
                index_names = {row[1] for row in db.execute("PRAGMA index_list(messages)")}
                self.assertIn("messages_conversation_order", index_names)
                self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
            backups = list(path.parent.glob(path.name + ".pre-v1-*.bak"))
            self.assertEqual(len(backups), 1)
            with closing(sqlite3.connect(backups[0])) as db, db:
                self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 0)
                self.assertEqual(db.execute("SELECT content FROM messages ORDER BY id").fetchall(), [("Question",), ("Answer",)])
                self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            records = history.message_records("conversation")
            self.assertEqual([record.id for record in records], [row[1] for row in rows])
            self.assertEqual([record.content for record in records], ["Question", "Answer"])
            self.assertEqual(ConversationHistory(path).message_records("conversation"), records)
            history.append_turn("conversation", "Next", "Done")
            self.assertEqual(len(history.messages("conversation")), 4)
            with closing(sqlite3.connect(path)) as db, db:
                self.assertEqual(db.execute("SELECT COUNT(DISTINCT message_uuid) FROM messages").fetchone()[0], 4)
            self.assertEqual(len(list(path.parent.glob(path.name + ".pre-v1-*.bak"))), 1)

    def test_failed_upgrade_rolls_back_and_retains_backup(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "history.sqlite3"
            legacy_database(path)
            with patch("desktop_agent.infrastructure.conversation_history._create_indexes", side_effect=sqlite3.OperationalError("simulated")):
                with self.assertRaises(HistoryStorageError):
                    ConversationHistory(path).list_conversations()
            with closing(sqlite3.connect(path)) as db, db:
                self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 0)
                self.assertEqual(db.execute("SELECT content FROM messages ORDER BY id").fetchall(), [("Question",), ("Answer",)])
            self.assertEqual(len(list(path.parent.glob(path.name + ".pre-v1-*.bak"))), 1)

    def test_new_database_and_unsupported_schema(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "history.sqlite3"
            history = ConversationHistory(path)
            history.append_turn(history.ensure_current(), "Hello", "Hi")
            with closing(sqlite3.connect(path)) as db, db:
                self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], SCHEMA_VERSION)
                db.execute("PRAGMA user_version = 999")
            with self.assertRaises(HistoryStorageError):
                history.list_conversations()
            with closing(sqlite3.connect(path)) as db, db:
                self.assertEqual(db.execute("SELECT count(*) FROM messages").fetchone()[0], 2)

    def test_unrecognized_unversioned_database_is_not_modified(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "history.sqlite3"
            with closing(sqlite3.connect(path)) as db, db:
                db.execute("CREATE TABLE unrelated (value TEXT)")
                db.execute("INSERT INTO unrelated VALUES ('keep')")
            with self.assertRaises(HistoryStorageError):
                ConversationHistory(path).list_conversations()
            with closing(sqlite3.connect(path)) as db, db:
                self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 0)
                self.assertEqual(db.execute("SELECT value FROM unrelated").fetchone()[0], "keep")


if __name__ == "__main__":
    unittest.main()
