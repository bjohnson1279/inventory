"""Durable, tenant-isolated approvals on PostgreSQL 16 under a NOBYPASSRLS runtime role.

The schema is installed by the migration role; every backend then runs as a
``NOSUPERUSER NOBYPASSRLS`` role with DML grants only, so forced RLS is the
isolation boundary rather than application filters alone.

1. ``test_approval_tables_enforce_tenant_rls`` proves the migration 0006 contract directly:
   no context sees nothing, one tenant cannot read, update or insert another tenant's
   workflows, requests or decisions, one decider decides a request once, and only one open
   request may exist per referenced document.
2. ``test_backend_approvals_survive_restart_two_tenants`` runs each backend's approval path as
   that role in two separate processes. The first process configures a two-step workflow,
   opens two requests and records the first approval; the second process starts cold and must
   find the pending request where the first left it, then approve one request and reject the
   other. Along the way a body-supplied tenant is refused, another tenant can neither see nor
   decide the requests, the requester cannot approve their own request, and one person cannot
   decide a request twice.

Every backend is driven through its real entry point with the tenant and decider taken from a
verified token: PHP's CanonicalApprovalController, Express's authMiddleware + approval routes,
GraphQL's typeDefs + resolvers, and Python's canonical_router. A backend whose submodule pointer
predates its canonical approval repository, or its approver-role check, reports as xfailed until
the pointer moves.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import uuid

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
TRIGGER = 'purchase_order.place'
CONFIG = {
    'thresholds': [{'field': 'totalValueCents', 'operator': '>=', 'value': 100000}],
    'steps': [
        {'approverRoles': ['MANAGER'], 'requiredCount': 1, 'timeoutHours': 24},
        {'approverRoles': ['FINANCE'], 'requiredCount': 1, 'timeoutHours': 48},
    ],
}

# Actor -> (tenant, user). The tenant and user always come from the actor's signed token.
ACTORS = {
    'requester': (ALPHA, 'u-alpha-requester'),
    'manager': (ALPHA, 'u-alpha-manager'),
    'finance': (ALPHA, 'u-alpha-finance'),
    'beta': (BETA, 'u-beta-manager'),
}

# Actor -> role on its token. Role names differ in case from the steps' approverRoles on purpose:
# every backend compares roles case-insensitively. The requester is an admin, which lets it manage
# workflows but is not an approver role for either step.
ROLES = {'requester': 'admin', 'manager': 'manager', 'finance': 'finance', 'beta': 'manager'}

# PHP's controller takes the user's roles from the router (the user's stored roles), not a token.
PHP_ROLES = {actor: [role.title()] for actor, role in ROLES.items()}


def _open(key: str, ref: str, cents: int, **extra) -> dict:
    return {'key': key, 'actor': 'requester', 'op': 'open', 'args': {
        'triggerEvent': TRIGGER, 'referenceType': 'PurchaseOrder', 'referenceId': ref,
        'payload': {'totalValueCents': cents}, **extra,
    }}


def _decide(key: str, actor: str, ref_key: str, decision: str, notes: str | None = None) -> dict:
    args = {'id': {'ref': ref_key}, 'decision': decision}
    if notes is not None:
        args['notes'] = notes
    return {'key': key, 'actor': actor, 'op': 'decide', 'args': args}


# Phase one runs in one process. `{'ref': key}` names the id returned by an earlier step.
PHASE_ONE = [
    {'key': 'spoofWorkflow', 'actor': 'requester', 'op': 'createWorkflow',
     'args': {'tenantId': BETA, 'name': 'Spoof', 'triggerEvent': TRIGGER, 'config': CONFIG}},
    {'key': 'workflow', 'actor': 'requester', 'op': 'createWorkflow',
     'args': {'tenantId': ALPHA, 'name': 'Large purchase orders', 'triggerEvent': TRIGGER, 'config': CONFIG}},
    {'key': 'duplicateWorkflow', 'actor': 'requester', 'op': 'createWorkflow',
     'args': {'name': 'Second active', 'triggerEvent': TRIGGER, 'config': CONFIG}},
    _open('belowThreshold', 'PO-SMALL', 5000),
    _open('spoofOpen', 'PO-SPOOF', 250000, tenantId=BETA),
    _open('openApprove', 'PO-1', 250000),
    _open('openReject', 'PO-2', 150000),
    _open('duplicateOpen', 'PO-1', 250000),
    {'key': 'betaPending', 'actor': 'beta', 'op': 'pending', 'args': {}},
    {'key': 'betaGet', 'actor': 'beta', 'op': 'get', 'args': {'id': {'ref': 'openApprove'}}},
    _decide('betaDecide', 'beta', 'openApprove', 'APPROVED'),
    _decide('selfApprove', 'requester', 'openApprove', 'APPROVED'),
    _decide('badDecision', 'manager', 'openApprove', 'MAYBE'),
    _decide('wrongRole', 'finance', 'openApprove', 'APPROVED'),
    _decide('wrongRoleReject', 'finance', 'openApprove', 'REJECTED'),
    _decide('managerApprove', 'manager', 'openApprove', 'APPROVED', 'Within budget'),
    _decide('managerAgain', 'manager', 'openApprove', 'APPROVED'),
]

# Phase two runs in a fresh process that holds no state from phase one.
PHASE_TWO = [
    {'key': 'afterRestart', 'actor': 'requester', 'op': 'get', 'args': {'id': {'ref': 'openApprove'}}},
    {'key': 'pendingAfterRestart', 'actor': 'manager', 'op': 'pending', 'args': {}},
    _decide('financeApprove', 'finance', 'openApprove', 'APPROVE'),
    _decide('managerReject', 'manager', 'openReject', 'REJECTED', 'Not this quarter'),
    _decide('lateDecision', 'finance', 'openReject', 'APPROVED'),
    {'key': 'alphaPending', 'actor': 'manager', 'op': 'pending', 'args': {}},
    {'key': 'approved', 'actor': 'requester', 'op': 'get', 'args': {'id': {'ref': 'openApprove'}}},
]


@pytest.fixture
def restricted_store():
    admin_dsn = os.getenv('CANONICAL_SCHEMA_TEST_DATABASE_URL')
    if not admin_dsn:
        pytest.skip('Set CANONICAL_SCHEMA_TEST_DATABASE_URL for PostgreSQL approval tests')

    suffix = uuid.uuid4().hex[:12]
    schema = f'canonical_ap_{suffix}'
    role = f'canonical_ap_app_{suffix}'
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


def test_approval_tables_enforce_tenant_rls(restricted_store):
    app_dsn, schema = restricted_store['app_dsn'], restricted_store['schema']
    steps = json.dumps(CONFIG['steps'])
    with psycopg.connect(app_dsn, connect_timeout=5) as app:
        with app.transaction():
            _as_tenant(app, schema, ALPHA)
            app.execute(
                'INSERT INTO approval_workflows(tenant_id, id, name, trigger_event, config) VALUES (%s, %s, %s, %s, %s)',
                (ALPHA, 'wf-a', 'Alpha POs', TRIGGER, json.dumps(CONFIG)),
            )
            app.execute(
                'INSERT INTO approval_requests(tenant_id, id, workflow_id, trigger_event, reference_type, reference_id,'
                ' requester_id, steps) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)',
                (ALPHA, 'ar-a', 'wf-a', TRIGGER, 'PurchaseOrder', 'PO-1', 'u-req', steps),
            )
            app.execute(
                "INSERT INTO approval_decisions(tenant_id, id, request_id, step_index, decider_id, decision)"
                " VALUES (%s, 'ad-a', 'ar-a', 0, 'u-mgr', 'APPROVED')",
                (ALPHA,),
            )

        with app.transaction():
            _as_tenant(app, schema, None)
            for table in ('approval_workflows', 'approval_requests', 'approval_decisions'):
                assert app.execute(sql.SQL('SELECT count(*) FROM {}').format(sql.Identifier(table))).fetchone()[0] == 0, (
                    f'missing context must see no {table}'
                )

        with app.transaction():
            _as_tenant(app, schema, BETA)
            for table in ('approval_workflows', 'approval_requests', 'approval_decisions'):
                assert app.execute(sql.SQL('SELECT count(*) FROM {}').format(sql.Identifier(table))).fetchone()[0] == 0
            assert app.execute("UPDATE approval_requests SET status = 'APPROVED', decided_at = now() WHERE id = 'ar-a'").rowcount == 0
            assert app.execute("UPDATE approval_workflows SET is_active = false WHERE id = 'wf-a'").rowcount == 0

        for table, cols, values in (
            ('approval_workflows', '(tenant_id, id, name, trigger_event, config)', (ALPHA, 'wf-spoof', 'x', 'other', json.dumps(CONFIG))),
            ('approval_decisions', '(tenant_id, id, request_id, step_index, decider_id, decision)', (ALPHA, 'ad-spoof', 'ar-a', 0, 'u-x', 'APPROVED')),
        ):
            with pytest.raises(psycopg.errors.InsufficientPrivilege), app.transaction():
                _as_tenant(app, schema, BETA)
                app.execute(
                    sql.SQL('INSERT INTO {} {} VALUES ({})').format(
                        sql.Identifier(table), sql.SQL(cols), sql.SQL(', ').join(sql.Placeholder() * len(values))
                    ),
                    values,
                )

        with pytest.raises(psycopg.errors.UniqueViolation), app.transaction():
            _as_tenant(app, schema, ALPHA)
            app.execute(
                "INSERT INTO approval_decisions(tenant_id, id, request_id, step_index, decider_id, decision)"
                " VALUES (%s, 'ad-twice', 'ar-a', 1, 'u-mgr', 'APPROVED')",
                (ALPHA,),
            )

        with pytest.raises(psycopg.errors.UniqueViolation), app.transaction():
            _as_tenant(app, schema, ALPHA)
            app.execute(
                'INSERT INTO approval_requests(tenant_id, id, workflow_id, trigger_event, reference_type, reference_id,'
                ' requester_id, steps) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)',
                (ALPHA, 'ar-dup', 'wf-a', TRIGGER, 'PurchaseOrder', 'PO-1', 'u-req', steps),
            )

        with pytest.raises(psycopg.errors.UniqueViolation), app.transaction():
            _as_tenant(app, schema, ALPHA)
            app.execute(
                'INSERT INTO approval_workflows(tenant_id, id, name, trigger_event, config) VALUES (%s, %s, %s, %s, %s)',
                (ALPHA, 'wf-a2', 'Second active', TRIGGER, json.dumps(CONFIG)),
            )

        with pytest.raises(psycopg.errors.CheckViolation), app.transaction():
            _as_tenant(app, schema, ALPHA)
            app.execute("UPDATE approval_requests SET current_step = 2 WHERE id = 'ar-a'")

        with app.transaction():
            _as_tenant(app, schema, ALPHA)
            assert app.execute("SELECT status FROM approval_requests WHERE id = 'ar-a'").fetchone()[0] == 'PENDING'
            assert app.execute('SELECT count(*) FROM approval_decisions').fetchone()[0] == 1


def _tokens(secret: str) -> dict[str, str]:
    import jwt as pyjwt

    return {
        actor: pyjwt.encode(
            {'sub': user, 'actorId': user, 'userId': user, 'tenantId': tenant,
             'role': ROLES[actor], 'roles': [ROLES[actor].upper()], 'jti': f's-{user}', 'ver': 1,
             'permissions': ['approval:view', 'approval:manage', 'approval:approve']},
            secret,
            algorithm='HS256',
        )
        for actor, (tenant, user) in ACTORS.items()
    }


def _phases(drive_phase) -> dict:
    """Runs phase one, then phase two in a new process with phase one's ids carried over."""
    first = drive_phase(PHASE_ONE, {})
    ids = {key: (out.get('body') or {}).get('id') for key, out in first.items() if isinstance(out.get('body'), dict)}
    second = drive_phase(PHASE_TWO, {k: v for k, v in ids.items() if v})
    return {**first, **second}


