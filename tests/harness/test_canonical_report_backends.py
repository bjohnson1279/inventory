"""Every backend's reports, exports and schedules on PostgreSQL 16 under a NOBYPASSRLS role.

``test_canonical_reports.py`` proves what the schema's report functions return. This file proves
that each backend reaches them through its real entry point: the tenant and actor come from a
verified token, statuses match, and the downloaded file has the same bytes whichever backend
serves it. A schedule and an export created in one process are then found by a cold second one.

A backend whose submodule pointer predates its canonical reports xfails until the pointer moves.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys

import psycopg
import pytest
from psycopg import sql

from tests.harness.test_canonical_approvals import (  # noqa: F401
    ALPHA,
    BETA,
    NODE_STEP_LOOP,
    _as_tenant,
    _node_env,
    restricted_store,
)
from tests.harness.test_canonical_shared_storage import (
    EXPRESS_REPO,
    GQL_REPO,
    PHP_REPO,
    PYTHON_REPO,
    _run_node_ts,
    _run_php,
    _to_pdo_dsn,
)

# Actor -> (tenant, user, role, permissions); all of it comes from the actor's signed token.
ACTORS = {
    'manager': (ALPHA, 'u-alpha', 'manager', ['reports:read', 'reports:write']),
    'clerk': (ALPHA, 'u-clerk', 'warehouse_operator', ['inventory:read']),
    'beta': (BETA, 'u-beta', 'manager', ['reports:read', 'reports:write']),
}
CSV = (
    'sku,locationId,quantity,allocated,available,inTransit,baseUnit,stockVersion\r\n'
    "'=HYPERLINK(1),shop,3,0,3,0,each,0\r\n"
    'A-1,shop,7.5,2,5.5,0,each,0\r\n'
)


def _step(key: str, op: str, actor: str = 'manager', ref: str | None = None, **args) -> dict:
    return {'key': key, 'actor': actor, 'op': op, 'args': {**args, **({'id': {'ref': ref}} if ref else {})}}


PHASE_ONE = [
    _step('spoofCreate', 'create', name='Spoof', type='STOCK', filters={}, tenantId=BETA),
    _step('clerkCreate', 'create', actor='clerk', name='No', type='STOCK', filters={}),
    _step('clerkList', 'list', actor='clerk'),
    _step('report', 'create', name='Shop stock', type='STOCK', filters={'locationId': 'shop'}),
    _step('badType', 'create', name='Bad', type='NONSENSE', filters={}),
    _step('badFilter', 'create', name='Bad', type='STOCK', filters={'asOf': '2026-01-01'}),
    _step('list', 'list'),
    _step('betaList', 'list', actor='beta'),
    _step('run', 'run', ref='report', format='csv'),
    _step('badFormat', 'run', ref='report', format='pdf'),
    _step('betaRun', 'run', actor='beta', ref='report', format='csv'),
    _step('get', 'get', ref='run'),
    _step('betaGet', 'get', actor='beta', ref='run'),
    _step('content', 'content', ref='run'),
    _step('betaContent', 'content', actor='beta', ref='run'),
    _step('long', 'create', name='Moves', type='MOVEMENTS', filters={}),
    _step('longRun', 'run', ref='long', format='csv'),
    _step('longContent', 'content', ref='longRun'),
    _step('schedule', 'schedule', ref='report', cronExpression='0 9 * * *', format='json', deliveryMethod='INTERNAL'),
    _step('badCron', 'schedule', ref='report', cronExpression='every day'),
    _step('betaSchedule', 'schedule', actor='beta', ref='report', cronExpression='0 9 * * *'),
    _step('paused', 'setActive', ref='schedule', active=False),
    _step('resumed', 'setActive', ref='schedule', active=True),
    _step('betaPause', 'setActive', actor='beta', ref='schedule', active=False),
    _step('nothingDue', 'runDue'),
]
# Runs in a new process, after the schedule has come due.
PHASE_TWO = [
    _step('betaDue', 'runDue', actor='beta'),
    _step('due', 'runDue'),
    _step('dueAgain', 'runDue'),
    _step('schedules', 'schedules'),
    _step('betaSchedules', 'schedules', actor='beta'),
    _step('history', 'history'),
    _step('betaHistory', 'history', actor='beta'),
    _step('contentAfterRestart', 'content', ref='run'),
]


@pytest.fixture
def store(restricted_store):  # noqa: F811
    with psycopg.connect(restricted_store['app_dsn'], connect_timeout=5) as conn, conn.transaction():
        _as_tenant(conn, restricted_store['schema'], ALPHA)
        conn.execute("INSERT INTO locations(tenant_id,id,name) VALUES (%s,'shop','Front')", (ALPHA,))
        conn.execute("INSERT INTO products(tenant_id,id,name) VALUES (%s,'p','Shirt')", (ALPHA,))
        for variant, sku, quantity, allocated in (('v1', 'A-1', '7.5', 2), ('v2', '=HYPERLINK(1)', 3, 0)):
            conn.execute("INSERT INTO variants(tenant_id,id,product_id,sku,name,currency) VALUES (%s,%s,'p',%s,'n','USD')", (ALPHA, variant, sku))
            conn.execute("INSERT INTO stock(tenant_id,variant_id,location_id,quantity,allocated) VALUES (%s,%s,'shop',%s,%s)", (ALPHA, variant, quantity, allocated))
        conn.execute(
            "INSERT INTO stock_movements(tenant_id,id,mutation_id,variant_id,location_id,quantity_delta,reason,occurred_at,quantity_after,version_after)"
            " SELECT %s, 'x'||n, 'x'||n, 'v1', 'shop', 1, 'move', now(), 1, 1 FROM generate_series(1, 10001) n", (ALPHA,))
    return restricted_store


def _env(store: dict, steps: list[dict], prior: dict) -> dict[str, str]:
    import jwt as pyjwt

    env = _node_env(store, steps, prior)
    env['TOKENS'] = json.dumps({
        actor: pyjwt.encode(
            {'sub': user, 'id': user, 'actorId': user, 'userId': user, 'tenantId': tenant, 'role': role, 'roles': [role.upper()],
             'permissions': permissions, 'jti': f's-{user}', 'ver': 1}, env['JWT_SECRET'], algorithm='HS256')
        for actor, (tenant, user, role, permissions) in ACTORS.items()
    })
    return env


def _require(path, repo: str) -> None:
    if not path.exists():
        pytest.xfail(f'{repo} at this submodule pointer has no canonical reports')


# Every driver answers {status, body}; ids are read from body.report, body.execution or body.schedule.
NODE_LOOP = NODE_STEP_LOOP.replace(
    "if (res.body && typeof res.body === 'object' && typeof res.body.id === 'string') ids[step.key] = res.body.id;",
    'const made = res.body?.report ?? res.body?.execution ?? res.body?.schedule; if (made?.id) ids[step.key] = made.id;',
)

EXPRESS_DRIVER = r"""
import fastify from 'fastify';
import { authMiddleware } from './src/infrastructure/http/middleware/auth';
import reportRoutes from './src/infrastructure/http/routes/report.routes';
import { closeCanonicalRuntime } from './src/infrastructure/canonical/CanonicalStorageRuntime';
""" + NODE_LOOP + r"""
(async () => {
  const app = fastify();
  app.addHook('onRequest', authMiddleware as any);
  app.register(reportRoutes, { prefix: '/api/reports' });
  const base = await app.listen({ port: 0, host: '127.0.0.1' });
  const call = async (method: string, path: string, token: string, body?: unknown) => {
    const res = await fetch(`${base}/api/reports${path}`, {
      method,
      headers: { Authorization: `Bearer ${token}`, ...(body === undefined ? {} : { 'Content-Type': 'application/json' }) },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    const text = await res.text();
    if (path.endsWith('/content') && res.status === 200) {
      return { status: 200, body: { contentType: res.headers.get('content-type'), disposition: res.headers.get('content-disposition'), content: text } };
    }
    return { status: res.status, body: JSON.parse(text) };
  };
  try {
    console.log(JSON.stringify(await runSteps(async (step, token, { id, ...args }) => {
      const at = encodeURIComponent(id ?? '');
      switch (step.op) {
        case 'create': return call('POST', '', token, args);
        case 'list': return call('GET', '', token);
        case 'run': return call('POST', `/${at}/execute`, token, args);
        case 'get': return call('GET', `/executions/${at}`, token);
        case 'content': return call('GET', `/executions/${at}/content`, token);
        case 'history': return call('GET', '/executions', token);
        case 'schedule': return call('POST', `/${at}/schedule`, token, args);
        case 'schedules': return call('GET', '/schedules', token);
        case 'setActive': return call('POST', `/schedules/${at}/active`, token, args);
        case 'runDue': return call('POST', '/scheduler/tick', token);
      }
      throw new Error(`unknown op ${step.op}`);
    })));
  } finally {
    await app.close();
    await closeCanonicalRuntime();
  }
  process.exit(0);
})().catch((err) => { console.error(err); process.exit(1); });
"""

GQL_DRIVER = r"""
import jwt from 'jsonwebtoken';
import { graphql } from 'graphql';
import { makeExecutableSchema } from '@graphql-tools/schema';
import { typeDefs } from './src/infrastructure/graphql/typeDefs';
import { resolvers } from './src/infrastructure/graphql/resolvers';
import { reportTypeDefs } from './src/infrastructure/graphql/reportTypeDefs';
import { reportResolvers } from './src/infrastructure/graphql/reportResolvers';
import { closeCanonicalRuntime, getCanonicalRuntime } from './src/infrastructure/canonical/CanonicalStorageRuntime';
""" + NODE_LOOP + r"""
const REPORT = 'id tenantId name type filters createdBy createdAt';
const EXECUTION = 'id reportDefinitionId scheduleId status format rowCount complete error requestedBy createdAt completedAt';
const SCHEDULE = 'id reportDefinitionId cronExpression format deliveryMethod active nextRunAt lastRunAt';
const OPS: Record<string, [string, number, string]> = {
  create: [`mutation($name: String!, $type: String!, $filters: String, $tenantId: ID) { report: createReport(name: $name, type: $type, filters: $filters, tenantId: $tenantId) { ${REPORT} } }`, 201, ''],
  list: [`query { reports { ${REPORT} } }`, 200, ''],
  run: [`mutation($id: ID!, $format: String) { execution: executeReport(id: $id, format: $format) { ${EXECUTION} } }`, 202, ''],
  get: [`query($id: ID!) { execution: reportExecution(id: $id) { ${EXECUTION} } }`, 200, 'execution'],
  content: [`query($id: ID!) { content: reportContent(id: $id) { contentType filename content } }`, 200, 'content'],
  history: [`query { executions: reportExecutions { ${EXECUTION} } }`, 200, ''],
  schedule: [`mutation($id: ID!, $cronExpression: String!, $format: String, $deliveryMethod: String) { schedule: scheduleReport(id: $id, cronExpression: $cronExpression, format: $format, deliveryMethod: $deliveryMethod) { ${SCHEDULE} } }`, 201, ''],
  schedules: [`query { schedules: reportSchedules { ${SCHEDULE} } }`, 200, ''],
  setActive: [`mutation($id: ID!, $active: Boolean!) { schedule: setReportScheduleActive(id: $id, active: $active) { ${SCHEDULE} } }`, 200, ''],
  runDue: [`mutation { executions: runDueReports { ${EXECUTION} } }`, 200, ''],
};
(async () => {
  const schema = makeExecutableSchema({ typeDefs: [typeDefs, reportTypeDefs] as any, resolvers: [resolvers, reportResolvers] as any });
  try {
    console.log(JSON.stringify(await runSteps(async (step, token, args) => {
      const auth = jwt.verify(token, process.env.JWT_SECRET!, { algorithms: ['HS256'] });
      const [source, ok] = OPS[step.op];
      const variableValues = step.op === 'create' ? { ...args, filters: JSON.stringify(args.filters) } : args;
      const res: any = await graphql({ schema, source, variableValues, contextValue: { auth, canonicalStorage: getCanonicalRuntime() } });
      if (res.errors?.length) {
        const ext: any = res.errors[0].extensions || {};
        return { status: ext.http?.status ?? 500, body: { error: res.errors[0].message, code: ext.code } };
      }
      if (step.op === 'content') return { status: ok, body: { ...res.data.content, disposition: `attachment; filename="${res.data.content.filename}"` } };
      return { status: ok, body: res.data };
    })));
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
from src.infrastructure.canonical.runtime import dispose_canonical_runtime
from src.presentation.canonical_router import router

app = FastAPI()

@app.middleware('http')
async def auth(request: Request, call_next):
    request.state.claims = jwt.decode(request.headers['Authorization'][7:], os.environ['JWT_SECRET'], algorithms=['HS256'])
    return await call_next(request)

app.include_router(router)
OPS = {
    'create': ('POST', ''), 'list': ('GET', ''), 'run': ('POST', '/{id}/execute'), 'get': ('GET', '/executions/{id}'),
    'content': ('GET', '/executions/{id}/content'), 'history': ('GET', '/executions'), 'schedule': ('POST', '/{id}/schedule'),
    'schedules': ('GET', '/schedules'), 'setActive': ('POST', '/schedules/{id}/active'), 'runDue': ('POST', '/scheduler/tick'),
}

async def main():
    tokens, ids, out = json.loads(os.environ['TOKENS']), json.loads(os.environ['PRIOR_IDS']), {}
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://py.test') as c:
            for step in json.loads(os.environ['STEPS']):
                args = dict(step['args'])
                target = args.pop('id', None)
                method, path = OPS[step['op']]
                r = await c.request(method, '/api/v1/canonical/reports' + path.format(id=ids.get(target['ref'], '-') if target else ''),
                                    headers={'Authorization': 'Bearer ' + tokens[step['actor']]}, json=args if method == 'POST' else None)
                if step['op'] == 'content' and r.status_code == 200:
                    body = {'contentType': r.headers['content-type'], 'disposition': r.headers['content-disposition'], 'content': r.content.decode()}
                else:
                    body = r.json()
                out[step['key']] = {'status': r.status_code, 'body': body}
                made = body.get('report') or body.get('execution') or body.get('schedule')
                if made:
                    ids[step['key']] = made['id']
        print(json.dumps(out))
    finally:
        await dispose_canonical_runtime()

asyncio.run(main())
"""

# The router checks reports:view before it calls the controller, so the clerk's steps are not driven here.
PHP_DRIVER = r"""
require 'vendor/autoload.php';
use InventoryApp\Infrastructure\Canonical\CanonicalReportRepository;
use InventoryApp\Infrastructure\Http\Controllers\CanonicalReportController;
$pdo = new PDO(getenv('PDO_DSN'), getenv('PDO_USER'), getenv('PDO_PASS'), [PDO::ATTR_ERRMODE => PDO::ERRMODE_EXCEPTION]);
$ctl = new CanonicalReportController(new CanonicalReportRepository($pdo, getenv('CANONICAL_SCHEMA')));
$actors = json_decode(getenv('ACTORS'), true);
$ids = json_decode(getenv('PRIOR_IDS'), true) ?: [];
$out = [];
foreach (json_decode(getenv('STEPS'), true) as $step) {
    [$tenant, $user] = $actors[$step['actor']];
    $args = $step['args'];
    $id = isset($args['id']) ? ($ids[$args['id']['ref']] ?? '') : '';
    unset($args['id']);
    $r = match ($step['op']) {
        'create' => $ctl->create($tenant, $user, $args),
        'list' => $ctl->list($tenant),
        'run' => $ctl->execute($tenant, $user, $id, $args),
        'get' => $ctl->execution($tenant, $id),
        'content' => $ctl->content($tenant, $id),
        'history' => $ctl->executions($tenant),
        'schedule' => $ctl->schedule($tenant, $user, $id, $args),
        'schedules' => $ctl->schedules($tenant),
        'setActive' => $ctl->setScheduleActive($tenant, $id, $args),
        'runDue' => $ctl->runDue($tenant),
    };
    $body = $step['op'] === 'content' && $r->getStatusCode() === 200
        ? ['contentType' => $r->getHeaders()['Content-Type'], 'disposition' => $r->getHeaders()['Content-Disposition'], 'content' => $r->getContent()]
        : json_decode($r->getContent(), true);
    $out[$step['key']] = ['status' => $r->getStatusCode(), 'body' => $body];
    $made = $body['report'] ?? $body['execution'] ?? $body['schedule'] ?? null;
    if ($made) { $ids[$step['key']] = $made['id']; }
}
echo json_encode($out) . "\n";
"""


def _drive_php(store: dict, steps: list[dict], prior: dict) -> dict:
    _require(PHP_REPO / 'src/Infrastructure/Canonical/CanonicalReportRepository.php', 'php-ddd-inventory')
    if not (PHP_REPO / 'vendor/autoload.php').exists():
        pytest.skip('php-ddd-inventory composer dependencies not installed')
    dsn, user, password = _to_pdo_dsn(store['app_dsn'])
    return _run_php(PHP_REPO, PHP_DRIVER, {
        'PDO_DSN': dsn, 'PDO_USER': user, 'PDO_PASS': password, 'CANONICAL_SCHEMA': store['schema'], 'ACTORS': json.dumps(ACTORS),
        'STEPS': json.dumps([s for s in steps if s['actor'] != 'clerk']), 'PRIOR_IDS': json.dumps(prior)})


def _drive_node(repo, driver: str):
    def drive(store: dict, steps: list[dict], prior: dict) -> dict:
        _require(repo / 'src/infrastructure/canonical/CanonicalReportRepository.ts', repo.name)
        if not (repo / 'node_modules').exists():
            pytest.skip(f'{repo.name} node_modules not installed')
        return _run_node_ts(repo, driver, _env(store, steps, prior))
    return drive


def _drive_python(store: dict, steps: list[dict], prior: dict) -> dict:
    _require(PYTHON_REPO / 'src/infrastructure/canonical/report_repository.py', 'python-ddd-inventory')
    proc = subprocess.run([sys.executable, '-c', PYTHON_DRIVER], cwd=str(PYTHON_REPO), env={**os.environ, **_env(store, steps, prior)},
                          capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, f'Python runner failed:\n{proc.stdout}\n{proc.stderr}'
    return json.loads(proc.stdout.strip().splitlines()[-1])


DRIVERS = {
    'php': _drive_php, 'python': _drive_python,
    'express': _drive_node(EXPRESS_REPO, EXPRESS_DRIVER), 'gql': _drive_node(GQL_REPO, GQL_DRIVER),
}


def _statuses(out: dict, expected: dict[str, int]) -> None:
    actual = {key: out[key]['status'] for key in expected if key in out}
    wanted = {key: status for key, status in expected.items() if key in out}
    assert actual == wanted, {key: out[key]['body'] for key in wanted if actual[key] != wanted[key]}


@pytest.mark.parametrize('backend', sorted(DRIVERS))
def test_backend_reports_two_tenants(store, backend):
    first = DRIVERS[backend](store, PHASE_ONE, {})
    _statuses(first, {
        'spoofCreate': 403, 'clerkCreate': 403, 'clerkList': 403, 'report': 201, 'badType': 400, 'badFilter': 400, 'list': 200, 'betaList': 200,
        'run': 202, 'badFormat': 400, 'betaRun': 404, 'get': 200, 'betaGet': 404, 'content': 200, 'betaContent': 404,
        'long': 201, 'longRun': 202, 'longContent': 409, 'schedule': 201, 'badCron': 400, 'betaSchedule': 404,
        'paused': 200, 'resumed': 200, 'betaPause': 404, 'nothingDue': 200,
    })
    body = {key: out['body'] for key, out in first.items()}
    report = body['report']['report']
    assert (report['tenantId'], report['createdBy'], report['type']) == (ALPHA, 'u-alpha', 'STOCK'), 'tenant and actor come from the token'
    filters = report['filters']
    assert (json.loads(filters) if isinstance(filters, str) else filters) == {'locationId': 'shop'}
    assert 'Filter asOf' in (body['badFilter'].get('error') or body['badFilter'].get('detail')), 'the caller is told what is wrong'
    assert [r['id'] for r in body['list']['reports']] == [report['id']] and body['betaList']['reports'] == []

    run = body['run']['execution']
    assert (run['status'], run['format'], run['rowCount'], run['complete'], run['requestedBy']) == ('COMPLETED', 'csv', 2, True, 'u-alpha')
    assert run['reportDefinitionId'] == report['id'] and body['get']['execution'] == run
    download = body['content']
    assert download['content'] == CSV
    assert download['contentType'].startswith('text/csv') and download['disposition'] == f'attachment; filename="report-{run["id"]}.csv"'
    assert body['longRun']['execution']['status'] == 'FAILED' and '10,000' in body['longRun']['execution']['error']

    schedule = body['schedule']['schedule']
    assert (schedule['cronExpression'], schedule['format'], schedule['active']) == ('0 9 * * *', 'json', True)
    assert 'T09:00:00' in schedule['nextRunAt']
    assert [body[k]['schedule']['active'] for k in ('paused', 'resumed')] == [False, True]
    assert body['nothingDue']['executions'] == []

    with psycopg.connect(store['admin_dsn'], autocommit=True, connect_timeout=5) as admin:
        admin.execute(sql.SQL("UPDATE {}.report_schedules SET next_run_at = now() - interval '2 days'").format(sql.Identifier(store['schema'])))
    ids = {'run': run['id']}
    second = DRIVERS[backend](store, PHASE_TWO, ids)
    _statuses(second, {step['key']: 200 for step in PHASE_TWO})
    body = {key: out['body'] for key, out in second.items()}
    assert body['betaDue']['executions'] == [] and body['dueAgain']['executions'] == []
    [due] = body['due']['executions']
    assert (due['scheduleId'], due['status'], due['format'], due['requestedBy']) == (schedule['id'], 'COMPLETED', 'json', 'u-alpha')
    [after] = body['schedules']['schedules']
    assert after['lastRunAt'] and after['nextRunAt'] == schedule['nextRunAt']
    assert body['betaSchedules']['schedules'] == [] and body['betaHistory']['executions'] == []
    assert body['history']['executions'][0]['id'] == due['id'] and len(body['history']['executions']) == 3
    assert body['contentAfterRestart']['content'] == CSV, 'the export outlives the process that made it'
