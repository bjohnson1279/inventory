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

Backends without a canonical cycle-count repository report as xfailed gaps; once
that repository file exists, the case fails until its driver is added here.
"""
from __future__ import annotations

import json
import os
import uuid
from decimal import Decimal
from pathlib import Path

import psycopg
import pytest
from psycopg import sql

from scripts.canonical_schema import run
from tests.harness.test_canonical_shared_storage import (
    PHP_REPO,
    _replace_dsn_credentials,
    _run_php,
    _to_pdo_dsn,
)

ROOT = Path(__file__).resolve().parents[2]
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


def _missing(repo: str, path: str):
    def driver(_store: dict) -> dict:
        if (ROOT / repo / path).exists():
            pytest.fail(f'{repo}/{path} exists: add its two-tenant driver to this test')
        pytest.xfail(f'{repo} has no canonical cycle-count repository ({path})')
    return driver


DRIVERS = {
    'php': _drive_php,
    'python': _missing('python-ddd-inventory', 'src/infrastructure/canonical/cycle_count_repository.py'),
    'express': _missing('js-ddd-inventory', 'src/infrastructure/canonical/CanonicalCycleCountRepository.ts'),
    'gql': _missing('gql-ddd-inventory', 'src/infrastructure/canonical/CanonicalCycleCountRepository.ts'),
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