PHP_DRIVER = r"""
require 'vendor/autoload.php';
use InventoryApp\Infrastructure\Canonical\CanonicalApprovalRepository;
use InventoryApp\Infrastructure\Http\Controllers\CanonicalApprovalController;
$pdo = new PDO(getenv('PDO_DSN'), getenv('PDO_USER'), getenv('PDO_PASS'), [PDO::ATTR_ERRMODE => PDO::ERRMODE_EXCEPTION]);
$ctl = new CanonicalApprovalController(new CanonicalApprovalRepository($pdo, getenv('CANONICAL_SCHEMA')));
$actors = json_decode(getenv('ACTORS'), true);
$roles = json_decode(getenv('ROLES'), true);
$ids = json_decode(getenv('PRIOR_IDS'), true) ?: [];
$out = [];
foreach (json_decode(getenv('STEPS'), true) as $step) {
    [$tenant, $user] = $actors[$step['actor']];
    $args = $step['args'];
    if (isset($args['id']['ref'])) { $args['id'] = $ids[$args['id']['ref']] ?? ''; }
    $r = match ($step['op']) {
        'createWorkflow' => $ctl->createWorkflow($tenant, $user, $args),
        'open' => $ctl->openRequest($tenant, $user, $args),
        'pending' => $ctl->listPending($tenant),
        'get' => $ctl->getRequest($tenant, $args['id']),
        'decide' => $ctl->decide($tenant, $user, $roles[$step['actor']], $args['id'], $args),
    };
    $out[$step['key']] = ['status' => $r->getStatusCode(), 'body' => json_decode($r->getContent(), true)];
    if (is_array($out[$step['key']]['body']) && isset($out[$step['key']]['body']['id'])) { $ids[$step['key']] = $out[$step['key']]['body']['id']; }
}
echo json_encode($out) . "\n";
"""


