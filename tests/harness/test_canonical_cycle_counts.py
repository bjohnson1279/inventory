"""Two-tenant cycle-count isolation on PostgreSQL 16 under a NOBYPASSRLS runtime role.

The schema is installed by the migration role; every backend then runs as a
``NOSUPERUSER NOBYPASSRLS`` role with DML grants only, so forced RLS is the
isolation boundary rather than application filters alone.

1. ``test_cycle_count_tables_enforce_tenant_rls`` proves the migration 0005
   contract directly: no context sees nothing, one tenant cannot read, update or
   insert another tenant's counts or lines.
2. ``test_backend_cycle_counts_two_tenants_under_restricted_role`` runs each
   backend's cycle-count path as that role against two tenants that share a SKU:
   a body-supplied tenant is refused, counts are invisible and unsubmittable across
   tenants, and a submitted count reconciles only its own tenant's stock with a
   movement and a line in the same transaction.

Every backend is driven through its real entry point with the tenant taken from a verified
token: PHP's CycleCountController, Express's authMiddleware + cycleCountRouter, GraphQL's
typeDefs + resolvers, and Python's canonical_router. A backend whose submodule pointer predates
its canonical cycle-count repository reports as xfailed until the pointer moves.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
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
SKU, LOCATION = 'SKU-CC-1', 'loc-main'


@pytest.fixture
def restricted_store():
    admin_dsn = os.getenv('CANONICAL_SCHEMA_TEST_DATABASE_URL')
    if not admin_dsn:
        pytest.skip('Set CANONICAL_SCHEMA_TEST_DATABASE_URL for PostgreSQL cycle-count tests')

    suffix = uuid.uuid4().hex[:12]
    schema = f'canonical_cc_{suffix}'
    role = f'canonical_cc_app_{suffix}'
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

        # Seed both tenants with the same SKU and location ids at 10 units each.
        # The migration role owns the tables; seeding still sets context per tenant.
        admin.execute(sql.SQL('SET search_path TO {}').format(sql.Identifier(schema)))
        for tenant in (ALPHA, BETA):
            with admin.transaction():
                admin.execute("SELECT set_config('inventory.tenant_id', %s, true)", (tenant,))
                admin.execute('INSERT INTO tenants(id, name) VALUES (%s, %s)', (tenant, tenant.title()))
                admin.execute('INSERT INTO locations(tenant_id, id, name) VALUES (%s, %s, %s)', (tenant, LOCATION, 'Main'))
                admin.execute('INSERT INTO products(tenant_id, id, name) VALUES (%s, %s, %s)', (tenant, 'prod-cc', 'Widget'))
                admin.execute(
                    "INSERT INTO variants(tenant_id, id, product_id, sku, name, currency) VALUES (%s, %s, %s, %s, %s, 'USD')",
                    (tenant, 'var-cc', 'prod-cc', SKU, 'Widget'),
                )
                admin.execute(
                    'INSERT INTO stock(tenant_id, variant_id, location_id, quantity, version) VALUES (%s, %s, %s, 10, 1)',
                    (tenant, 'var-cc', LOCATION),
                )

    try:
        yield {'admin_dsn': admin_dsn, 'app_dsn': _replace_dsn_credentials(admin_dsn, role, password), 'schema': schema}
    finally:
        with psycopg.connect(admin_dsn, autocommit=True, connect_timeout=5) as admin:
            admin.execute(sql.SQL('DROP SCHEMA IF EXISTS {} CASCADE').format(sql.Identifier(schema)))
            admin.execute(sql.SQL('DROP ROLE IF EXISTS {}').format(sql.Identifier(role)))


def _as_tenant(conn: psycopg.Connection, schema: str, tenant: str | None) -> None:
    conn.execute(sql.SQL('SET LOCAL search_path TO {}').format(sql.Identifier(schema)))
    if tenant is not None:
        conn.execute("SELECT set_config('inventory.tenant_id', %s, true)", (tenant,))


def _stock(admin_dsn: str, schema: str, tenant: str) -> tuple[Decimal, int]:
    with psycopg.connect(admin_dsn, connect_timeout=5) as admin:
        row = admin.execute(
            sql.SQL('SELECT quantity, version FROM {}.stock WHERE tenant_id = %s AND variant_id = %s AND location_id = %s').format(
                sql.Identifier(schema)
            ),
            (tenant, 'var-cc', LOCATION),
        ).fetchone()
    return row[0], row[1]


def test_cycle_count_tables_enforce_tenant_rls(restricted_store):
    app_dsn, schema = restricted_store['app_dsn'], restricted_store['schema']
    with psycopg.connect(app_dsn, connect_timeout=5) as app:
        with app.transaction():
            _as_tenant(app, schema, ALPHA)
            app.execute("INSERT INTO cycle_counts(tenant_id, id, name) VALUES (%s, 'cc-a', 'Alpha count')", (ALPHA,))
            app.execute(
                "INSERT INTO cycle_count_lines(tenant_id, cycle_count_id, variant_id, location_id, previous_quantity, counted_quantity)"
                " VALUES (%s, 'cc-a', 'var-cc', %s, 10, 8)",
                (ALPHA, LOCATION),
            )

        with app.transaction():
            _as_tenant(app, schema, None)
            assert app.execute('SELECT count(*) FROM cycle_counts').fetchone()[0] == 0, 'missing context must see no rows'

        with app.transaction():
            _as_tenant(app, schema, BETA)
            assert app.execute('SELECT count(*) FROM cycle_counts').fetchone()[0] == 0
            assert app.execute('SELECT count(*) FROM cycle_count_lines').fetchone()[0] == 0
            assert app.execute("UPDATE cycle_counts SET name = 'hijacked' WHERE id = 'cc-a'").rowcount == 0

        with pytest.raises(psycopg.errors.InsufficientPrivilege), app.transaction():
            _as_tenant(app, schema, BETA)
            app.execute("INSERT INTO cycle_counts(tenant_id, id, name) VALUES (%s, 'cc-spoof', 'Spoofed')", (ALPHA,))

        with app.transaction():
            _as_tenant(app, schema, ALPHA)
            assert app.execute("SELECT name FROM cycle_counts WHERE id = 'cc-a'").fetchone()[0] == 'Alpha count'
            assert app.execute('SELECT count(*) FROM cycle_count_lines').fetchone()[0] == 1


PHP_DRIVER = r"""
require 'vendor/autoload.php';
use InventoryApp\Infrastructure\Canonical\CanonicalCycleCountRepository;
use InventoryApp\Infrastructure\Http\Controllers\CycleCountController;
$pdo = new PDO(getenv('PDO_DSN'), getenv('PDO_USER'), getenv('PDO_PASS'), [PDO::ATTR_ERRMODE => PDO::ERRMODE_EXCEPTION]);
$ctl = new CycleCountController(new CanonicalCycleCountRepository($pdo, getenv('CANONICAL_SCHEMA')));
$j = static fn ($r) => ['status' => $r->getStatusCode(), 'body' => json_decode($r->getContent(), true)];
$out = [];
$out['spoofStart'] = $j($ctl->start('tenant-alpha', ['tenantId' => 'tenant-beta', 'name' => 'Spoof']));
$out['start'] = $j($ctl->start('tenant-alpha', ['tenantId' => 'tenant-alpha', 'name' => 'Alpha count', 'locationId' => 'loc-main']));
$id = $out['start']['body']['id'];
$out['betaList'] = $j($ctl->list('tenant-beta'));
$out['betaSubmit'] = $j($ctl->submit('tenant-beta', ['id' => $id, 'countedLines' => [['sku' => 'SKU-CC-1', 'countedQuantity' => 0]]]));
$out['spoofSubmit'] = $j($ctl->submit('tenant-alpha', ['tenantId' => 'tenant-beta', 'id' => $id, 'countedLines' => []]));
$out['submit'] = $j($ctl->submit('tenant-alpha', ['id' => $id, 'countedLines' => [['sku' => 'SKU-CC-1', 'countedQuantity' => 8]]]));
$out['replay'] = $j($ctl->submit('tenant-alpha', ['id' => $id, 'countedLines' => [['sku' => 'SKU-CC-1', 'countedQuantity' => 1]]]));
$out['alphaList'] = $j($ctl->list('tenant-alpha'));
echo json_encode($out) . "\n";
"""


def _drive_php(store: dict) -> dict:
    if not (PHP_REPO / 'src/Infrastructure/Canonical/CanonicalCycleCountRepository.php').exists():
        pytest.xfail('php-ddd-inventory at this submodule pointer has no canonical cycle-count repository')
    if not (PHP_REPO / 'vendor/autoload.php').exists():
        pytest.skip('php-ddd-inventory composer dependencies not installed')
    dsn, user, password = _to_pdo_dsn(store['app_dsn'])
    out = _run_php(PHP_REPO, PHP_DRIVER, {
        'PDO_DSN': dsn, 'PDO_USER': user, 'PDO_PASS': password, 'CANONICAL_SCHEMA': store['schema'],
    })
    return _summarize_http(out)


def _tokens(secret: str) -> dict[str, str]:
    import jwt as pyjwt

    return {
        tenant: pyjwt.encode(
            {'sub': f'u-{tenant}', 'actorId': f'u-{tenant}', 'userId': f'u-{tenant}', 'tenantId': tenant,
             'role': 'admin', 'roles': ['ADMIN'], 'jti': f's-{tenant}', 'ver': 1},
            secret,
            algorithm='HS256',
        )
        for tenant in (ALPHA, BETA)
    }


def _summarize_http(out: dict) -> dict:
    """Reduces the HTTP-shaped driver output shared by Express and Python to the asserted fields."""
    return {
        'spoof_start_status': out['spoofStart']['status'],
        'start_status': out['start']['status'],
        'started_tenant': out['start']['body']['tenantId'],
        'count_id': out['start']['body']['id'],
        'beta_sees': [c['id'] for c in out['betaList']['body']],
        'beta_submit_status': out['betaSubmit']['status'],
        'spoof_submit_status': out['spoofSubmit']['status'],
        'submit_status': out['submit']['status'],
        'replay_status': out['replay']['status'],
        'alpha_statuses': {c['id']: c['status'] for c in out['alphaList']['body']},
    }


# Runs the real authMiddleware and cycleCountRouter on Fastify, so the tenant comes from the token.
EXPRESS_DRIVER = r"""
import fastify from 'fastify';
import { authMiddleware } from './src/infrastructure/http/middleware/auth';
import { cycleCountRouter } from './src/infrastructure/http/routes/cycleCount.routes';
import { closeCanonicalRuntime } from './src/infrastructure/canonical/CanonicalStorageRuntime';

