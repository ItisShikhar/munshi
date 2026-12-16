"""Contract and fail-closed tests using a simulated psycopg connection.

These do not replace integration tests against an actual PostgreSQL server.
"""
import unittest
import sys
from types import ModuleType
from types import SimpleNamespace
from unittest.mock import Mock, patch
from contextlib import contextmanager
from datetime import UTC, datetime
from uuid import uuid4

from desktop_agent.application.conversation_store import HistoryStorageError
from desktop_agent.infrastructure.postgres_conversation_history import (
    PostgresConversationHistory,
    bootstrap_postgres_schema,
    secure_postgres_connection,
)


class Result:
    def __init__(self, one=None, all_rows=()):
        self.one = one
        self.all_rows = all_rows
    def fetchone(self):
        return self.one
    def fetchall(self):
        return list(self.all_rows)


class Connection:
    def __init__(self):
        self.role = (True, False, False, False)
        self.policies = [("conversations", True, True, False, False, 1, True),
                         ("messages", True, True, False, False, 1, True)]
        self.calls = []
        self.closed = False
        self.committed = False
        self.rolled_back = False
        self.fail_on = None

    @contextmanager
    def transaction(self):
        try:
            yield
        except BaseException:
            self.rolled_back = True
            raise
        else:
            self.committed = True

    def execute(self, query, params=None):
        self.calls.append((query, params))
        if self.fail_on and self.fail_on in query:
            raise OSError("sensitive DSN omitted")
        if "FROM pg_catalog.pg_roles r" in query:
            return Result(one=self.role)
        if "FROM pg_catalog.pg_class c" in query:
            return Result(all_rows=self.policies)
        if "SELECT 1 FROM munshi_history.conversations" in query:
            return Result(one=(1,))
        if "SELECT id, role, content, created_at" in query:
            return Result(all_rows=[(self.identifier, "user", "hello", datetime(2026, 1, 1, tzinfo=UTC))])
        if "SELECT role, content, created_at" in query:
            return Result(all_rows=[("user", "hello", datetime(2026, 1, 1, tzinfo=UTC))])
        if "SELECT role, content" in query:
            return Result(all_rows=[("assistant", "answer"), ("user", "question")])
        if "SELECT id, title, updated_at" in query:
            return Result(all_rows=[(self.identifier, "hello", datetime(2026, 1, 1, tzinfo=UTC))])
        return Result(one=(1,))

    def close(self):
        self.closed = True