def _require_role_check(path, marker: str, repo: str) -> None:
    """xfails a backend whose submodule pointer predates the approver-role check."""
    if not path.exists():
        pytest.xfail(f'{repo} at this submodule pointer has no canonical approval repository')
    if marker not in path.read_text():
        pytest.xfail(f'{repo} at this submodule pointer does not check approverRoles on decide')


def _drive_php(store: dict) -> dict:
    _require_role_check(
        PHP_REPO / 'src/Infrastructure/Canonical/CanonicalApprovalRepository.php', 'deciderHoldsStepRole', 'php-ddd-inventory'
    )
    if not (PHP_REPO / 'vendor/autoload.php').exists():
        pytest.skip('php-ddd-inventory composer dependencies not installed')
    dsn, user, password = _to_pdo_dsn(store['app_dsn'])

    def phase(steps: list[dict], prior: dict) -> dict:
        return _run_php(PHP_REPO, PHP_DRIVER, {
            'PDO_DSN': dsn, 'PDO_USER': user, 'PDO_PASS': password, 'CANONICAL_SCHEMA': store['schema'],
            'ACTORS': json.dumps(ACTORS), 'ROLES': json.dumps(PHP_ROLES), 'STEPS': json.dumps(steps),
            'PRIOR_IDS': json.dumps(prior),
        })

    return _phases(phase)


