"""Conversation transfer backup, atomicity and duplicate protection."""
from contextlib import closing, contextmanager
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

from desktop_agent.infrastructure.history_transfer import HistoryTransferError, backup_history, transfer_history


class Result:
    def __init__(self, rows): self.rows = rows
    def fetchone(self): return self.rows[0] if self.rows else None
    def fetchall(self): return self.rows


class FakePostgres:
    def __init__(self): self.conversations, self.messages = {}, []
    def execute(self, sql, args):
        if sql.startswith("INSERT INTO munshi_history.conversations"):
            uid, title, timestamp = args
            if uid in self.conversations: return Result([])
            self.conversations[uid] = (title, timestamp)
            return Result([(uid,)])
        if sql.startswith("SELECT title, updated_at"):
            row = self.conversations.get(args[0]); return Result([row] if row else [])
        if sql.startswith("SELECT id, role, content, created_at"):
            return Result([(uid, role, content, created) for uid, cid, role, content, created in self.messages if cid == args[0]])
        if sql.startswith("INSERT INTO munshi_history.messages"):
            self.messages.append(args); return Result([])
        if sql.startswith("UPDATE munshi_history.conversations"):
            timestamp, uid = args
            self.conversations[uid] = (self.conversations[uid][0], timestamp)
            return Result([])
        raise AssertionError(sql)
    @contextmanager
    def connect(self, _dsn):
        before = deepcopy((self.conversations, self.messages))
        try:
            yield self
        except Exception:
            self.conversations, self.messages = before
            raise


class HistoryTransferTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.source = self.root / "source.sqlite"
        self.conversation = uuid4().hex
        self.first, self.second = uuid4().hex, uuid4().hex
        self.created = datetime.now(UTC).isoformat()
        with closing(sqlite3.connect(self.source)) as db, db:
            db.executescript("""
                CREATE TABLE conversations (id TEXT PRIMARY KEY, title TEXT NOT NULL, updated_at TEXT NOT NULL);
                CREATE TABLE messages (id INTEGER PRIMARY KEY, message_uuid TEXT NOT NULL UNIQUE,
                    conversation_id TEXT NOT NULL REFERENCES conversations(id), role TEXT NOT NULL,
                    content TEXT NOT NULL, created_at TEXT NOT NULL);
            """)
            db.execute("INSERT INTO conversations VALUES (?,?,?)", (self.conversation, "Title", self.created))
            db.executemany("INSERT INTO messages VALUES (?,?,?,?,?,?)", [
                (1, self.first, self.conversation, "user", "hello", self.created),
                (2, self.second, self.conversation, "assistant", "hi", self.created),
            ])
        self.dest = FakePostgres()

    def transfer(self, name):
        with patch("desktop_agent.infrastructure.postgres_conversation_history.secure_postgres_connection", self.dest.connect):
            return transfer_history(self.source, self.root / name, "example dsn")

    def test_backup_is_exclusive_and_source_unchanged(self):
        backup = backup_history(self.source, self.root / "backup.sqlite")
        with self.assertRaises(HistoryTransferError): backup_history(self.source, backup)
        with closing(sqlite3.connect(backup)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM messages").fetchone()[0], 2)
        self.assertTrue(self.source.exists())

    def test_transfer_and_retry_preserve_order_without_duplicates(self):
        first = self.transfer("one.sqlite")
        self.assertEqual((first.conversations_added, first.messages_added), (1, 2))
        self.assertEqual([row[2] for row in self.dest.messages], ["user", "assistant"])
        second = self.transfer("two.sqlite")
        self.assertEqual((second.conversations_existing, second.messages_existing), (1, 2))
        self.assertEqual(len(self.dest.messages), 2)

    def test_incremental_transfer_adds_only_new_messages(self):
        self.transfer("one.sqlite")
        later = (datetime.fromisoformat(self.created) + timedelta(seconds=1)).isoformat()
        with closing(sqlite3.connect(self.source)) as db, db:
            db.execute("UPDATE conversations SET updated_at=? WHERE id=?", (later, self.conversation))
            db.execute("INSERT INTO messages VALUES (?,?,?,?,?,?)", (3, uuid4().hex, self.conversation, "user", "followup", later))
        result = self.transfer("two.sqlite")
        self.assertEqual((result.messages_existing, result.messages_added), (2, 1))
        self.assertEqual(len(self.dest.messages), 3)
        self.assertEqual(next(iter(self.dest.conversations.values()))[1].isoformat(), later)

    def test_conflict_rolls_back_entire_transfer(self):
        self.transfer("one.sqlite")
        item = self.dest.messages[0]
        self.dest.messages[0] = (item[0], item[1], item[2], "conflicting content", item[4])
        before = deepcopy((self.dest.conversations, self.dest.messages))
        with closing(sqlite3.connect(self.source)) as db, db:
            db.execute("INSERT INTO conversations VALUES (?,?,?)", (uuid4().hex, "New conversation", self.created))
        with self.assertRaises(HistoryTransferError): self.transfer("two.sqlite")
        self.assertEqual(before, (self.dest.conversations, self.dest.messages))
        self.assertTrue((self.root / "two.sqlite").exists())

    def test_orphaned_messages_fail_integrity_check(self):
        with closing(sqlite3.connect(self.source)) as db, db:
            db.execute("UPDATE messages SET conversation_id=? WHERE id=1", (uuid4().hex,))
        with self.assertRaises(HistoryTransferError): backup_history(self.source, self.root / "invalid.sqlite")
        self.assertFalse((self.root / "invalid.sqlite").exists())


if __name__ == "__main__": unittest.main()
