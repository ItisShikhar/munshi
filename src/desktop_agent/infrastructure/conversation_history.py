"""Store conversation sessions on the local device."""

import sqlite3
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from threading import RLock
from uuid import uuid4

from desktop_agent.application.conversation_store import ConversationMessage, HistoryStorageError

SCHEMA_VERSION = 1


def _verify_database(connection: sqlite3.Connection) -> None:
    if connection.execute("PRAGMA integrity_check").fetchone() != ("ok",):
        raise HistoryStorageError("Conversation database integrity check failed.")
    if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
        raise HistoryStorageError("Conversation database has invalid references.")


def _backup_database(path: Path) -> Path:
    """Copy a consistent SQLite snapshot to a new file without replacing earlier backups."""
    backup_path = path.with_name(f"{path.name}.pre-v1-{uuid4().hex}.bak")
    source = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=5)
    try:
        destination = sqlite3.connect(backup_path, timeout=5)
        try:
            source.backup(destination)
            _verify_database(destination)
        finally:
            destination.close()
    except Exception:
        backup_path.unlink(missing_ok=True)
        raise
    finally:
        source.close()
    return backup_path


def _create_schema(connection: sqlite3.Connection) -> None:
    connection.execute(
        "CREATE TABLE conversations (id TEXT PRIMARY KEY NOT NULL, "
        "title TEXT NOT NULL, updated_at TEXT NOT NULL)"
    )
    _create_messages(connection)
    _create_indexes(connection)


def _create_messages(connection: sqlite3.Connection) -> None:
    connection.execute(
        "CREATE TABLE messages (id INTEGER PRIMARY KEY, conversation_id TEXT NOT NULL, "
        "role TEXT NOT NULL, content TEXT NOT NULL, created_at TEXT NOT NULL, "
        "message_uuid TEXT NOT NULL UNIQUE, "
        "FOREIGN KEY (conversation_id) REFERENCES conversations(id) ON DELETE CASCADE)"
    )


def _create_indexes(connection: sqlite3.Connection) -> None:
    connection.execute(
        "CREATE INDEX IF NOT EXISTS messages_conversation_order "
        "ON messages (conversation_id, id)"
    )
    connection.execute(
        "CREATE INDEX IF NOT EXISTS conversations_updated_order "
        "ON conversations (updated_at DESC, id)"
    )


def _initialize(connection: sqlite3.Connection, path: Path) -> None:
    version = connection.execute("PRAGMA user_version").fetchone()[0]
    if version == SCHEMA_VERSION:
        return
    if version != 0:
        raise HistoryStorageError("Conversation database version is not supported by this app.")
    # Lock out other writers before making a snapshot, so the backup corresponds
    # exactly to the committed database state being migrated.
    connection.execute("BEGIN IMMEDIATE")
    try:
        version = connection.execute("PRAGMA user_version").fetchone()[0]
        if version == SCHEMA_VERSION:
            connection.commit()
            return
        if version != 0:
            raise HistoryStorageError("Conversation database version is not supported by this app.")
        tables = {row[0] for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
        )}
        if not tables:
            _create_schema(connection)
        else:
            if tables != {"conversations", "messages"}:
                raise HistoryStorageError("Conversation database schema is not recognized.")
            for table, expected in (
                ("conversations", {"id", "title", "updated_at"}),
                ("messages", {"id", "conversation_id", "role", "content", "created_at"}),
            ):
                actual = {row[1] for row in connection.execute(f"PRAGMA table_info({table})")}
                if actual != expected:
                    raise HistoryStorageError("Conversation database schema is not recognized.")
            _verify_database(connection)
            _backup_database(path)
            rows = connection.execute(
                "SELECT id, conversation_id, role, content, created_at FROM messages ORDER BY id"
            ).fetchall()
            connection.execute("ALTER TABLE messages RENAME TO messages_legacy_v0")
            _create_messages(connection)
            connection.executemany(
                "INSERT INTO messages (id, conversation_id, role, content, created_at, message_uuid) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (tuple(row) + (uuid4().hex,) for row in rows),
            )
            connection.execute("DROP TABLE messages_legacy_v0")
            _create_indexes(connection)
            if connection.execute("SELECT count(*) FROM messages").fetchone()[0] != len(rows):
                raise HistoryStorageError("Conversation database migration could not be verified.")
        _verify_database(connection)
        connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        connection.commit()
    except Exception:
        connection.rollback()
        raise


