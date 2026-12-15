"""Idempotent stock mutations on PostgreSQL 16 under a NOBYPASSRLS runtime role.

An offline scanner that loses its connection mid-request cannot know whether the server applied
the scan, so it sends the scan again. Every stock mutation therefore carries an idempotency key
(the ``Idempotency-Key`` header, or ``mutationId`` in the body), and each backend must:

* apply the first request with a key and record the stock row it produced on the movement (0007);
* answer a retry with the same key and request with that recorded outcome, ``replayed: true``,
  and no second change, even after a restart and even when the retries race each other;
* refuse the key for a different variant, location or quantity with 422, and a missing key
  with 400;
* keep keys per tenant, take the tenant only from the verified token, and not record a failed
  attempt, so the key can be used again once the failure is fixed.

1. ``test_movement_outcome_columns_follow_tenant_rls`` checks the 0007 columns under forced RLS.
2. ``test_backend_stock_mutations_are_idempotent`` drives each backend's real entry points, the
   canonical ``/stock/receive`` and ``/stock/dispatch`` routes and the ``/barcodes/scan`` route
   the client's offline queue replays (GraphQL: ``canonicalReceiveStock``,
   ``canonicalDispatchStock`` and ``scanBarcode``), in two processes. A backend whose submodule
   pointer predates its idempotent stock handler reports as xfailed until the pointer moves.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
import uuid
from decimal import Decimal

import psycopg
import pytest
from psycopg import sql

from scripts.canonical_schema import run
from tests.harness.test_canonical_shared_storage import (
    EXPRESS_REPO,
    GQL_REPO,
    PHP_REPO,
    PYTHON_REPO,
    _replace_dsn_credentials,
    _run_node_ts,
    _run_php,
    _to_pdo_dsn,
)

ALPHA, BETA = 'tenant-alpha', 'tenant-beta'
ACTORS = {'alpha': (ALPHA, 'u-alpha-clerk'), 'beta': (BETA, 'u-beta-clerk')}
PARALLEL = 4


def _step(key: str, op: str, args: dict, idem: str | None = None, actor: str = 'alpha') -> dict:
    return {'key': key, 'actor': actor, 'op': op, 'args': args, 'idem': idem}


def _scan(key: str, idem: str | None, context: str, amount: int, barcode: str = 'BC-1', actor: str = 'alpha', **extra) -> dict:
    return _step(key, 'scan', {'barcodeValue': barcode, 'context': context, 'scannedAmount': amount,
                               'locationId': 'loc-1', **extra}, idem, actor)


def _move(key: str, op: str, idem: str | None, quantity: int, **extra) -> dict:
    return _step(key, op, {'variantId': 'v-1', 'locationId': 'loc-1', 'quantity': quantity, **extra}, idem)


PHASE_ONE = [
    _move('receive', 'receive', 'r-1', 10),
    _move('receiveRetry', 'receive', 'r-1', 10),
    _move('receiveReuse', 'receive', 'r-1', 11),
    _move('dispatchUnderReceiveKey', 'dispatch', 'r-1', 10),
    _move('noKey', 'receive', None, 1),
    _scan('scanPos', 's-1', 'pos', 3),
    _scan('scanPosRetry', 's-1', 'pos', 3),
    _scan('scanReceiving', 's-2', 'receiving', 5),
    _move('dispatchTooMuch', 'dispatch', 'd-1', 100),
    _move('dispatchAfterFix', 'dispatch', 'd-1', 1),
    _scan('unknownBarcode', 's-404', 'pos', 1, barcode='BC-404'),
    _scan('spoofTenant', 's-spoof', 'pos', 1, tenantId=BETA),
    _scan('scanNoKey', None, 'pos', 1),
    # Same key value in another tenant is a different key.
    _scan('betaSameKey', 's-1', 'receiving', 2, actor='beta'),
]

# The race: PARALLEL identical scans with one key, all waiting in the database before any finishes.
PARALLEL_SCAN = _scan('parallel', 's-par', 'pos', 1)

# Phase two runs in a fresh process.
PHASE_TWO = [
    _move('receiveAfterRestart', 'receive', 'r-1', 10),
    _scan('scanAfterRestart', 's-1', 'pos', 3),
]


@pytest.fixture
def restricted_store():
    admin_dsn = os.getenv('CANONICAL_SCHEMA_TEST_DATABASE_URL')
    if not admin_dsn:
        pytest.skip('Set CANONICAL_SCHEMA_TEST_DATABASE_URL for PostgreSQL idempotency tests')

    suffix = uuid.uuid4().hex[:12]
    schema = f'canonical_id_{suffix}'
    role = f'canonical_id_app_{suffix}'
    password = f'pass_{suffix}'

    with psycopg.connect(admin_dsn, autocommit=True, connect_timeout=5) as admin:
        with admin.transaction():
            run(admin, 'apply', schema)
        admin.execute(
            sql.SQL('CREATE ROLE {} LOGIN PASSWORD {} NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS').format(
                sql.Identifier(role), sql.Literal(password)
            )
        )
        admin.execute(sql.SQL('GRANT USAGE ON SCHEMA {} TO {}').format(sql.Identifier(schema), sql.Identifier(role)))
        admin.execute(
            sql.SQL('GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA {} TO {}').format(
                sql.Identifier(schema), sql.Identifier(role)
            )
        )
        rolbypass = admin.execute('SELECT rolsuper OR rolbypassrls FROM pg_roles WHERE rolname = %s', (role,)).fetchone()[0]
        assert rolbypass is False, 'runtime role must not bypass RLS'

        admin.execute(sql.SQL('SET search_path TO {}').format(sql.Identifier(schema)))
        for tenant in (ALPHA, BETA):
            with admin.transaction():
                admin.execute("SELECT set_config('inventory.tenant_id', %s, true)", (tenant,))
                admin.execute('INSERT INTO tenants(id, name) VALUES (%s, %s)', (tenant, tenant.title()))
                admin.execute("INSERT INTO locations(tenant_id, id, name) VALUES (%s, 'loc-1', 'Main')", (tenant,))
                admin.execute("INSERT INTO products(tenant_id, id, name) VALUES (%s, 'p-1', 'Widget')", (tenant,))
                admin.execute(
                    "INSERT INTO variants(tenant_id, id, product_id, sku, name, currency) VALUES (%s, 'v-1', 'p-1', %s, 'Widget', 'USD')",
                    (tenant, f'SKU-{tenant}'),
                )
                # Both tenants register the same barcode value for their own variant.
                admin.execute("INSERT INTO barcodes(tenant_id, value, variant_id, is_primary) VALUES (%s, 'BC-1', 'v-1', true)", (tenant,))

    try:
        yield {'admin_dsn': admin_dsn, 'app_dsn': _replace_dsn_credentials(admin_dsn, role, password), 'schema': schema}
    finally:
        with psycopg.connect(admin_dsn, autocommit=True, connect_timeout=5) as admin:
            admin.execute(sql.SQL('DROP SCHEMA IF EXISTS {} CASCADE').format(sql.Identifier(schema)))
            admin.execute(sql.SQL('DROP ROLE IF EXISTS {}').format(sql.Identifier(role)))


def test_movement_outcome_columns_follow_tenant_rls(restricted_store):
    app_dsn, schema = restricted_store['app_dsn'], restricted_store['schema']
    with psycopg.connect(app_dsn, connect_timeout=5) as app:
        with app.transaction():
            app.execute(sql.SQL('SET LOCAL search_path TO {}').format(sql.Identifier(schema)))
            app.execute("SELECT set_config('inventory.tenant_id', %s, true)", (ALPHA,))
            app.execute("INSERT INTO stock(tenant_id, variant_id, location_id, quantity, version) VALUES (%s, 'v-1', 'loc-1', 4, 1)", (ALPHA,))
            app.execute(
                'INSERT INTO stock_movements(tenant_id, id, mutation_id, variant_id, location_id, quantity_delta, reason,'
                " quantity_after, version_after) VALUES (%s, 'mv-1', 'k-1', 'v-1', 'loc-1', 4, 'receive', 4, 1)",
                (ALPHA,),
            )
        with app.transaction():
            app.execute(sql.SQL('SET LOCAL search_path TO {}').format(sql.Identifier(schema)))
            app.execute("SELECT set_config('inventory.tenant_id', %s, true)", (BETA,))
            assert app.execute("SELECT count(*) FROM stock_movements WHERE mutation_id = 'k-1'").fetchone()[0] == 0
            # The same key in another tenant is a separate key.
            app.execute("INSERT INTO stock(tenant_id, variant_id, location_id, quantity, version) VALUES (%s, 'v-1', 'loc-1', 2, 1)", (BETA,))
            app.execute(
                'INSERT INTO stock_movements(tenant_id, id, mutation_id, variant_id, location_id, quantity_delta, reason,'
                " quantity_after, version_after) VALUES (%s, 'mv-1', 'k-1', 'v-1', 'loc-1', 2, 'receive', 2, 1)",
                (BETA,),
            )
        with pytest.raises(psycopg.errors.CheckViolation), app.transaction():
            app.execute(sql.SQL('SET LOCAL search_path TO {}').format(sql.Identifier(schema)))
            app.execute("SELECT set_config('inventory.tenant_id', %s, true)", (ALPHA,))
            app.execute(
                'INSERT INTO stock_movements(tenant_id, id, mutation_id, variant_id, location_id, quantity_delta, reason)'
                " VALUES (%s, 'mv-2', ' ', 'v-1', 'loc-1', 1, 'receive')",
                (ALPHA,),
            )


def _tokens(secret: str) -> dict[str, str]:
    import jwt as pyjwt

    return {
        actor: pyjwt.encode(
            {'sub': user, 'actorId': user, 'userId': user, 'tenantId': tenant, 'role': 'admin',
             'roles': ['ADMIN'], 'jti': f's-{user}', 'ver': 1,
             'permissions': ['inventory:receive', 'inventory:dispatch', 'barcode:scan']},
            secret,
            algorithm='HS256',
        )
        for actor, (tenant, user) in ACTORS.items()
    }


def _env(store: dict, steps: list[dict]) -> dict[str, str]:
    secret = f'id-secret-{uuid.uuid4().hex}'
    env = {
        'STORAGE_MODE': 'canonical', 'CANONICAL_SCHEMA': store['schema'], 'CANONICAL_DATABASE_URL': store['app_dsn'],
        'JWT_SECRET': secret, 'TOKENS': json.dumps(_tokens(secret)), 'STEPS': json.dumps(steps),
        'ACTORS': json.dumps(ACTORS),
    }
    return env


def _parallel_step(steps: list[dict]) -> list[dict]:
    """Marks the steps to be sent concurrently, PARALLEL times, inside one process."""
    return [{**s, 'parallel': PARALLEL} for s in steps]


# Node: shared step loop. A step with `parallel: n` is sent n times at once; its output is a list.
NODE_STEP_LOOP = r"""
async function runSteps(exec: (step: any, token: string) => Promise<any>) {
  const tokens = JSON.parse(process.env.TOKENS!);
  const out: any = {};
  for (const step of JSON.parse(process.env.STEPS!)) {
    if (step.parallel) {
      out[step.key] = await Promise.all(Array.from({ length: step.parallel }, () => exec(step, tokens[step.actor])));
    } else {
      out[step.key] = await exec(step, tokens[step.actor]);
    }
  }
  return out;
}
"""

EXPRESS_DRIVER = r"""
import fastify from 'fastify';
import { authMiddleware } from './src/infrastructure/http/middleware/auth';
import canonicalRoutes from './src/infrastructure/http/routes/canonical.routes';
import barcodeRoutes from './src/infrastructure/http/routes/barcode.routes';
import { closeCanonicalRuntime } from './src/infrastructure/canonical/CanonicalStorageRuntime';
""" + NODE_STEP_LOOP + r"""
(async () => {
  const app = fastify();
  app.addHook('onRequest', authMiddleware as any);
  app.register(canonicalRoutes, { prefix: '/api/v1/canonical' });
  app.register(barcodeRoutes, { prefix: '/api/barcodes' });
  const base = await app.listen({ port: 0, host: '127.0.0.1' });
  try {
    const out = await runSteps(async (step, token) => {
      const path = step.op === 'scan' ? '/api/barcodes/scan' : `/api/v1/canonical/stock/${step.op}`;
      const headers: Record<string, string> = { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' };
      if (step.idem) headers['Idempotency-Key'] = step.idem;
      const res = await fetch(`${base}${path}`, { method: 'POST', headers, body: JSON.stringify(step.args) });
      return { status: res.status, body: await res.json(), replayedHeader: res.headers.get('idempotent-replayed') };
    });
    console.log(JSON.stringify(out));
  } finally {
    await app.close();
    await closeCanonicalRuntime();
  }
  process.exit(0);
})().catch((err) => { console.error(err); process.exit(1); });
"""

# GraphQL has no headers per field, so the key travels as the idempotencyKey argument.
GQL_DRIVER = r"""
import jwt from 'jsonwebtoken';
import { graphql } from 'graphql';
import { makeExecutableSchema } from '@graphql-tools/schema';
import { typeDefs } from './src/infrastructure/graphql/typeDefs';
import { resolvers } from './src/infrastructure/graphql/resolvers';
import { closeCanonicalRuntime, getCanonicalRuntime } from './src/infrastructure/canonical/CanonicalStorageRuntime';
""" + NODE_STEP_LOOP + r"""
(async () => {
  const schema = makeExecutableSchema({ typeDefs, resolvers: resolvers as any });
  const MOVE = (field: string) => `mutation($v: ID!, $l: ID!, $q: Float!, $k: String, $t: ID) {
    ${field}(variantId: $v, locationId: $l, quantity: $q, idempotencyKey: $k, tenantId: $t) }`;
  const SCAN = `mutation($input: BarcodeScanInput!) { scanBarcode(input: $input) {
    status matchedSku quantityChange referenceId replayed quantity version locationId } }`;
  try {
    const out = await runSteps(async (step, token) => {
      const auth = jwt.verify(token, process.env.JWT_SECRET!, { algorithms: ['HS256'] });
      const a = step.args;
      const [source, variableValues] = step.op === 'scan'
        ? [SCAN, { input: { barcodeValue: a.barcodeValue, context: a.context, scannedAmount: a.scannedAmount,
            locationId: a.locationId, tenantId: a.tenantId, mutationId: step.idem ?? undefined } }]
        : [MOVE(step.op === 'receive' ? 'canonicalReceiveStock' : 'canonicalDispatchStock'),
           { v: a.variantId, l: a.locationId, q: a.quantity, k: step.idem ?? undefined, t: a.tenantId }];
      const res: any = await graphql({ schema, source, variableValues, contextValue: { auth, canonicalStorage: getCanonicalRuntime() } });
      if (res.errors?.length) {
        const ext: any = res.errors[0].extensions || {};
        return { status: ext.http?.status ?? 500, body: { error: res.errors[0].message, code: ext.code } };
      }
      return { status: 200, body: Object.values(res.data)[0], replayedHeader: null };
    });
    console.log(JSON.stringify(out));
  } finally {
    await closeCanonicalRuntime();
  }
  process.exit(0);
})().catch((err) => { console.error(err); process.exit(1); });
"""

PYTHON_DRIVER = r"""
import asyncio, json, os, sys
sys.path.insert(0, os.getcwd())
import httpx, jwt
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from src.infrastructure.canonical.runtime import dispose_canonical_runtime
from src.presentation.canonical_router import router, scan_router

SECRET = os.environ['JWT_SECRET']
app = FastAPI()

@app.middleware('http')
async def auth(request: Request, call_next):
    header = request.headers.get('Authorization', '')
    if header.startswith('Bearer '):
        try:
            claims = jwt.decode(header[7:], SECRET, algorithms=['HS256'])
        except Exception:
            return JSONResponse({'detail': 'Invalid token'}, status_code=401)
        request.state.claims = claims
        request.state.tenant_id = claims['tenantId']
        request.state.user_id = claims['sub']
        request.state.roles = claims.get('roles', [])
    return await call_next(request)

app.include_router(router)
app.include_router(scan_router, prefix='/api')

async def main():
    tokens = json.loads(os.environ['TOKENS'])
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://py.test') as c:
            async def send(step):
                h = {'Authorization': f"Bearer {tokens[step['actor']]}"}
                if step.get('idem'):
                    h['Idempotency-Key'] = step['idem']
                path = '/api/barcodes/scan' if step['op'] == 'scan' else f"/api/v1/canonical/stock/{step['op']}"
                r = await c.post(path, headers=h, json=step['args'])
                return {'status': r.status_code, 'body': r.json(), 'replayedHeader': r.headers.get('idempotent-replayed')}
            out = {}
            for step in json.loads(os.environ['STEPS']):
                if step.get('parallel'):
                    out[step['key']] = list(await asyncio.gather(*[send(step) for _ in range(step['parallel'])]))
                else:
                    out[step['key']] = await send(step)
            print(json.dumps(out))
    finally:
        await dispose_canonical_runtime()

asyncio.run(main())
"""

# PHP serves one request per process, so the race runs as separate PHP processes.
PHP_DRIVER = r"""
require 'vendor/autoload.php';
use InventoryApp\Infrastructure\Canonical\CanonicalStockMutationHandler;
$pdo = new PDO(getenv('PDO_DSN'), getenv('PDO_USER'), getenv('PDO_PASS'), [PDO::ATTR_ERRMODE => PDO::ERRMODE_EXCEPTION]);
$handler = CanonicalStockMutationHandler::forPdo($pdo, getenv('CANONICAL_SCHEMA'));
$actors = json_decode(getenv('ACTORS'), true);
$out = [];
foreach (json_decode(getenv('STEPS'), true) as $step) {
    [$tenant] = $actors[$step['actor']];
    $r = $step['op'] === 'scan'
        ? $handler->scan($tenant, $step['idem'], $step['args'])
        : $handler->mutate($step['op'], $tenant, $step['idem'], $step['args']);
    $out[$step['key']] = ['status' => $r['status'], 'body' => $r['body'], 'replayedHeader' => $r['headers']['Idempotent-Replayed'] ?? null];
}
echo json_encode($out) . "\n";
"""


def _require_handler(path, repo: str) -> None:
    if not path.exists():
        pytest.xfail(f'{repo} at this submodule pointer has no idempotent canonical stock handler')


def _last_json(stdout: str) -> dict:
    return json.loads([ln for ln in stdout.splitlines() if ln.strip()][-1])


def _race(store: dict, commands: list[tuple[list[str], str, dict[str, str]]], waiters: int) -> list[dict]:
    """Runs the parallel scans while the harness holds the stock row lock.

    Every request with the key reaches the database before any of them can finish: the
    first waits for the row, the rest wait behind it (on the key's lock, or on the row when a
    backend does not serialize by key). Releasing the row then lets them race. A backend that
    checks for the key without serializing on it applies the scan more than once or fails
    on the unique key, and the assertions below catch either.
    """
    admin_dsn, schema = store['admin_dsn'], store['schema']
    role = psycopg.conninfo.conninfo_to_dict(store['app_dsn'])['user']
    with psycopg.connect(admin_dsn, connect_timeout=5) as holder, psycopg.connect(admin_dsn, autocommit=True) as watcher:
        holder.execute(
            sql.SQL("SELECT 1 FROM {}.stock WHERE tenant_id = %s AND variant_id = 'v-1' FOR UPDATE").format(sql.Identifier(schema)),
            (ALPHA,),
        )
        procs = [
            subprocess.Popen(cmd, cwd=cwd, env={**os.environ, **env}, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            for cmd, cwd, env in commands
        ]
        try:
            deadline = time.time() + 90
            blocked = 0
            while time.time() < deadline:
                blocked = watcher.execute(
                    "SELECT count(*) FROM pg_stat_activity WHERE usename = %s AND wait_event_type = 'Lock'", (role,)
                ).fetchone()[0]
                if blocked >= waiters or any(p.poll() is not None for p in procs):
                    break
                time.sleep(0.1)
            assert blocked >= waiters, f'expected {waiters} requests waiting on the stock row or key, saw {blocked}'
        finally:
            holder.rollback()
        results = []
        for proc in procs:
            stdout, stderr = proc.communicate(timeout=90)
            assert proc.returncode == 0, f'race runner failed (rc={proc.returncode}):\nSTDOUT:\n{stdout}\nSTDERR:\n{stderr}'
            results.append(_last_json(stdout))
    return results


def _node_cmd(repo, driver: str) -> list[str]:
    ts_node_js = repo / 'node_modules' / 'ts-node' / 'dist' / 'bin.js'
    return [shutil.which('node') or 'node', str(ts_node_js), '--transpile-only', '-e', driver]


def _drive_node(repo, driver: str, store: dict) -> dict:
    first = _run_node_ts(repo, driver, _env(store, PHASE_ONE))
    [raced] = _race(store, [(_node_cmd(repo, driver), str(repo), _env(store, _parallel_step([PARALLEL_SCAN])))], PARALLEL)
    return {**first, **raced, **_run_node_ts(repo, driver, _env(store, PHASE_TWO))}


def _drive_express(store: dict) -> dict:
    _require_handler(EXPRESS_REPO / 'src/infrastructure/canonical/CanonicalStockMutationHandler.ts', 'js-ddd-inventory')
    if not (EXPRESS_REPO / 'node_modules').exists():
        pytest.skip('js-ddd-inventory node_modules not installed')
    return _drive_node(EXPRESS_REPO, EXPRESS_DRIVER, store)


def _drive_gql(store: dict) -> dict:
    _require_handler(GQL_REPO / 'src/infrastructure/canonical/CanonicalStockMutationHandler.ts', 'gql-ddd-inventory')
    if not (GQL_REPO / 'node_modules').exists():
        pytest.skip('gql-ddd-inventory node_modules not installed')
    return _drive_node(GQL_REPO, GQL_DRIVER, store)


def _drive_python(store: dict) -> dict:
    _require_handler(PYTHON_REPO / 'src/infrastructure/canonical/stock_mutation_handler.py', 'python-ddd-inventory')
    cmd = [sys.executable, '-c', PYTHON_DRIVER]

    def phase(steps: list[dict]) -> dict:
        proc = subprocess.run(cmd, cwd=str(PYTHON_REPO), env={**os.environ, **_env(store, steps)},
                              capture_output=True, text=True, timeout=90)
        assert proc.returncode == 0, f'Python runner failed (rc={proc.returncode}):\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}'
        return _last_json(proc.stdout)

    first = phase(PHASE_ONE)
    [raced] = _race(store, [(cmd, str(PYTHON_REPO), _env(store, _parallel_step([PARALLEL_SCAN])))], PARALLEL)
    return {**first, **raced, **phase(PHASE_TWO)}


def _drive_php(store: dict) -> dict:
    _require_handler(PHP_REPO / 'src/Infrastructure/Canonical/CanonicalStockMutationHandler.php', 'php-ddd-inventory')
    if not (PHP_REPO / 'vendor/autoload.php').exists():
        pytest.skip('php-ddd-inventory composer dependencies not installed')
    dsn, user, password = _to_pdo_dsn(store['app_dsn'])

    def env(steps: list[dict]) -> dict[str, str]:
        return {'PDO_DSN': dsn, 'PDO_USER': user, 'PDO_PASS': password, **_env(store, steps)}

    first = _run_php(PHP_REPO, PHP_DRIVER, env(PHASE_ONE))
    cmd = [shutil.which('php') or 'php', '-r', PHP_DRIVER]
    racers = _race(store, [(cmd, str(PHP_REPO), env([PARALLEL_SCAN])) for _ in range(PARALLEL)], PARALLEL)
    return {**first, 'parallel': [r['parallel'] for r in racers], **_run_php(PHP_REPO, PHP_DRIVER, env(PHASE_TWO))}


DRIVERS = {
    'express': _drive_express,
    'gql': _drive_gql,
    'php': _drive_php,
    'python': _drive_python,
}


def _stock(body: dict) -> tuple[Decimal, int]:
    return Decimal(str(body['quantity'])), int(body['version'])


@pytest.mark.parametrize('backend', sorted(DRIVERS))
def test_backend_stock_mutations_are_idempotent(restricted_store, backend):
    out = DRIVERS[backend](restricted_store)
    status = {k: (v['status'] if isinstance(v, dict) else None) for k, v in out.items()}
    body = {k: (v['body'] if isinstance(v, dict) else None) for k, v in out.items()}
    rest = backend != 'gql'

    assert status['receive'] == 200, body['receive']
    assert body['receive']['replayed'] is False
    assert _stock(body['receive']) == (Decimal('10'), 1)

    assert status['receiveRetry'] == 200 and body['receiveRetry']['replayed'] is True, 'a retry replays'
    assert _stock(body['receiveRetry']) == (Decimal('10'), 1)
    if rest:
        assert out['receiveRetry']['replayedHeader'] == 'true'
        assert out['receive']['replayedHeader'] in (None, '')

    assert status['receiveReuse'] == 422, 'one key, one request'
    assert status['dispatchUnderReceiveKey'] == 422
    assert status['noKey'] == 400, 'stock mutations need a key'

    assert status['scanPos'] == 200, body['scanPos']
    assert body['scanPos']['status'] == 'APPLIED' and body['scanPos']['quantityChange'] == -3
    assert _stock(body['scanPos']) == (Decimal('7'), 2)
    assert status['scanPosRetry'] == 200 and body['scanPosRetry']['status'] == 'REPLAYED'
    assert _stock(body['scanPosRetry']) == (Decimal('7'), 2)
    assert status['scanReceiving'] == 200 and _stock(body['scanReceiving']) == (Decimal('12'), 3)

    assert status['dispatchTooMuch'] == 409
    assert status['dispatchAfterFix'] == 200, 'a failed attempt is not recorded, so its key can be used again'
    assert _stock(body['dispatchAfterFix']) == (Decimal('11'), 4)

    assert status['unknownBarcode'] == 404
    assert status['spoofTenant'] == 403, 'a body tenantId naming another tenant is refused'
    assert status['scanNoKey'] == 400
    assert status['betaSameKey'] == 200 and body['betaSameKey']['status'] == 'APPLIED', 'keys are per tenant'
    assert _stock(body['betaSameKey']) == (Decimal('2'), 1)

    racers = out['parallel']
    assert [r['status'] for r in racers] == [200] * PARALLEL, racers
    assert sorted(r['body']['status'] for r in racers) == ['APPLIED'] + ['REPLAYED'] * (PARALLEL - 1), racers
    assert {_stock(r['body']) for r in racers} == {(Decimal('10'), 5)}

    # A fresh process replays the original outcome, not the current row.
    assert status['receiveAfterRestart'] == 200 and body['receiveAfterRestart']['replayed'] is True
    assert _stock(body['receiveAfterRestart']) == (Decimal('10'), 1)
    assert body['scanAfterRestart']['status'] == 'REPLAYED' and _stock(body['scanAfterRestart']) == (Decimal('7'), 2)

    admin_dsn, schema = restricted_store['admin_dsn'], restricted_store['schema']
    with psycopg.connect(admin_dsn, connect_timeout=5) as admin:
        stock = admin.execute(
            sql.SQL('SELECT tenant_id, quantity, version FROM {}.stock ORDER BY tenant_id').format(sql.Identifier(schema))
        ).fetchall()
        movements = admin.execute(
            sql.SQL('SELECT tenant_id, mutation_id, quantity_delta, quantity_after, version_after FROM {}.stock_movements'
                    ' ORDER BY tenant_id, version_after').format(sql.Identifier(schema))
        ).fetchall()
    assert [(t, Decimal(q), v) for t, q, v in stock] == [(ALPHA, Decimal('10'), 5), (BETA, Decimal('2'), 1)]
    assert [(t, k, Decimal(d), Decimal(q), v) for t, k, d, q, v in movements] == [
        (ALPHA, 'r-1', Decimal('10'), Decimal('10'), 1),
        (ALPHA, 's-1', Decimal('-3'), Decimal('7'), 2),
        (ALPHA, 's-2', Decimal('5'), Decimal('12'), 3),
        (ALPHA, 'd-1', Decimal('-1'), Decimal('11'), 4),
        (ALPHA, 's-par', Decimal('-1'), Decimal('10'), 5),
        (BETA, 's-1', Decimal('2'), Decimal('2'), 1),
    ]