(async () => {
  const app = fastify();
  app.addHook('onRequest', authMiddleware as any);
  app.register(cycleCountRouter, { prefix: '/api/cycle-counts' });
  const base = await app.listen({ port: 0, host: '127.0.0.1' });
  const call = async (method: string, path: string, token: string, body?: unknown) => {
    const res = await fetch(`${base}/api/cycle-counts${path}`, {
      method,
      headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    return { status: res.status, body: await res.json() };
  };
  const A = process.env.TOKEN_ALPHA!, B = process.env.TOKEN_BETA!;
  try {
    const out: any = {};
    out.spoofStart = await call('POST', '/start', A, { tenantId: 'tenant-beta', name: 'Spoof' });
    out.start = await call('POST', '/start', A, { tenantId: 'tenant-alpha', name: 'Alpha count', locationId: 'loc-main' });
    const id = out.start.body.id;
    out.betaList = await call('GET', '/', B);
    out.betaSubmit = await call('POST', '/submit', B, { id, countedLines: [{ sku: 'SKU-CC-1', countedQuantity: 0 }] });
    out.spoofSubmit = await call('POST', '/submit', A, { tenantId: 'tenant-beta', id, countedLines: [] });
    out.submit = await call('POST', '/submit', A, { id, countedLines: [{ sku: 'SKU-CC-1', countedQuantity: 8 }] });
    out.replay = await call('POST', '/submit', A, { id, countedLines: [{ sku: 'SKU-CC-1', countedQuantity: 1 }] });
    out.alphaList = await call('GET', '/', A);
    console.log(JSON.stringify(out));
  } finally {
    await app.close();
    await closeCanonicalRuntime();
  }
  process.exit(0);
})().catch((err) => { console.error(err); process.exit(1); });
"""


def _drive_express(store: dict) -> dict:
    if not (EXPRESS_REPO / 'src/infrastructure/canonical/CanonicalCycleCountRepository.ts').exists():
        pytest.xfail('js-ddd-inventory at this submodule pointer has no canonical cycle-count repository')
    if not (EXPRESS_REPO / 'node_modules').exists():
        pytest.skip('js-ddd-inventory node_modules not installed')
    secret = f'cc-secret-{uuid.uuid4().hex}'
    tokens = _tokens(secret)
    out = _run_node_ts(EXPRESS_REPO, EXPRESS_DRIVER, {
        'STORAGE_MODE': 'canonical', 'CANONICAL_SCHEMA': store['schema'], 'CANONICAL_DATABASE_URL': store['app_dsn'],
        'JWT_SECRET': secret, 'TOKEN_ALPHA': tokens[ALPHA], 'TOKEN_BETA': tokens[BETA],
    })
    return _summarize_http(out)



# Executes the real typeDefs and resolvers; the auth context is built from a verified token as in
# src/index.ts. GraphQL errors carry extensions.http.status, which stands in for the REST status.
GQL_DRIVER = r"""
import jwt from 'jsonwebtoken';
import { graphql } from 'graphql';
import { makeExecutableSchema } from '@graphql-tools/schema';
import { typeDefs } from './src/infrastructure/graphql/typeDefs';
import { resolvers } from './src/infrastructure/graphql/resolvers';
import { closeCanonicalRuntime, getCanonicalRuntime } from './src/infrastructure/canonical/CanonicalStorageRuntime';

(async () => {
  const schema = makeExecutableSchema({ typeDefs, resolvers: resolvers as any });
  const run = async (token: string, source: string, variableValues: any, okStatus: number) => {
    const auth = jwt.verify(token, process.env.JWT_SECRET!, { algorithms: ['HS256'] });
    const res: any = await graphql({ schema, source, variableValues, contextValue: { auth, canonicalStorage: getCanonicalRuntime() } });
    if (res.errors?.length) {
      const ext: any = res.errors[0].extensions || {};
      return { status: ext.http?.status ?? 500, body: { error: res.errors[0].message, code: ext.code } };
    }
    return { status: okStatus, body: Object.values(res.data)[0] };
  };
  const START = `mutation($t: ID!, $n: String!, $l: ID) { startCycleCount(tenantId: $t, name: $n, locationId: $l) { id tenantId name status } }`;
  const LIST = `query($t: ID!) { getCycleCounts(tenantId: $t) { id tenantId status } }`;
  const SUBMIT = `mutation($id: ID!, $lines: JSON!, $t: ID) { submitCycleCount(id: $id, countedLines: $lines, tenantId: $t) }`;
  const A = process.env.TOKEN_ALPHA!, B = process.env.TOKEN_BETA!;
  try {
    const out: any = {};
    out.spoofStart = await run(A, START, { t: 'tenant-beta', n: 'Spoof' }, 201);
    out.start = await run(A, START, { t: 'tenant-alpha', n: 'Alpha count', l: 'loc-main' }, 201);
    const id = out.start.body.id;
    out.betaList = await run(B, LIST, { t: 'tenant-beta' }, 200);
    out.betaSubmit = await run(B, SUBMIT, { id, lines: [{ sku: 'SKU-CC-1', countedQuantity: 0 }] }, 200);
    out.spoofSubmit = await run(A, SUBMIT, { id, lines: [], t: 'tenant-beta' }, 200);
    out.submit = await run(A, SUBMIT, { id, lines: [{ sku: 'SKU-CC-1', countedQuantity: 8 }] }, 200);
    out.replay = await run(A, SUBMIT, { id, lines: [{ sku: 'SKU-CC-1', countedQuantity: 1 }] }, 200);
    out.alphaList = await run(A, LIST, { t: 'tenant-alpha' }, 200);
    console.log(JSON.stringify(out));
  } finally {
    await closeCanonicalRuntime();
  }
  process.exit(0);
})().catch((err) => { console.error(err); process.exit(1); });
"""


def _drive_gql(store: dict) -> dict:
    if not (GQL_REPO / 'src/infrastructure/canonical/CanonicalCycleCountRepository.ts').exists():
        pytest.xfail('gql-ddd-inventory at this submodule pointer has no canonical cycle-count repository')
    if not (GQL_REPO / 'node_modules').exists():
        pytest.skip('gql-ddd-inventory node_modules not installed')
    secret = f'cc-secret-{uuid.uuid4().hex}'
    tokens = _tokens(secret)
    out = _run_node_ts(GQL_REPO, GQL_DRIVER, {
        'STORAGE_MODE': 'canonical', 'CANONICAL_SCHEMA': store['schema'], 'CANONICAL_DATABASE_URL': store['app_dsn'],
        'JWT_SECRET': secret, 'TOKEN_ALPHA': tokens[ALPHA], 'TOKEN_BETA': tokens[BETA],
    })
    return _summarize_http(out)



# Mounts the real canonical_router on FastAPI behind a token-verifying middleware, in a child
# process so the backend's `src` package never shares sys.modules with the other drivers.
PYTHON_DRIVER = r"""
import asyncio, json, os, sys
sys.path.insert(0, os.getcwd())
import httpx, jwt
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from src.infrastructure.canonical.runtime import dispose_canonical_runtime
from src.presentation.canonical_router import router

SECRET = os.environ['JWT_SECRET']
app = FastAPI()

@app.middleware('http')
async def auth(request: Request, call_next):
    header = request.headers.get('Authorization', '')
    if header.startswith('Bearer '):
        try:
            request.state.claims = jwt.decode(header[7:], SECRET, algorithms=['HS256'])
        except Exception:
            return JSONResponse({'detail': 'Invalid token'}, status_code=401)
    return await call_next(request)

app.include_router(router)

async def main():
    A, B = os.environ['TOKEN_ALPHA'], os.environ['TOKEN_BETA']
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://py.test') as c:
            async def call(method, path, token, body=None):
                r = await c.request(method, '/api/v1/canonical/cycle-counts' + path,
                                    headers={'Authorization': f'Bearer {token}'}, json=body)
                return {'status': r.status_code, 'body': r.json()}
            out = {}
            out['spoofStart'] = await call('POST', '/start', A, {'tenantId': 'tenant-beta', 'name': 'Spoof'})
            out['start'] = await call('POST', '/start', A, {'tenantId': 'tenant-alpha', 'name': 'Alpha count', 'locationId': 'loc-main'})
            cid = out['start']['body']['id']
            out['betaList'] = await call('GET', '', B)
            out['betaSubmit'] = await call('POST', '/submit', B, {'id': cid, 'countedLines': [{'sku': 'SKU-CC-1', 'countedQuantity': 0}]})
            out['spoofSubmit'] = await call('POST', '/submit', A, {'tenantId': 'tenant-beta', 'id': cid, 'countedLines': []})
            out['submit'] = await call('POST', '/submit', A, {'id': cid, 'countedLines': [{'sku': 'SKU-CC-1', 'countedQuantity': 8}]})
            out['replay'] = await call('POST', '/submit', A, {'id': cid, 'countedLines': [{'sku': 'SKU-CC-1', 'countedQuantity': 1}]})
            out['alphaList'] = await call('GET', '', A)
            print(json.dumps(out))
    finally:
        await dispose_canonical_runtime()

asyncio.run(main())
"""


def _drive_python(store: dict) -> dict:
    if not (PYTHON_REPO / 'src/infrastructure/canonical/cycle_count_repository.py').exists():
        pytest.xfail('python-ddd-inventory at this submodule pointer has no canonical cycle-count repository')
    secret = f'cc-secret-{uuid.uuid4().hex}'
    tokens = _tokens(secret)
    proc = subprocess.run(
        [sys.executable, '-c', PYTHON_DRIVER],
        cwd=str(PYTHON_REPO),
        env={**os.environ, 'STORAGE_MODE': 'canonical', 'CANONICAL_SCHEMA': store['schema'],
             'CANONICAL_DATABASE_URL': store['app_dsn'], 'JWT_SECRET': secret,
             'TOKEN_ALPHA': tokens[ALPHA], 'TOKEN_BETA': tokens[BETA]},
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode == 0, f'Python runner failed (rc={proc.returncode}):\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}'
    return _summarize_http(json.loads([ln for ln in proc.stdout.splitlines() if ln.strip()][-1]))


DRIVERS = {
    'php': _drive_php,
    'python': _drive_python,
    'express': _drive_express,
    'gql': _drive_gql,
}


@pytest.mark.parametrize('backend', sorted(DRIVERS))
def test_backend_cycle_counts_two_tenants_under_restricted_role(restricted_store, backend):
    result = DRIVERS[backend](restricted_store)
    admin_dsn, schema = restricted_store['admin_dsn'], restricted_store['schema']

    assert result['spoof_start_status'] == 403, 'a body tenantId naming another tenant must be refused'
    assert result['start_status'] == 201
    assert result['started_tenant'] == ALPHA, 'the count belongs to the authenticated tenant'
    assert result['count_id'] not in result['beta_sees'], 'another tenant must not list the count'
    assert result['beta_submit_status'] == 404, 'another tenant must not submit the count'
    assert result['spoof_submit_status'] == 403
    assert result['submit_status'] == 200
    assert result['replay_status'] == 409, 'a completed count must not reconcile stock again'
    assert result['alpha_statuses'][result['count_id']] == 'COMPLETED'

    assert _stock(admin_dsn, schema, ALPHA) == (Decimal('8'), 2), 'alpha stock reconciles to the counted quantity once'
    assert _stock(admin_dsn, schema, BETA) == (Decimal('10'), 1), 'beta stock with the same SKU is untouched'

    with psycopg.connect(admin_dsn, connect_timeout=5) as admin:
        q = sql.SQL('SELECT tenant_id, {} FROM {}.{} ORDER BY 1')
        movements = admin.execute(
            q.format(sql.Identifier('quantity_delta'), sql.Identifier(schema), sql.Identifier('stock_movements'))
        ).fetchall()
        lines = admin.execute(
            q.format(sql.Identifier('counted_quantity'), sql.Identifier(schema), sql.Identifier('cycle_count_lines'))
        ).fetchall()
    assert movements == [(ALPHA, Decimal('-2'))]
    assert lines == [(ALPHA, Decimal('8'))]
