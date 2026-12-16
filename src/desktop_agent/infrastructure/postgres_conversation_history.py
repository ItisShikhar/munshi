"""Optional PostgreSQL history, isolated by authenticated database login.

Provision explicitly with ``bootstrap_postgres_schema`` under a separate admin
role. Each user must authenticate as a distinct, non-owner PostgreSQL role.
Credentials and identity must never come from an untrusted request parameter.
"""

from contextlib import contextmanager
from datetime import UTC, datetime
from threading import RLock
from uuid import UUID, uuid4

from desktop_agent.application.conversation_store import ConversationMessage, HistoryStorageError

_SCHEMA = "munshi_history"
MAX_CONNECT_TIMEOUT_SECONDS = 5


def _psycopg():
    try:
        import psycopg
    except ImportError as exc:
        raise HistoryStorageError("PostgreSQL support requires the psycopg package.") from exc
    return psycopg


def _verify_access(db):
    """Fail closed if the active DB identity can bypass or change our RLS."""
    version = db.execute("SELECT version FROM munshi_history.schema_version WHERE singleton = true").fetchone()
    if not version or version[0] != 1:
        raise HistoryStorageError("Unsupported PostgreSQL conversation schema version.")
    role = db.execute("""
        SELECT session_user = current_user, r.rolsuper, r.rolbypassrls,
               EXISTS (
                   SELECT 1 FROM pg_catalog.pg_roles other
                   WHERE other.oid <> r.oid
                     AND (other.rolsuper OR other.rolbypassrls OR other.rolcanlogin)
                     AND pg_catalog.pg_has_role(current_user, other.oid, 'MEMBER')
               )
        FROM pg_catalog.pg_roles r WHERE r.rolname = current_user
    """).fetchone()
    if not role or not role[0] or role[1] or role[2] or role[3]:
        raise HistoryStorageError("PostgreSQL history requires a restricted user login.")
    rows = db.execute("""
        SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity,
               pg_catalog.pg_has_role(current_user, c.relowner, 'MEMBER'),
               pg_catalog.pg_has_role(current_user, n.nspowner, 'MEMBER'),
               count(p.oid),
               COALESCE(bool_and(
                   p.polcmd = '*' AND p.polpermissive AND p.polroles = ARRAY[0::oid]
                   AND regexp_replace(lower(pg_catalog.pg_get_expr(p.polqual, p.polrelid)),
                                      '[()[:space:]]', '', 'g') = 'owner=current_user'
                   AND regexp_replace(lower(pg_catalog.pg_get_expr(p.polwithcheck, p.polrelid)),
                                      '[()[:space:]]', '', 'g') = 'owner=current_user'
               ), false)
        FROM pg_catalog.pg_class c
        JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
        LEFT JOIN pg_catalog.pg_policy p ON p.polrelid = c.oid
        WHERE n.nspname = %s AND c.relname IN ('conversations', 'messages') AND c.relkind = 'r'
        GROUP BY c.oid, n.nspowner
    """, (_SCHEMA,)).fetchall()
    if len(rows) != 2 or {row[0] for row in rows} != {"conversations", "messages"}:
        raise HistoryStorageError("PostgreSQL history has not been securely provisioned.")
    if any(not enabled or not forced or table_owner or schema_owner or count != 1 or not policy
           for _, enabled, forced, table_owner, schema_owner, count, policy in rows):
        raise HistoryStorageError("PostgreSQL history isolation is not configured safely.")


@contextmanager
def secure_postgres_connection(dsn: str, *, connect=None):
    """Yield a verified login connection inside one atomic transaction.

    All callers, including importers, use this boundary. Superusers, table owners,
    schema owners, roles with BYPASSRLS, SET ROLE sessions and unsafe policies
    are rejected. Real connections require sslmode=verify-full and TLS; the
    injected connection factory is reserved for tests. The DSN is never
    included in our error text.
    """
    driver = _psycopg() if connect is None else None
    if connect is None:
        connect = driver.connect
    error_types = (OSError,) if driver is None else (OSError, driver.Error)
    connection = None
    try:
        if driver is not None:
            options = driver.conninfo.conninfo_to_dict(dsn)
            if options.get("sslmode") != "verify-full":
                raise HistoryStorageError("PostgreSQL history requires sslmode=verify-full.")
            try:
                timeout = int(options.get("connect_timeout", MAX_CONNECT_TIMEOUT_SECONDS))
            except (TypeError, ValueError):
                raise HistoryStorageError("Invalid PostgreSQL connection timeout.") from None
            if timeout <= 0:
                timeout = MAX_CONNECT_TIMEOUT_SECONDS
            connection = connect(dsn, connect_timeout=min(timeout, MAX_CONNECT_TIMEOUT_SECONDS))
        else:
            connection = connect(dsn)
        if driver is not None and not connection.pgconn.ssl_in_use:
            raise HistoryStorageError("PostgreSQL history requires a verified TLS connection.")
        with connection.transaction():
            _verify_access(connection)
            yield connection
    except error_types as exc:
        raise HistoryStorageError("Could not access PostgreSQL conversation history.") from exc
    finally:
        if connection is not None:
            connection.close()