# Shared by the Express and GraphQL drivers: walks the steps, resolving {ref} ids.
NODE_STEP_LOOP = r"""
async function runSteps(exec: (step: any, token: string, args: any) => Promise<{ status: number; body: any }>) {
  const tokens = JSON.parse(process.env.TOKENS!);
  const ids: Record<string, string> = JSON.parse(process.env.PRIOR_IDS || '{}');
  const out: any = {};
  for (const step of JSON.parse(process.env.STEPS!)) {
    const args = { ...step.args };
    if (args.id && typeof args.id === 'object') args.id = ids[args.id.ref] ?? '';
    const res = await exec(step, tokens[step.actor], args);
    out[step.key] = res;
    if (res.body && typeof res.body === 'object' && typeof res.body.id === 'string') ids[step.key] = res.body.id;
  }
  return out;
}
"""

# Runs the real authMiddleware and approval routes on Fastify, so tenant and decider come from the token.
EXPRESS_DRIVER = r"""
import fastify from 'fastify';
import { authMiddleware } from './src/infrastructure/http/middleware/auth';
import approvalRoutes from './src/infrastructure/http/routes/approval.routes';
import { closeCanonicalRuntime } from './src/infrastructure/canonical/CanonicalStorageRuntime';
""" + NODE_STEP_LOOP + r"""
(async () => {
  const app = fastify();
  app.addHook('onRequest', authMiddleware as any);
  app.register(approvalRoutes, { prefix: '/api/approvals' });
  const base = await app.listen({ port: 0, host: '127.0.0.1' });
  const call = async (method: string, path: string, token: string, body?: unknown) => {
    const res = await fetch(`${base}/api/approvals${path}`, {
      method,
      headers: { Authorization: `Bearer ${token}`, ...(body === undefined ? {} : { 'Content-Type': 'application/json' }) },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    return { status: res.status, body: await res.json() };
  };
  try {
    const out = await runSteps(async (step, token, args) => {
      switch (step.op) {
        case 'createWorkflow': return call('POST', '/workflows', token, args);
        case 'open': return call('POST', '/requests', token, args);
        case 'pending': return call('GET', '/pending', token);
        case 'get': return call('GET', `/${encodeURIComponent(args.id)}`, token);
        case 'decide': return call('POST', `/${encodeURIComponent(args.id)}/decide`, token, { decision: args.decision, notes: args.notes });
      }
      throw new Error(`unknown op ${step.op}`);
    });
    console.log(JSON.stringify(out));
  } finally {
    await app.close();
    await closeCanonicalRuntime();
  }
  process.exit(0);
})().catch((err) => { console.error(err); process.exit(1); });
"""


