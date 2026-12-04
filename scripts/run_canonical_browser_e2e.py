"""Run live React Playwright E2E against a real Python FastAPI canonical backend on PostgreSQL 16.

Provisions an ephemeral canonical schema (migrations 0001-0004) and a non-superuser
NOBYPASSRLS runtime role on CANONICAL_SCHEMA_TEST_DATABASE_URL, starts uvicorn serving
python-ddd-inventory's canonical_router with CORS enabled, mints a real HS256 JWT, and
executes react-ddd-inventory-client/tests/e2e/canonical.spec.ts with zero route mocks.
"""
from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from urllib.parse import urlparse, urlunparse

import jwt as pyjwt
import psycopg
from psycopg import sql
import uvicorn
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

ROOT = Path(__file__).resolve().parent.parent
PYTHON_REPO = ROOT / "python-ddd-inventory"
REACT_REPO = ROOT / "react-ddd-inventory-client"

sys.path.insert(0, str(ROOT))
from scripts.canonical_schema import run as apply_canonical_schema


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _playwright_cmd() -> list[str]:
    if os.name == "nt":
        local_cmd = REACT_REPO / "node_modules" / ".bin" / "playwright.cmd"
        if local_cmd.exists():
            return [str(local_cmd)]
    else:
        local_bin = REACT_REPO / "node_modules" / ".bin" / "playwright"
        if local_bin.exists():
            return [str(local_bin)]
    npx = shutil.which("npx.cmd") or shutil.which("npx") or "npx"
    return [npx, "playwright"]


def main() -> int:
    admin_dsn = os.environ.get("CANONICAL_SCHEMA_TEST_DATABASE_URL")
    if not admin_dsn:
        print(
            "ERROR: CANONICAL_SCHEMA_TEST_DATABASE_URL must be set to a PostgreSQL 16 DSN.",
            file=sys.stderr,
        )
        return 2

    suffix = uuid.uuid4().hex[:10]
    schema = f"canonical_e2e_{suffix}"
    app_role = f"canonical_e2e_app_{suffix}"
    app_pass = f"pass_{suffix}"
    jwt_secret = f"live_e2e_secret_{suffix}"

    parsed = urlparse(admin_dsn)
    netloc = f"{app_role}:{app_pass}@{parsed.hostname}:{parsed.port or 5432}"
    app_dsn = urlunparse(parsed._replace(netloc=netloc))

    with psycopg.connect(admin_dsn, autocommit=True, connect_timeout=10) as admin:
        with admin.transaction():
            apply_canonical_schema(admin, "apply", schema)
        admin.execute(
            sql.SQL(
                "CREATE ROLE {} LOGIN PASSWORD {} NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS"
            ).format(sql.Identifier(app_role), sql.Literal(app_pass))
        )
        admin.execute(
            sql.SQL("GRANT USAGE ON SCHEMA {} TO {}").format(
                sql.Identifier(schema), sql.Identifier(app_role)
            )
        )
        admin.execute(
            sql.SQL(
                "GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA {} TO {}"
            ).format(sql.Identifier(schema), sql.Identifier(app_role))
        )

    os.environ["STORAGE_MODE"] = "canonical"
    os.environ["CANONICAL_SCHEMA"] = schema
    os.environ["CANONICAL_DATABASE_URL"] = app_dsn
    os.environ["JWT_SECRET"] = jwt_secret

    sys.path.insert(0, str(PYTHON_REPO))
    from src.presentation.canonical_router import router as py_canonical_router

    api_app = FastAPI()
    api_app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @api_app.middleware("http")
    async def _auth(request: Request, call_next):
        auth = request.headers.get("Authorization", "")
        if auth.startswith("Bearer "):
            try:
                request.state.claims = pyjwt.decode(
                    auth[7:], jwt_secret, algorithms=["HS256"]
                )
            except Exception:
                return JSONResponse({"detail": "Invalid token"}, status_code=401)
        return await call_next(request)

    api_app.include_router(py_canonical_router)

    port = _find_free_port()
    config = uvicorn.Config(api_app, host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    for _ in range(50):
        if server.started:
            break
        time.sleep(0.2)

    if not server.started:
        print("ERROR: Canonical FastAPI server failed to start.", file=sys.stderr)
        return 1

    token = pyjwt.encode(
        {
            "sub": "u-e2e",
            "tenantId": "tenant-alpha",
            "roles": ["ADMIN"],
            "jti": f"e2e-{suffix}",
            "ver": 1,
        },
        jwt_secret,
        algorithm="HS256",
    )

    rc = 1
    try:
        env = {
            **os.environ,
            "LIVE_CANONICAL_API_URL": f"http://127.0.0.1:{port}",
            "LIVE_CANONICAL_JWT": token,
            "LIVE_CANONICAL_TENANT": "tenant-alpha",
        }
        cmd = [*_playwright_cmd(), "test", "tests/e2e/canonical.spec.ts"]
        proc = subprocess.run(cmd, cwd=str(REACT_REPO), env=env, text=True)
        rc = proc.returncode
    finally:
        server.should_exit = True
        thread.join(timeout=5)
        with psycopg.connect(admin_dsn, autocommit=True, connect_timeout=10) as admin:
            admin.execute(
                sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(
                    sql.Identifier(schema)
                )
            )
            admin.execute(
                sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(app_role))
            )

    return rc


if __name__ == "__main__":
    raise SystemExit(main())