def _verify_provisioned_schema(db):
    """Refuse to grant access to a different, damaged or unsafe schema."""
    columns = db.execute("""
        SELECT c.relname, a.attname, pg_catalog.format_type(a.atttypid, a.atttypmod),
               a.attnotnull, a.attidentity
        FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
        JOIN pg_catalog.pg_attribute a ON a.attrelid = c.oid
        WHERE n.nspname = %s AND c.relname IN ('conversations', 'messages')
          AND c.relkind = 'r' AND a.attnum > 0 AND NOT a.attisdropped
        ORDER BY c.relname, a.attnum
    """, (_SCHEMA,)).fetchall()
    expected = [
        ("conversations", "owner", "text", True, ""),
        ("conversations", "id", "uuid", True, ""),
        ("conversations", "title", "text", True, ""),
        ("conversations", "updated_at", "timestamp with time zone", True, ""),
        ("messages", "owner", "text", True, ""),
        ("messages", "id", "uuid", True, ""),
        ("messages", "conversation_id", "uuid", True, ""),
        ("messages", "role", "text", True, ""),
        ("messages", "content", "text", True, ""),
        ("messages", "created_at", "timestamp with time zone", True, ""),
        ("messages", "sequence", "bigint", True, "a"),
    ]
    if list(columns) != expected:
        raise HistoryStorageError("PostgreSQL conversation schema is incompatible.")
    constraints = db.execute("""
        SELECT c.relname, con.contype, pg_catalog.pg_get_constraintdef(con.oid)
        FROM pg_catalog.pg_constraint con JOIN pg_catalog.pg_class c ON c.oid = con.conrelid
        JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = %s AND c.relname IN ('conversations', 'messages')
    """, (_SCHEMA,)).fetchall()
    primary = {(table, definition) for table, kind, definition in constraints if kind == "p"}
    foreign = [definition for table, kind, definition in constraints if table == "messages" and kind == "f"]
    if primary != {("conversations", "PRIMARY KEY (owner, id)"), ("messages", "PRIMARY KEY (owner, id)")}:
        raise HistoryStorageError("PostgreSQL conversation keys are incompatible.")
    if len(foreign) != 1 or not foreign[0].startswith("FOREIGN KEY (owner, conversation_id) REFERENCES ") or not foreign[0].endswith("conversations(owner, id) ON DELETE CASCADE"):
        raise HistoryStorageError("PostgreSQL conversation relationship is incompatible.")
    roles = [definition for table, kind, definition in constraints if table == "messages" and kind == "c"]
    if len(roles) != 1 or "user" not in roles[0] or "assistant" not in roles[0]:
        raise HistoryStorageError("PostgreSQL message role constraint is incompatible.")
    policies = db.execute("""
        SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity, count(p.oid),
               COALESCE(bool_and(p.polcmd = '*' AND p.polpermissive AND p.polroles = ARRAY[0::oid]
                   AND regexp_replace(lower(pg_catalog.pg_get_expr(p.polqual, p.polrelid)), '[()[:space:]]', '', 'g') = 'owner=current_user'
                   AND regexp_replace(lower(pg_catalog.pg_get_expr(p.polwithcheck, p.polrelid)), '[()[:space:]]', '', 'g') = 'owner=current_user'), false)
        FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
        LEFT JOIN pg_catalog.pg_policy p ON p.polrelid = c.oid
        WHERE n.nspname = %s AND c.relname IN ('conversations', 'messages') AND c.relkind = 'r'
        GROUP BY c.oid
    """, (_SCHEMA,)).fetchall()
    if len(policies) != 2 or any(not enabled or not forced or count != 1 or not policy for _, enabled, forced, count, policy in policies):
        raise HistoryStorageError("PostgreSQL history policies are incompatible.")


