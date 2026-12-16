"""Copy a verified SQLite history snapshot into an authenticated Postgres account."""

from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
import sqlite3
from uuid import UUID


class HistoryTransferError(Exception):
    """The transfer was stopped without committing an incomplete import."""


@dataclass(frozen=True)
class TransferResult:
    backup_path: Path
    conversations_added: int
    messages_added: int
    conversations_existing: int
    messages_existing: int


def _timestamp(value):
    try:
        result = value if isinstance(value, datetime) else datetime.fromisoformat(value)
        if result.tzinfo is None or result.utcoffset() is None:
            raise ValueError("timezone missing")
        return result.astimezone(UTC)
    except (TypeError, ValueError) as exc:
        raise HistoryTransferError("History contains an invalid timestamp.") from exc


def _uuid(value):
    try:
        return UUID(str(value))
    except (ValueError, TypeError, AttributeError) as exc:
        raise HistoryTransferError("History contains an invalid stable identifier.") from exc


def _readonly(path):
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)


def backup_history(source_path: Path, backup_path: Path) -> Path:
    """Create a consistent SQLite backup without ever overwriting an existing file."""
    source, backup = Path(source_path).resolve(), Path(backup_path).resolve()
    if source == backup:
        raise HistoryTransferError("Backup must be a different file from the source database.")
    if not source.is_file():
        raise HistoryTransferError("The source conversation database does not exist.")
    backup.parent.mkdir(parents=True, exist_ok=True)
    try:
        # Exclusive creation protects both existing backups and unrelated files.
        with backup.open("xb"):
            pass
    except FileExistsError as exc:
        raise HistoryTransferError("Backup file already exists. Choose a new path.") from exc
    try:
        with closing(_readonly(source)) as original, closing(sqlite3.connect(backup)) as snapshot:
            original.backup(snapshot)
            if snapshot.execute("PRAGMA integrity_check").fetchone() != ("ok",):
                raise HistoryTransferError("Backup failed its integrity check.")
            if snapshot.execute("PRAGMA foreign_key_check").fetchone() is not None:
                raise HistoryTransferError("Backup contains invalid conversation references.")
        return backup
    except Exception:
        # Remove only the file this function created, never the user's original.
        backup.unlink(missing_ok=True)
        raise


def transfer_history(source_path: Path, backup_path: Path, dsn: str) -> TransferResult:
    """Back up then import all history transactionally; never delete the source.

    Repeating an unchanged snapshot is safe. Conflicting records or a missing
    message before an already-imported one abort the entire import.
    PostgreSQL authentication and row-level security are verified by the
    storage adapter before any content is sent.
    """
    backup = backup_history(source_path, backup_path)
    try:
        with closing(_readonly(backup)) as snapshot:
            conversations = snapshot.execute(
                "SELECT id, title, updated_at FROM conversations ORDER BY id"
            ).fetchall()
            messages = snapshot.execute(
                "SELECT id, message_uuid, conversation_id, role, content, created_at "
                "FROM messages ORDER BY id"
            ).fetchall()
    except sqlite3.Error as exc:
        raise HistoryTransferError("Backup schema is not ready for transfer. Keep the backup and upgrade the local history first.") from exc
    seen = set()
    for identifier, _, updated in conversations:
        _uuid(identifier)
        _timestamp(updated)
    for _, identifier, conversation, role, _, created in messages:
        stable_id = _uuid(identifier)
        _uuid(conversation)
        _timestamp(created)
        if stable_id in seen or role not in {"user", "assistant"}:
            raise HistoryTransferError("Backup contains duplicate IDs or an invalid message role.")
        seen.add(stable_id)

    from desktop_agent.infrastructure.postgres_conversation_history import secure_postgres_connection

    added_conversations = existing_conversations = added_messages = existing_messages = 0
    # The connection performs authenticated-role and RLS checks before use.
    with secure_postgres_connection(dsn) as connection:
        updates = {}
        for identifier, title, updated in conversations:
            uid = _uuid(identifier)
            inserted = connection.execute(
                "INSERT INTO munshi_history.conversations (id, title, updated_at) "
                "VALUES (%s, %s, %s) ON CONFLICT DO NOTHING RETURNING id",
                (uid, title, _timestamp(updated)),
            ).fetchone()
            if inserted:
                added_conversations += 1
            else:
                existing_conversations += 1
            row = connection.execute(
                "SELECT title, updated_at FROM munshi_history.conversations WHERE id = %s FOR UPDATE", (uid,)
            ).fetchone()
            if row is None or row[0] != title or _timestamp(row[1]) > _timestamp(updated):
                raise HistoryTransferError("An online conversation conflicts with the local backup.")
            if _timestamp(row[1]) < _timestamp(updated):
                updates[uid] = _timestamp(updated)

        # Verify the target is an exact prefix for each conversation. A remote
        # message outside the snapshot signals divergence and must not be lost.
        local_by_conversation = {}
        for _, identifier, conversation, role, content, created in messages:
            local_by_conversation.setdefault(_uuid(conversation), []).append(
                (_uuid(identifier), role, content, _timestamp(created))
            )
        for identifier, _, _ in conversations:
            cid = _uuid(identifier)
            local = local_by_conversation.get(cid, [])
            remote = connection.execute(
                "SELECT id, role, content, created_at FROM munshi_history.messages "
                "WHERE conversation_id = %s ORDER BY sequence", (cid,)
            ).fetchall()
            if len(remote) > len(local):
                raise HistoryTransferError("The online conversation has messages missing from the local backup.")
            for index, row in enumerate(remote):
                expected = local[index]
                if (_uuid(row[0]), row[1], row[2], _timestamp(row[3])) != expected:
                    raise HistoryTransferError("An online message conflicts with the local backup or its order.")
            existing_messages += len(remote)
            for uid, role, content, created in local[len(remote):]:
                connection.execute(
                    "INSERT INTO munshi_history.messages (id, conversation_id, role, content, created_at) "
                    "VALUES (%s, %s, %s, %s, %s)",
                    (uid, cid, role, content, created),
                )
                added_messages += 1
            if cid in updates:
                connection.execute(
                    "UPDATE munshi_history.conversations SET updated_at = %s WHERE id = %s",
                    (updates[cid], cid),
                )
    return TransferResult(backup, added_conversations, added_messages, existing_conversations, existing_messages)
