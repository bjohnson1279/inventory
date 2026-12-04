"""Idempotent bootstrap for the canonical PostgreSQL schema and NOBYPASSRLS runtime role.

Used by docker-compose.canonical.yml's one-shot ``canonical-migrator`` service:
1. Applies all pending canonical migrations (0001..0004+) to ``CANONICAL_SCHEMA``.
2. Idempotently provisions an unprivileged runtime role (``NOSUPERUSER NOCREATEDB
   NOCREATEROLE NOBYPASSRLS``) and grants USAGE + DML privileges on the canonical schema.
3. Verifies zero physical drift via ``canonical_schema.run(conn, 'check', schema)``.
"""

from __future__ import annotations

import argparse
import os
import re
import sys

import psycopg
from psycopg import sql

from scripts.canonical_schema import run, validate_schema

_ROLE_RE = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")


def validate_role_name(role: str) -> str:
    if not _ROLE_RE.match(role):
        raise ValueError(f"Invalid PostgreSQL runtime role name: {role!r}")
    return role


def bootstrap_canonical_runtime(
    conn: psycopg.Connection,
    schema: str,
    runtime_role: str,
    runtime_password: str,
) -> dict:
    validate_schema(schema)
    validate_role_name(runtime_role)
    if not runtime_password:
        raise ValueError("runtime_password must be non-empty")

    apply_result = run(conn, "apply", schema)

    exists = conn.execute(
        "SELECT 1 FROM pg_roles WHERE rolname = %s",
        (runtime_role,),
    ).fetchone()
    if exists is None:
        conn.execute(
            sql.SQL(
                "CREATE ROLE {} LOGIN PASSWORD {} "
                "NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS"
            ).format(sql.Identifier(runtime_role), sql.Literal(runtime_password))
        )
    else:
        conn.execute(
            sql.SQL(
                "ALTER ROLE {} WITH LOGIN PASSWORD {} "
                "NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS"
            ).format(sql.Identifier(runtime_role), sql.Literal(runtime_password))
        )

    conn.execute(
        sql.SQL("GRANT USAGE ON SCHEMA {} TO {}").format(
            sql.Identifier(schema), sql.Identifier(runtime_role)
        )
    )
    conn.execute(
        sql.SQL(
            "GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA {} TO {}"
        ).format(sql.Identifier(schema), sql.Identifier(runtime_role))
    )
    conn.execute(
        sql.SQL(
            "ALTER DEFAULT PRIVILEGES IN SCHEMA {} "
            "GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO {}"
        ).format(sql.Identifier(schema), sql.Identifier(runtime_role))
    )

    check_result = run(conn, "check", schema)
    return {
        "schema": schema,
        "runtime_role": runtime_role,
        "applied": apply_result["applied"],
        "pending": check_result["pending"],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Bootstrap canonical PostgreSQL schema and runtime role.")
    parser.add_argument("--schema", default=os.getenv("CANONICAL_SCHEMA", "inventory"))
    parser.add_argument("--runtime-role", default=os.getenv("CANONICAL_RUNTIME_USER", "inventory_canonical_app"))
    parser.add_argument("--runtime-password", default=os.getenv("CANONICAL_RUNTIME_PASSWORD", ""))
    parser.add_argument("--database-url", default=os.getenv("CANONICAL_ADMIN_DATABASE_URL") or os.getenv("CANONICAL_DATABASE_URL", ""))
    args = parser.parse_args(argv)

    if not args.database_url:
        print("ERROR: CANONICAL_ADMIN_DATABASE_URL (or --database-url) is required", file=sys.stderr)
        return 2
    if not args.runtime_password:
        print("ERROR: CANONICAL_RUNTIME_PASSWORD (or --runtime-password) is required", file=sys.stderr)
        return 2

    with psycopg.connect(args.database_url, connect_timeout=10) as conn:
        result = bootstrap_canonical_runtime(
            conn,
            schema=args.schema,
            runtime_role=args.runtime_role,
            runtime_password=args.runtime_password,
        )
        conn.commit()
    print(
        f"Canonical bootstrap complete: schema={result['schema']} "
        f"role={result['runtime_role']} applied={result['applied']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