def bootstrap_postgres_schema(connection, application_role: str) -> None:
    """Explicit admin-only provisioning; never run from the ordinary app path.

    The calling administrator is responsible for creating an appropriately
    restricted login role and configuring TLS, database grants and credentials.
    A unique PostgreSQL login is required for every user.
    """
    driver = _psycopg()
    from psycopg import sql

    if not application_role or "\x00" in application_role:
        raise ValueError("An application database role is required.")
    try:
        with connection.transaction():
            role = connection.execute(
                "SELECT rolsuper, rolbypassrls, rolcanlogin FROM pg_catalog.pg_roles WHERE rolname = %s",
                (application_role,),
            ).fetchone()
            if not role or role[0] or role[1] or not role[2]:
                raise HistoryStorageError("The application role must be a restricted login.")
            exists = connection.execute("SELECT pg_catalog.to_regnamespace(%s)", (_SCHEMA,)).fetchone()[0] is not None
            if exists:
                version_table = connection.execute("SELECT pg_catalog.to_regclass(%s)", ("munshi_history.schema_version",)).fetchone()[0]
                if version_table is None:
                    raise HistoryStorageError("Existing PostgreSQL schema is not a Munshi history schema.")
                version = connection.execute("SELECT version FROM munshi_history.schema_version WHERE singleton = true").fetchone()
                if not version or version[0] != 1:
                    raise HistoryStorageError("Unsupported PostgreSQL conversation schema version.")
                _verify_provisioned_schema(connection)
            else:
                connection.execute("CREATE SCHEMA munshi_history")
                connection.execute("REVOKE ALL ON SCHEMA munshi_history FROM PUBLIC")
                connection.execute("""
                    CREATE TABLE munshi_history.schema_version (
                        singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
                        version integer NOT NULL
                    )
                """)
                connection.execute("INSERT INTO munshi_history.schema_version (singleton, version) VALUES (true, 1)")
                connection.execute("""
                    CREATE TABLE munshi_history.conversations (
                        owner text NOT NULL DEFAULT current_user,
                        id uuid NOT NULL, title text NOT NULL, updated_at timestamptz NOT NULL,
                        PRIMARY KEY (owner, id)
                    )
                """)
                connection.execute("""
                    CREATE TABLE munshi_history.messages (
                        owner text NOT NULL DEFAULT current_user,
                        id uuid NOT NULL, conversation_id uuid NOT NULL,
                        role text NOT NULL CHECK (role IN ('user', 'assistant')),
                        content text NOT NULL, created_at timestamptz NOT NULL,
                        sequence bigint GENERATED ALWAYS AS IDENTITY,
                        PRIMARY KEY (owner, id),
                        FOREIGN KEY (owner, conversation_id)
                            REFERENCES munshi_history.conversations(owner, id) ON DELETE CASCADE
                    )
                """)
                connection.execute("CREATE INDEX conversations_updated ON munshi_history.conversations (owner, updated_at DESC, id)")
                connection.execute("CREATE INDEX messages_ordered ON munshi_history.messages (owner, conversation_id, sequence)")
                for table in ("conversations", "messages"):
                    identifier = sql.Identifier("munshi_history", table)
                    connection.execute(sql.SQL("REVOKE ALL ON {} FROM PUBLIC").format(identifier))
                    connection.execute(sql.SQL("ALTER TABLE {} ENABLE ROW LEVEL SECURITY").format(identifier))
                    connection.execute(sql.SQL("ALTER TABLE {} FORCE ROW LEVEL SECURITY").format(identifier))
                    connection.execute(sql.SQL(
                        "CREATE POLICY owner_isolation ON {} USING (owner = current_user) WITH CHECK (owner = current_user)"
                    ).format(identifier))
                connection.execute("REVOKE ALL ON SEQUENCE munshi_history.messages_sequence_seq FROM PUBLIC")
                _verify_provisioned_schema(connection)
            connection.execute(sql.SQL("GRANT USAGE ON SCHEMA munshi_history TO {}").format(sql.Identifier(application_role)))
            connection.execute(sql.SQL("GRANT SELECT ON munshi_history.schema_version TO {}").format(sql.Identifier(application_role)))
            for table in ("conversations", "messages"):
                connection.execute(sql.SQL("GRANT SELECT, INSERT, UPDATE, DELETE ON {} TO {}").format(
                    sql.Identifier("munshi_history", table), sql.Identifier(application_role)
                ))
            connection.execute(sql.SQL("GRANT USAGE, SELECT ON SEQUENCE munshi_history.messages_sequence_seq TO {}").format(sql.Identifier(application_role)))
    except (OSError, driver.Error) as exc:
        raise HistoryStorageError("Could not provision PostgreSQL conversation history.") from exc


def _uuid(value):
    try:
        return UUID(str(value))
    except (ValueError, TypeError, AttributeError):
        return None