class ConversationHistory:
    """Keep the selected conversation and its completed request turns."""

    def __init__(self, path: Path) -> None:
        self._path = Path(path)
        self._lock = RLock()
        self._current_id = None

    @contextmanager
    def _connect(self):
        connection = None
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            connection = sqlite3.connect(self._path, timeout=5)
            connection.execute("PRAGMA foreign_keys = ON")
            _initialize(connection, self._path)
            with connection:
                yield connection
        except (sqlite3.Error, OSError) as exc:
            raise HistoryStorageError("Could not access conversation history on this device.") from exc
        finally:
            if connection is not None:
                connection.close()

    def current_id(self):
        with self._lock:
            return self._current_id

    def new_conversation(self):
        with self._lock:
            self._current_id = uuid4().hex
            return self._current_id

    def select(self, conversation_id):
        with self._lock, self._connect() as db:
            found = db.execute(
                "SELECT 1 FROM conversations WHERE id = ?", (conversation_id,)
            ).fetchone()
            if not found:
                return False
            self._current_id = conversation_id
            return True

    def ensure_current(self):
        with self._lock:
            return self._current_id or self.new_conversation()

    def list_conversations(self):
        with self._lock, self._connect() as db:
            return db.execute(
                "SELECT id, title, updated_at FROM conversations ORDER BY updated_at DESC"
            ).fetchall()

    def messages(self, conversation_id, *, limit=None):
        if not conversation_id:
            return []
        with self._lock, self._connect() as db:
            if limit is None:
                return db.execute(
                    "SELECT role, content FROM messages WHERE conversation_id = ? ORDER BY id",
                    (conversation_id,),
                ).fetchall()
            rows = db.execute(
                "SELECT role, content FROM messages WHERE conversation_id = ? "
                "ORDER BY id DESC LIMIT ?",
                (conversation_id, limit),
            ).fetchall()
            return list(reversed(rows))

    def messages_with_timestamps(self, conversation_id):
        if not conversation_id:
            return []
        with self._lock, self._connect() as db:
            return db.execute(
                "SELECT role, content, created_at FROM messages "
                "WHERE conversation_id = ? ORDER BY id",
                (conversation_id,),
            ).fetchall()

    def message_records(self, conversation_id):
        """Expose stable message IDs while preserving the original display order."""
        if not conversation_id:
            return []
        with self._lock, self._connect() as db:
            rows = db.execute(
                "SELECT message_uuid, role, content, created_at FROM messages "
                "WHERE conversation_id = ? ORDER BY id", (conversation_id,)
            ).fetchall()
            return [ConversationMessage(*row) for row in rows]

    def append_turn(self, conversation_id, request, answer):
        now = datetime.now(UTC).isoformat()
        title = " ".join(request.split())[:60].strip() or "New conversation"
        with self._lock, self._connect() as db:
            db.execute(
                "INSERT OR IGNORE INTO conversations (id, title, updated_at) VALUES (?, ?, ?)",
                (conversation_id, title, now),
            )
            db.executemany(
                "INSERT INTO messages (conversation_id, role, content, created_at, message_uuid) "
                "VALUES (?, ?, ?, ?, ?)",
                [
                    (conversation_id, "user", request, now, uuid4().hex),
                    (conversation_id, "assistant", answer, now, uuid4().hex),
                ],
            )
            db.execute(
                "UPDATE conversations SET updated_at = ? WHERE id = ?", (now, conversation_id)
            )

    def delete(self, conversation_id):
        with self._lock, self._connect() as db:
            db.execute("DELETE FROM conversations WHERE id = ?", (conversation_id,))
            if self._current_id == conversation_id:
                self._current_id = None
