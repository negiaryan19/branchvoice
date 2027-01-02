"""Operator CLI for provisioning owner principals and sessions in PostgreSQL mode.

Keeps anonymous HTTP owner registration disabled by default while giving operators a
supported way to issue or revoke sessions without embedding secrets in URLs or logs.
"""

from __future__ import annotations

import argparse
import json
import os
import sys

from .agent_tasks import _validate_postgres_url
from .postgres_agent_store import PostgresAgentStore


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="BranchVoice PostgreSQL owner provisioning CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)

    create_p = sub.add_parser("issue-session", help="Create owner (if absent) and issue a new session token.")
    create_p.add_argument("--username", required=True, help="Owner username (1-64 characters).")

    revoke_p = sub.add_parser("revoke-session", help="Revoke a session using its full secret token.")
    revoke_p.add_argument(
        "--from-stdin",
        action="store_true",
        required=True,
        help="Read the full session token from stdin so it never appears in shell history or process args.",
    )

    args = parser.parse_args(argv)
    db_url = _validate_postgres_url(os.getenv("DATABASE_URL", ""))
    store = PostgresAgentStore(db_url, use_null_pool=True)
    try:
        if args.cmd == "issue-session":
            owner_id, session_token = store.ensure_owner(args.username)
            print(
                json.dumps(
                    {
                        "owner_id": owner_id,
                        "username": args.username.strip(),
                        "session_token": session_token,
                    }
                )
            )
            return 0
        token = sys.stdin.read().strip()
        if not token:
            print(json.dumps({"revoked": False, "detail": "Empty token on stdin."}), file=sys.stderr)
            return 2
        revoked = store.revoke_session(token)
        print(json.dumps({"revoked": bool(revoked)}))
        return 0
    finally:
        store.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