def _timestamp(value):
    return value.isoformat() if hasattr(value, "isoformat") else str(value)


class PostgresConversationHistory:
    """ConversationHistory-compatible storage bound to one authenticated login."""

    def __init__(self, dsn: str, *, connect=None):
        if not dsn:
            raise ValueError("PostgreSQL connection configuration is required.")
        self._dsn = dsn
        self._connect_factory = connect
        self._current_id = None
        self._lock = RLock()

    def _connect(self):
        return secure_postgres_connection(self._dsn, connect=self._connect_factory)

    def current_id(self):
        with self._lock:
            return self._current_id

    def new_conversation(self):
        with self._lock:
            self._current_id = uuid4().hex
            return self._current_id

    def ensure_current(self):
        with self._lock:
            return self._current_id or self.new_conversation()

    def select(self, conversation_id):
        identifier = _uuid(conversation_id)
        if identifier is None:
            return False
        with self._lock, self._connect() as db:
            found = db.execute("SELECT 1 FROM munshi_history.conversations WHERE owner = current_user AND id = %s", (identifier,)).fetchone()
            if not found:
                return False
            self._current_id = identifier.hex
            return True

    def list_conversations(self):
        with self._lock, self._connect() as db:
            rows = db.execute("SELECT id, title, updated_at FROM munshi_history.conversations WHERE owner = current_user ORDER BY updated_at DESC, id").fetchall()
            return [(_uuid(identifier).hex, title, _timestamp(updated)) for identifier, title, updated in rows]

    def messages(self, conversation_id, *, limit=None):
        identifier = _uuid(conversation_id)
        if identifier is None:
            return []
        if limit is not None and (not isinstance(limit, int) or limit < 0):
            raise ValueError("Message limit must be a non-negative integer.")
        with self._lock, self._connect() as db:
            if limit is None:
                return db.execute("SELECT role, content FROM munshi_history.messages WHERE owner = current_user AND conversation_id = %s ORDER BY sequence", (identifier,)).fetchall()
            rows = db.execute("SELECT role, content FROM munshi_history.messages WHERE owner = current_user AND conversation_id = %s ORDER BY sequence DESC LIMIT %s", (identifier, limit)).fetchall()
            return list(reversed(rows))

    def messages_with_timestamps(self, conversation_id):
        identifier = _uuid(conversation_id)
        if identifier is None:
            return []
        with self._lock, self._connect() as db:
            rows = db.execute("SELECT role, content, created_at FROM munshi_history.messages WHERE owner = current_user AND conversation_id = %s ORDER BY sequence", (identifier,)).fetchall()
            return [(role, content, _timestamp(created)) for role, content, created in rows]

    def message_records(self, conversation_id):
        identifier = _uuid(conversation_id)
        if identifier is None:
            return []
        with self._lock, self._connect() as db:
            rows = db.execute(
                "SELECT id, role, content, created_at FROM munshi_history.messages "
                "WHERE owner = current_user AND conversation_id = %s ORDER BY sequence",
                (identifier,),
            ).fetchall()
            return [ConversationMessage(_uuid(uid).hex, role, content, _timestamp(created))
                    for uid, role, content, created in rows]

    def append_turn(self, conversation_id, request, answer):
        identifier = _uuid(conversation_id)
        if identifier is None:
            raise ValueError("Invalid conversation ID.")
        now = datetime.now(UTC)
        title = " ".join(request.split())[:60].strip() or "New conversation"
        with self._lock, self._connect() as db:
            db.execute("INSERT INTO munshi_history.conversations (id, title, updated_at) VALUES (%s, %s, %s) ON CONFLICT (owner, id) DO NOTHING", (identifier, title, now))
            db.execute("SELECT id FROM munshi_history.conversations WHERE owner = current_user AND id = %s FOR UPDATE", (identifier,)).fetchone()
            for role, content in (("user", request), ("assistant", answer)):
                db.execute("INSERT INTO munshi_history.messages (id, conversation_id, role, content, created_at) VALUES (%s, %s, %s, %s, %s)", (uuid4(), identifier, role, content, now))
            db.execute("UPDATE munshi_history.conversations SET updated_at = %s WHERE owner = current_user AND id = %s", (now, identifier))

    def delete(self, conversation_id):
        identifier = _uuid(conversation_id)
        if identifier is None:
            return
        with self._lock, self._connect() as db:
            db.execute("DELETE FROM munshi_history.conversations WHERE owner = current_user AND id = %s", (identifier,))
            if self._current_id == identifier.hex:
                self._current_id = None