def _node_env(store: dict, steps: list[dict], prior: dict) -> dict[str, str]:
    secret = f'ap-secret-{uuid.uuid4().hex}'
    return {
        'STORAGE_MODE': 'canonical', 'CANONICAL_SCHEMA': store['schema'], 'CANONICAL_DATABASE_URL': store['app_dsn'],
        'JWT_SECRET': secret, 'TOKENS': json.dumps(_tokens(secret)), 'STEPS': json.dumps(steps),
        'PRIOR_IDS': json.dumps(prior),
    }


def _drive_express(store: dict) -> dict:
    _require_role_check(
        EXPRESS_REPO / 'src/infrastructure/canonical/CanonicalApprovalRepository.ts', 'deciderHoldsStepRole', 'js-ddd-inventory'
    )
    if not (EXPRESS_REPO / 'node_modules').exists():
        pytest.skip('js-ddd-inventory node_modules not installed')
    return _phases(lambda steps, prior: _run_node_ts(EXPRESS_REPO, EXPRESS_DRIVER, _node_env(store, steps, prior)))


# Executes the real typeDefs and resolvers; the auth context is built from a verified token as in
# src/index.ts. GraphQL errors carry extensions.http.status, which stands in for the REST status.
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
  const run = async (token: string, source: string, variableValues: any, okStatus: (data: any) => number) => {
    const auth = jwt.verify(token, process.env.JWT_SECRET!, { algorithms: ['HS256'] });
    const res: any = await graphql({ schema, source, variableValues, contextValue: { auth, canonicalStorage: getCanonicalRuntime() } });
    if (res.errors?.length) {
      const ext: any = res.errors[0].extensions || {};
      return { status: ext.http?.status ?? 500, body: { error: res.errors[0].message, code: ext.code } };
    }
    const data = Object.values(res.data)[0];
    return { status: okStatus(data), body: data };
  };
  const CREATE = `mutation($t: ID!, $n: String!, $e: String!, $c: String!) { createApprovalWorkflow(tenantId: $t, name: $n, triggerEvent: $e, config: $c) }`;
  const OPEN = `mutation($e: String!, $rt: String!, $ri: ID!, $p: JSON, $t: ID) { openApprovalRequest(triggerEvent: $e, referenceType: $rt, referenceId: $ri, payload: $p, tenantId: $t) }`;
  const PENDING = `query { pendingApprovalRequests }`;
  const GET = `query($id: ID!) { approvalRequest(id: $id) }`;
  const DECIDE = `mutation($id: ID!, $d: String!, $n: String) { submitApprovalDecision(requestId: $id, decision: $d, notes: $n) }`;
  const tenantOf = (token: string) => (jwt.decode(token) as any).tenantId;
  try {
    const out = await runSteps(async (step, token, args) => {
      switch (step.op) {
        case 'createWorkflow':
          return run(token, CREATE, { t: args.tenantId ?? tenantOf(token), n: args.name, e: args.triggerEvent, c: JSON.stringify(args.config) }, () => 201);
        case 'open':
          return run(token, OPEN, { e: args.triggerEvent, rt: args.referenceType, ri: args.referenceId, p: args.payload, t: args.tenantId }, (d) => (d && d.intercepted === false ? 200 : 201));
        case 'pending': return run(token, PENDING, {}, () => 200);
        case 'get': return run(token, GET, { id: args.id }, (d) => (d ? 200 : 404));
        case 'decide': return run(token, DECIDE, { id: args.id, d: args.decision, n: args.notes }, () => 200);
      }
      throw new Error(`unknown op ${step.op}`);
    });
    console.log(JSON.stringify(out));
  } finally {
    await closeCanonicalRuntime();
  }
  process.exit(0);
})().catch((err) => { console.error(err); process.exit(1); });
"""


def _drive_gql(store: dict) -> dict:
    _require_role_check(
        GQL_REPO / 'src/infrastructure/canonical/CanonicalApprovalRepository.ts', 'deciderHoldsStepRole', 'gql-ddd-inventory'
    )
    if not (GQL_REPO / 'node_modules').exists():
        pytest.skip('gql-ddd-inventory node_modules not installed')
    return _phases(lambda steps, prior: _run_node_ts(GQL_REPO, GQL_DRIVER, _node_env(store, steps, prior)))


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
    tokens = json.loads(os.environ['TOKENS'])
    ids = json.loads(os.environ.get('PRIOR_IDS') or '{}')
    base = '/api/v1/canonical/approvals'
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://py.test') as c:
            out = {}
            for step in json.loads(os.environ['STEPS']):
                args = dict(step['args'])
                if isinstance(args.get('id'), dict):
                    args['id'] = ids.get(args['id']['ref'], '')
                h = {'Authorization': f"Bearer {tokens[step['actor']]}"}
                op = step['op']
                if op == 'createWorkflow':
                    r = await c.post(base + '/workflows', headers=h, json=args)
                elif op == 'open':
                    r = await c.post(base + '/requests', headers=h, json=args)
                elif op == 'pending':
                    r = await c.get(base + '/pending', headers=h)
                elif op == 'get':
                    r = await c.get(f"{base}/{args['id']}", headers=h)
                else:
                    r = await c.post(f"{base}/{args['id']}/decide", headers=h,
                                     json={'decision': args['decision'], 'notes': args.get('notes')})
                out[step['key']] = {'status': r.status_code, 'body': r.json()}
                body = out[step['key']]['body']
                if isinstance(body, dict) and isinstance(body.get('id'), str):
                    ids[step['key']] = body['id']
            print(json.dumps(out))
    finally:
        await dispose_canonical_runtime()

asyncio.run(main())
"""


