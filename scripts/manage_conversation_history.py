"""Explicitly provision PostgreSQL history or copy a verified local snapshot."""

import argparse
import os
import sys
from pathlib import Path

from desktop_agent.infrastructure.paths import conversation_history_path


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    provision = commands.add_parser("provision", help="Provision a restricted PostgreSQL login")
    provision.add_argument("--role", required=True, help="Existing restricted per-user database login")
    transfer = commands.add_parser("transfer", help="Copy local history to the authenticated account")
    transfer.add_argument("--source", type=Path, default=conversation_history_path())
    transfer.add_argument("--backup", type=Path, required=True, help="New local backup path; must not already exist")
    args = parser.parse_args()
    if args.command == "provision":
        dsn = os.environ.get("MUNSHI_HISTORY_POSTGRES_ADMIN_DSN", "").strip()
        if not dsn:
            parser.error("Set MUNSHI_HISTORY_POSTGRES_ADMIN_DSN in the environment.")
        from desktop_agent.infrastructure.postgres_conversation_history import _psycopg, bootstrap_postgres_schema
        driver = _psycopg()
        if driver.conninfo.conninfo_to_dict(dsn).get("sslmode") != "verify-full":
            parser.error("The administrator connection requires sslmode=verify-full.")
        with driver.connect(dsn, connect_timeout=5) as connection:
            if not connection.pgconn.ssl_in_use:
                parser.error("The administrator connection requires TLS.")
            bootstrap_postgres_schema(connection, args.role)
        print("PostgreSQL history schema provisioned for the specified role.")
        return 0
    dsn = os.environ.get("MUNSHI_HISTORY_POSTGRES_DSN", "").strip()
    if not dsn:
        parser.error("Set MUNSHI_HISTORY_POSTGRES_DSN in the environment.")
    if not args.source.is_file():
        parser.error("The source database does not exist.")
    from desktop_agent.infrastructure.conversation_history import ConversationHistory
    from desktop_agent.infrastructure.history_transfer import transfer_history
    ConversationHistory(args.source).list_conversations()
    result = transfer_history(args.source, args.backup, dsn)
    print(f"Transfer completed: {result.conversations_added} conversations and {result.messages_added} messages added; backup: {result.backup_path}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception:
        print("History operation failed. Verify the database configuration and preserve your backups.", file=sys.stderr)
        raise SystemExit(1) from None