class PostgresHistoryTests(unittest.TestCase):
    def test_message_records_expose_stable_ids(self):
        conn = Connection()
        conn.identifier = uuid4()
        store = PostgresConversationHistory("ignored", connect=lambda _: conn)
        records = store.message_records(uuid4().hex)
        self.assertEqual(records[0].id, conn.identifier.hex)
        self.assertEqual(records[0].content, "hello")

    def test_rejects_unsafe_roles_and_policies(self):
        for role in ((False, False, False, False), (True, True, False, False),
                     (True, False, True, False), (True, False, False, True)):
            conn = Connection()
            conn.role = role
            with self.assertRaises(HistoryStorageError):
                with secure_postgres_connection("ignored", connect=lambda _: conn):
                    self.fail("must not yield")
            self.assertTrue(conn.rolled_back)
            self.assertTrue(conn.closed)
        for policy in (("messages", False, True, False, False, 1, True),
                       ("messages", True, False, False, False, 1, True),
                       ("messages", True, True, True, False, 1, True),
                       ("messages", True, True, False, True, 1, True),
                       ("messages", True, True, False, False, 2, True),
                       ("messages", True, True, False, False, 1, False)):
            conn = Connection()
            conn.policies[1] = policy
            with self.assertRaises(HistoryStorageError):
                with secure_postgres_connection("ignored", connect=lambda _: conn):
                    self.fail("must not yield")
            self.assertTrue(conn.closed)

    def test_real_driver_requires_verified_tls_and_bounds_timeout(self):
        driver = SimpleNamespace(Error=OSError, conninfo=SimpleNamespace(conninfo_to_dict=Mock()), connect=Mock())
        with patch("desktop_agent.infrastructure.postgres_conversation_history._psycopg", return_value=driver):
            for mode in ("disable", "require", "verify-ca", None):
                driver.conninfo.conninfo_to_dict.return_value = {"sslmode": mode}
                with self.assertRaises(HistoryStorageError):
                    with secure_postgres_connection("ignored"):
                        self.fail("TLS must be verified before connecting")
            driver.connect.assert_not_called()
            for supplied, expected in (("2", 2), ("999", 5), ("0", 5)):
                conn = Connection()
                conn.pgconn = SimpleNamespace(ssl_in_use=True)
                driver.conninfo.conninfo_to_dict.return_value = {"sslmode": "verify-full", "connect_timeout": supplied}
                driver.connect.return_value = conn
                with secure_postgres_connection("ignored"):
                    pass
                self.assertEqual(driver.connect.call_args.kwargs["connect_timeout"], expected)
                self.assertTrue(conn.closed)
            conn = Connection()
            conn.pgconn = SimpleNamespace(ssl_in_use=False)
            driver.connect.return_value = conn
            with self.assertRaises(HistoryStorageError):
                with secure_postgres_connection("ignored"):
                    self.fail("must use TLS")
            self.assertTrue(conn.closed)

    def test_wrong_schema_version_fails_closed(self):
        conn = Connection()
        original = conn.execute
        def execute(query, params=None):
            if "schema_version" in query:
                return Result(one=(2,))
            return original(query, params)
        conn.execute = execute
        with self.assertRaises(HistoryStorageError):
            with secure_postgres_connection("ignored", connect=lambda _: conn):
                self.fail("unsupported schema should not open")
        self.assertTrue(conn.rolled_back)
        self.assertTrue(conn.closed)

    def test_bootstrap_wont_mutate_unknown_or_incompatible_schema(self):
        class ProvisionConnection(Connection):
            def __init__(self, version_table, version=1):
                super().__init__()
                self.version_table = version_table
                self.version = version
            def execute(self, query, params=None):
                self.calls.append((query, params))
                if "FROM pg_catalog.pg_roles WHERE" in query:
                    return Result(one=(False, False, True))
                if "to_regnamespace" in query:
                    return Result(one=("munshi_history",))
                if "to_regclass" in query:
                    return Result(one=(self.version_table,))
                if "schema_version" in query:
                    return Result(one=(self.version,))
                return Result(all_rows=[])
        module = ModuleType("psycopg")
        module.sql = SimpleNamespace()
        driver = SimpleNamespace(Error=OSError)
        with patch.dict(sys.modules, {"psycopg": module}), patch("desktop_agent.infrastructure.postgres_conversation_history._psycopg", return_value=driver):
            for table, version in ((None, 1), ("schema_version", 2), ("schema_version", 1)):
                conn = ProvisionConnection(table, version)
                with self.assertRaises(HistoryStorageError):
                    bootstrap_postgres_schema(conn, "individual_user")
                for query, _ in conn.calls:
                    self.assertFalse(query.lstrip().upper().startswith(("CREATE ", "ALTER ", "DROP ", "GRANT ", "REVOKE ")))
                self.assertTrue(conn.rolled_back)

    def test_append_is_atomic_and_ids_are_unique(self):
        conn = Connection()
        store = PostgresConversationHistory("ignored", connect=lambda _: conn)
        identifier = store.ensure_current()
        store.append_turn(identifier, "hello", "world")
        inserts = [(query, params) for query, params in conn.calls if "INSERT INTO munshi_history.messages" in query]
        self.assertEqual(len(inserts), 2)
        self.assertNotEqual(inserts[0][1][0], inserts[1][1][0])
        self.assertEqual([row[1][2] for row in inserts], ["user", "assistant"])
        self.assertTrue(conn.committed)
        self.assertTrue(conn.closed)
        conn = Connection()
        conn.fail_on = "INSERT INTO munshi_history.messages"
        store = PostgresConversationHistory("secret-dsn", connect=lambda _: conn)
        with self.assertRaises(HistoryStorageError) as error:
            store.append_turn(uuid4().hex, "hello", "world")
        self.assertNotIn("secret-dsn", str(error.exception))
        self.assertTrue(conn.rolled_back)
        self.assertFalse(conn.committed)
        self.assertTrue(conn.closed)

    def test_reads_preserve_application_contract(self):
        conn = Connection()
        conn.identifier = uuid4()
        store = PostgresConversationHistory("ignored", connect=lambda _: conn)
        self.assertTrue(store.select(conn.identifier.hex))
        self.assertEqual(store.current_id(), conn.identifier.hex)
        self.assertFalse(store.select("not-a-uuid"))
        self.assertEqual(store.list_conversations()[0][:2], (conn.identifier.hex, "hello"))
        self.assertEqual(store.messages(conn.identifier.hex, limit=2), [("user", "question"), ("assistant", "answer")])
        self.assertEqual(store.messages_with_timestamps(conn.identifier.hex)[0][2], "2026-01-01T00:00:00+00:00")
        for query, _ in conn.calls:
            if "munshi_history." in query and "schema_version" not in query:
                self.assertIn("owner = current_user", query)


if __name__ == "__main__":
    unittest.main()