def _drive_python(store: dict) -> dict:
    _require_role_check(
        PYTHON_REPO / 'src/infrastructure/canonical/approval_repository.py', 'decider_holds_step_role', 'python-ddd-inventory'
    )

    def phase(steps: list[dict], prior: dict) -> dict:
        env = _node_env(store, steps, prior)
        proc = subprocess.run(
            [sys.executable, '-c', PYTHON_DRIVER],
            cwd=str(PYTHON_REPO),
            env={**os.environ, **env},
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert proc.returncode == 0, f'Python runner failed (rc={proc.returncode}):\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}'
        return json.loads([ln for ln in proc.stdout.splitlines() if ln.strip()][-1])

    return _phases(phase)


DRIVERS = {
    'php': _drive_php,
    'python': _drive_python,
    'express': _drive_express,
    'gql': _drive_gql,
}


@pytest.mark.parametrize('backend', sorted(DRIVERS))
def test_backend_approvals_survive_restart_two_tenants(restricted_store, backend):
    out = DRIVERS[backend](restricted_store)
    status = {key: res['status'] for key, res in out.items()}
    body = {key: res['body'] for key, res in out.items()}

    assert status['spoofWorkflow'] == 403, 'a body tenantId naming another tenant must be refused'
    assert status['workflow'] == 201
    assert status['duplicateWorkflow'] == 409, 'one active workflow per trigger'
    assert status['belowThreshold'] == 200 and body['belowThreshold'] == {'intercepted': False}
    assert status['spoofOpen'] == 403
    for key in ('openApprove', 'openReject'):
        assert status[key] == 201, f'{key}: {body[key]}'
        assert body[key]['tenantId'] == ALPHA
        assert body[key]['requesterId'] == ACTORS['requester'][1], 'the requester comes from the token'
        assert (body[key]['status'], body[key]['currentStep'], body[key]['totalSteps']) == ('PENDING', 0, 2)
    approve_id, reject_id = body['openApprove']['id'], body['openReject']['id']
    assert status['duplicateOpen'] == 409, 'one open request per referenced document'

    assert status['betaPending'] == 200
    assert {r['id'] for r in body['betaPending']} & {approve_id, reject_id} == set()
    assert status['betaGet'] == 404 and status['betaDecide'] == 404, 'another tenant must not see or decide'
    assert status['selfApprove'] == 403, 'the requester must not approve their own request'
    assert status['badDecision'] == 400
    for key in ('wrongRole', 'wrongRoleReject'):
        assert status[key] == 403, f'{key}: a decider without the current step role must be refused: {body[key]}'
    assert status['managerApprove'] == 200
    assert (body['managerApprove']['status'], body['managerApprove']['currentStep']) == ('PENDING', 1)
    assert status['managerAgain'] == 409, 'one decision per person per request'

    # Phase two: a fresh process finds the request exactly where phase one left it.
    assert status['afterRestart'] == 200
    restarted = body['afterRestart']
    assert (restarted['status'], restarted['currentStep']) == ('PENDING', 1)
    assert [(d['stepIndex'], d['deciderId'], d['decision'], d['notes']) for d in restarted['decisions']] == [
        (0, ACTORS['manager'][1], 'APPROVED', 'Within budget')
    ]
    assert {approve_id, reject_id} <= {r['id'] for r in body['pendingAfterRestart']}
    assert status['financeApprove'] == 200 and body['financeApprove']['status'] == 'APPROVED'
    assert status['managerReject'] == 200 and body['managerReject']['status'] == 'REJECTED'
    assert status['lateDecision'] == 409, 'a decided request accepts no further decisions'
    assert {r['id'] for r in body['alphaPending']} & {approve_id, reject_id} == set()
    assert status['approved'] == 200
    assert [d['deciderId'] for d in body['approved']['decisions']] == [ACTORS['manager'][1], ACTORS['finance'][1]]
    assert body['approved']['decidedAt'] is not None

    admin_dsn, schema = restricted_store['admin_dsn'], restricted_store['schema']
    with psycopg.connect(admin_dsn, connect_timeout=5) as admin:
        requests = admin.execute(
            sql.SQL('SELECT tenant_id, reference_id, status, decided_at IS NOT NULL FROM {}.approval_requests ORDER BY 2').format(
                sql.Identifier(schema)
            )
        ).fetchall()
        decisions = admin.execute(
            sql.SQL('SELECT tenant_id, step_index, decider_id, decision FROM {}.approval_decisions ORDER BY decided_at, step_index').format(
                sql.Identifier(schema)
            )
        ).fetchall()
        workflows = admin.execute(
            sql.SQL('SELECT tenant_id, trigger_event, is_active FROM {}.approval_workflows').format(sql.Identifier(schema))
        ).fetchall()
    assert requests == [(ALPHA, 'PO-1', 'APPROVED', True), (ALPHA, 'PO-2', 'REJECTED', True)]
    assert decisions == [
        (ALPHA, 0, ACTORS['manager'][1], 'APPROVED'),
        (ALPHA, 1, ACTORS['finance'][1], 'APPROVED'),
        (ALPHA, 0, ACTORS['manager'][1], 'REJECTED'),
    ]
    assert workflows == [(ALPHA, TRIGGER, True)]
