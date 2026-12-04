"""Real PostgreSQL 16 cross-backend shared-storage integration test (Slice 1).

Initializes a fresh canonical schema via ``scripts.canonical_schema``, creates a
non-superuser ``NOBYPASSRLS`` runtime role, and proves that all four backends
(Python, Express, GraphQL, PHP) interoperate on the exact same ``inventory``
tables under forced PostgreSQL Row-Level Security:

1. Python creates tenants/location/product/variant/barcode and receives +50 (v1).
2. Express reads v1, dispatches -12.5 -> 37.5 (v2), replays idempotently, and
   verifies cross-tenant isolation.
3. GraphQL reads v2, rejects stale expectedVersion=1, receives +7.5 -> 45.0 (v3),
   and verifies cross-tenant isolation.
4. PHP reads v3, rejects insufficient stock (999), dispatches -5 -> 40.0 (v4),
   lists all 4 movements summing to 40.0, and verifies cross-tenant isolation.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import uuid
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlparse, urlunparse

import psycopg
from psycopg import sql
import pytest

from scripts.canonical_schema import run

ROOT = Path(__file__).resolve().parents[2]
PYTHON_REPO = ROOT / 'python-ddd-inventory'
EXPRESS_REPO = ROOT / 'js-ddd-inventory'
GQL_REPO = ROOT / 'gql-ddd-inventory'
PHP_REPO = ROOT / 'php-ddd-inventory'


def _replace_dsn_credentials(dsn: str, user: str, password: str) -> str:
    parsed = urlparse(dsn)
    host = parsed.hostname or '127.0.0.1'
    port = f':{parsed.port}' if parsed.port else ''
    netloc = f'{user}:{password}@{host}{port}'
    return urlunparse(parsed._replace(netloc=netloc))


def _to_asyncpg_dsn(dsn: str) -> str:
    if dsn.startswith('postgresql://'):
        return 'postgresql+asyncpg://' + dsn[len('postgresql://'):]
    if dsn.startswith('postgres://'):
        return 'postgresql+asyncpg://' + dsn[len('postgres://'):]
    return dsn


def _to_pdo_dsn(dsn: str) -> tuple[str, str, str]:
    parsed = urlparse(dsn)
    host = parsed.hostname or '127.0.0.1'
    port = parsed.port or 5432
    dbname = parsed.path.lstrip('/')
    return f'pgsql:host={host};port={port};dbname={dbname}', parsed.username or '', parsed.password or ''


def _run_node_ts(repo_dir: Path, script_ts: str, env: dict[str, str]) -> dict:
    ts_node_js = repo_dir / 'node_modules' / 'ts-node' / 'dist' / 'bin.js'
    node_bin = shutil.which('node')
    if node_bin and ts_node_js.exists():
        cmd = [node_bin, str(ts_node_js), '--transpile-only', '-e', script_ts]
    else:
        npx_bin = shutil.which('npx.cmd') or shutil.which('npx') or 'npx'
        cmd = [npx_bin, 'ts-node', '--transpile-only', '-e', script_ts]
    proc = subprocess.run(
        cmd,
        cwd=str(repo_dir),
        env={**os.environ, **env},
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode == 0, (
        f'Node runner failed in {repo_dir.name} (rc={proc.returncode}):\n'
        f'STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}'
    )
    lines = [ln for ln in proc.stdout.strip().splitlines() if ln.strip()]
    return json.loads(lines[-1])


def _run_php(repo_dir: Path, php_code: str, env: dict[str, str]) -> dict:
    php_bin = shutil.which('php') or 'php'
    cmd = [php_bin]
    if os.name == 'nt':
        ext_dir = Path(php_bin).resolve().parent / 'ext'
        if ext_dir.is_dir():
            cmd.extend(['-d', f'extension_dir={ext_dir}', '-d', 'extension=pdo_pgsql', '-d', 'extension=mbstring'])
    cmd.extend(['-r', php_code])
    proc = subprocess.run(
        cmd,
        cwd=str(repo_dir),
        env={**os.environ, **env},
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode == 0, (
        f'PHP runner failed in {repo_dir.name} (rc={proc.returncode}):\n'
        f'STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}'
    )
    lines = [ln for ln in proc.stdout.strip().splitlines() if ln.strip()]
    return json.loads(lines[-1])


@pytest.mark.asyncio
async def test_slice1_cross_backend_shared_storage_under_forced_rls():
    admin_dsn = os.getenv('CANONICAL_SCHEMA_TEST_DATABASE_URL')
    if not admin_dsn:
        pytest.skip('Set CANONICAL_SCHEMA_TEST_DATABASE_URL for PostgreSQL shared-storage tests')

    if not (PYTHON_REPO / 'src/infrastructure/canonical/catalog_stock_repository.py').exists():
        pytest.skip('python-ddd-inventory canonical repository not checked out')

    suffix = uuid.uuid4().hex[:12]
    schema = f'canonical_shared_{suffix}'
    app_role = f'canonical_app_{suffix}'
    app_pass = f'pass_{suffix}'

    # 1. Install canonical schema & create a non-superuser NOBYPASSRLS role
    with psycopg.connect(admin_dsn, autocommit=True, connect_timeout=5) as admin:
        with admin.transaction():
            run(admin, 'apply', schema)
        admin.execute(
            sql.SQL('CREATE ROLE {} LOGIN PASSWORD {} NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS').format(
                sql.Identifier(app_role),
                sql.Literal(app_pass),
            )
        )
        admin.execute(sql.SQL('GRANT USAGE ON SCHEMA {} TO {}').format(sql.Identifier(schema), sql.Identifier(app_role)))
        admin.execute(
            sql.SQL('GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA {} TO {}').format(
                sql.Identifier(schema),
                sql.Identifier(app_role),
            )
        )

    app_dsn = _replace_dsn_credentials(admin_dsn, app_role, app_pass)

    try:
        # 2. Backend 1: Python — seed tenant, location, catalog, barcode, and receive +50 (v1)
        sys.path.insert(0, str(PYTHON_REPO))
        try:
            from sqlalchemy.ext.asyncio import create_async_engine
            from src.infrastructure.canonical.catalog_stock_repository import CanonicalCatalogStockRepository
        finally:
            if sys.path and sys.path[0] == str(PYTHON_REPO):
                sys.path.pop(0)

        engine = create_async_engine(_to_asyncpg_dsn(app_dsn))
        try:
            py_repo = CanonicalCatalogStockRepository(engine, schema=schema)
            await py_repo.ensure_tenant_and_location('tenant-alpha', 'Alpha Co', 'loc-main', 'Main Warehouse')
            await py_repo.ensure_tenant_and_location('tenant-beta', 'Beta Co', 'loc-main', 'Beta Warehouse')
            await py_repo.upsert_product_and_variant(
                tenant_id='tenant-alpha',
                product_id='prod-1',
                product_name='Shared Widget',
                variant_id='var-1',
                sku='SKU-SHARED-1',
                variant_name='Standard',
                price_cents=1999,
                currency='USD',
            )
            await py_repo.assign_barcode('tenant-alpha', 'BC-SHARED-1', 'var-1', is_primary=True)

            py_rec = await py_repo.receive_stock(
                tenant_id='tenant-alpha',
                variant_id='var-1',
                location_id='loc-main',
                quantity=Decimal('50'),
                mutation_id='py-recv-1',
                reason='initial_receipt',
            )
            assert py_rec.quantity == Decimal('50.000000')
            assert py_rec.version == 1
            assert await py_repo.get_stock_by_sku('tenant-beta', 'SKU-SHARED-1', 'loc-main') is None
        finally:
            await engine.dispose()

        # 3. Backend 2: Express — read v1, dispatch -12.5 -> 37.5 (v2), replay idempotently, verify RLS
        express_script = r"""
import { Pool } from 'pg';
import { CanonicalCatalogStockRepository } from './src/infrastructure/canonical/CanonicalCatalogStockRepository';
(async () => {
  const pool = new Pool({ connectionString: process.env.APP_DSN });
  const repo = new CanonicalCatalogStockRepository(pool, process.env.CANONICAL_SCHEMA);
  try {
    const before = await repo.getStockBySku('tenant-alpha', 'SKU-SHARED-1', 'loc-main');
    const after = await repo.dispatchStock({
      tenantId: 'tenant-alpha', variantId: 'var-1', locationId: 'loc-main',
      quantity: '12.5', mutationId: 'express-disp-1', reason: 'order_fulfillment', expectedVersion: 1,
    });
    const replay = await repo.dispatchStock({
      tenantId: 'tenant-alpha', variantId: 'var-1', locationId: 'loc-main',
      quantity: '12.5', mutationId: 'express-disp-1', reason: 'order_fulfillment',
    });
    const beta = await repo.getStockBySku('tenant-beta', 'SKU-SHARED-1', 'loc-main');
    console.log(JSON.stringify({ before, after, replay, beta }));
  } finally {
    await pool.end();
  }
})();
"""
        express_out = _run_node_ts(EXPRESS_REPO, express_script, {'APP_DSN': app_dsn, 'CANONICAL_SCHEMA': schema})
        assert Decimal(express_out['before']['quantity']) == Decimal('50')
        assert express_out['before']['version'] == 1
        assert Decimal(express_out['after']['quantity']) == Decimal('37.5')
        assert express_out['after']['version'] == 2
        assert Decimal(express_out['replay']['quantity']) == Decimal('37.5')
        assert express_out['replay']['version'] == 2
        assert express_out['beta'] is None

        # 4. Backend 3: GraphQL — read v2, reject stale version=1, receive +7.5 -> 45.0 (v3), verify RLS
        gql_script = r"""
import { Pool } from 'pg';
import { CanonicalCatalogStockRepository, OptimisticConcurrencyError } from './src/infrastructure/canonical/CanonicalCatalogStockRepository';
(async () => {
  const pool = new Pool({ connectionString: process.env.APP_DSN });
  const repo = new CanonicalCatalogStockRepository(pool, process.env.CANONICAL_SCHEMA);
  try {
    const before = await repo.getStockBySku('tenant-alpha', 'SKU-SHARED-1', 'loc-main');
    let staleRejected = false;
    try {
      await repo.receiveStock({
        tenantId: 'tenant-alpha', variantId: 'var-1', locationId: 'loc-main',
        quantity: '1', mutationId: 'gql-stale-1', expectedVersion: 1,
      });
    } catch (e) {
      staleRejected = e instanceof OptimisticConcurrencyError;
    }
    const after = await repo.receiveStock({
      tenantId: 'tenant-alpha', variantId: 'var-1', locationId: 'loc-main',
      quantity: '7.5', mutationId: 'gql-recv-1', reason: 'restock', expectedVersion: 2,
    });
    const beta = await repo.getStockBySku('tenant-beta', 'SKU-SHARED-1', 'loc-main');
    console.log(JSON.stringify({ before, staleRejected, after, beta }));
  } finally {
    await pool.end();
  }
})();
"""
        gql_out = _run_node_ts(GQL_REPO, gql_script, {'APP_DSN': app_dsn, 'CANONICAL_SCHEMA': schema})
        assert Decimal(gql_out['before']['quantity']) == Decimal('37.5')
        assert gql_out['staleRejected'] is True
        assert Decimal(gql_out['after']['quantity']) == Decimal('45')
        assert gql_out['after']['version'] == 3
        assert gql_out['beta'] is None

        # 5. Backend 4: PHP — read v3, reject insufficient stock (999), dispatch -5 -> 40.0 (v4), verify movements & RLS
        pdo_dsn, pdo_user, pdo_pass = _to_pdo_dsn(app_dsn)
        php_code = r"""
require 'vendor/autoload.php';
use InventoryApp\Infrastructure\Canonical\CanonicalCatalogStockRepository;
use InventoryApp\Infrastructure\Canonical\InsufficientStockException;
$pdo = new PDO(getenv('PDO_DSN'), getenv('PDO_USER'), getenv('PDO_PASS'), [PDO::ATTR_ERRMODE => PDO::ERRMODE_EXCEPTION]);
$repo = new CanonicalCatalogStockRepository($pdo, getenv('CANONICAL_SCHEMA'));
$before = $repo->getStockBySku('tenant-alpha', 'SKU-SHARED-1', 'loc-main');
$insufficientRejected = false;
try {
    $repo->dispatchStock('tenant-alpha', 'var-1', 'loc-main', 999, 'php-insuff-1', 'dispatch', 3);
} catch (InsufficientStockException $e) {
    $insufficientRejected = true;
}
$after = $repo->dispatchStock('tenant-alpha', 'var-1', 'loc-main', 5, 'php-disp-1', 'store_sale', 3);
$movements = $repo->listMovements('tenant-alpha', 'var-1', 'loc-main');
$beta = $repo->getStockBySku('tenant-beta', 'SKU-SHARED-1', 'loc-main');
echo json_encode([
    'before' => $before,
    'insufficientRejected' => $insufficientRejected,
    'after' => $after,
    'movements' => $movements,
    'beta' => $beta,
]) . "\n";
"""
        php_out = _run_php(
            PHP_REPO,
            php_code,
            {'PDO_DSN': pdo_dsn, 'PDO_USER': pdo_user, 'PDO_PASS': pdo_pass, 'CANONICAL_SCHEMA': schema},
        )
        assert Decimal(php_out['before']['quantity']) == Decimal('45')
        assert php_out['insufficientRejected'] is True
        assert Decimal(php_out['after']['quantity']) == Decimal('40')
        assert php_out['after']['version'] == 4
        assert php_out['beta'] is None
        assert len(php_out['movements']) == 4
        total_delta = sum(Decimal(str(m['quantity_delta'])) for m in php_out['movements'])
        assert total_delta == Decimal('40')

    finally:
        with psycopg.connect(admin_dsn, autocommit=True, connect_timeout=5) as admin:
            admin.execute(sql.SQL('DROP SCHEMA IF EXISTS {} CASCADE').format(sql.Identifier(schema)))
            admin.execute(sql.SQL('DROP ROLE IF EXISTS {}').format(sql.Identifier(app_role)))


@pytest.mark.asyncio
async def test_slices2_and_3_journals_and_outbox_cross_backend_under_forced_rls():
    admin_dsn = os.getenv('CANONICAL_SCHEMA_TEST_DATABASE_URL')
    if not admin_dsn:
        pytest.skip('Set CANONICAL_SCHEMA_TEST_DATABASE_URL for PostgreSQL shared-storage tests')

    if not (PYTHON_REPO / 'src/infrastructure/canonical/journals_outbox_repository.py').exists():
        pytest.skip('python-ddd-inventory canonical journals/outbox repository not checked out')

    suffix = uuid.uuid4().hex[:12]
    schema = f'canonical_jo_{suffix}'
    app_role = f'canonical_jo_app_{suffix}'
    app_pass = f'pass_{suffix}'

    with psycopg.connect(admin_dsn, autocommit=True, connect_timeout=5) as admin:
        with admin.transaction():
            run(admin, 'apply', schema)
        admin.execute(
            sql.SQL('CREATE ROLE {} LOGIN PASSWORD {} NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS').format(
                sql.Identifier(app_role),
                sql.Literal(app_pass),
            )
        )
        admin.execute(sql.SQL('GRANT USAGE ON SCHEMA {} TO {}').format(sql.Identifier(schema), sql.Identifier(app_role)))
        admin.execute(
            sql.SQL('GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA {} TO {}').format(
                sql.Identifier(schema),
                sql.Identifier(app_role),
            )
        )

    app_dsn = _replace_dsn_credentials(admin_dsn, app_role, app_pass)

    try:
        # 1. Python: seed tenants, post balanced journal #1, append outbox event seq=1
        sys.path.insert(0, str(PYTHON_REPO))
        try:
            from sqlalchemy.ext.asyncio import create_async_engine
            from src.infrastructure.canonical.catalog_stock_repository import CanonicalCatalogStockRepository
            from src.infrastructure.canonical.journals_outbox_repository import CanonicalJournalsOutboxRepository
        finally:
            if sys.path and sys.path[0] == str(PYTHON_REPO):
                sys.path.pop(0)

        engine = create_async_engine(_to_asyncpg_dsn(app_dsn))
        try:
            stock_repo = CanonicalCatalogStockRepository(engine, schema=schema)
            await stock_repo.ensure_tenant_and_location('tenant-alpha', 'Alpha Co', 'loc-1', 'Main')
            await stock_repo.ensure_tenant_and_location('tenant-beta', 'Beta Co', 'loc-1', 'Beta')

            py_jo = CanonicalJournalsOutboxRepository(engine, schema=schema)
            j1 = await py_jo.post_journal(
                tenant_id='tenant-alpha',
                journal_id='j-py-1',
                entry_date='2026-12-03',
                description='Initial sale',
                accounting_method='ACCRUAL',
                currency='USD',
                actor_id='actor-py',
                kind='MANUAL',
                source_id='src-py-1',
                lines=[
                    {'account_code': '1000', 'account_name': 'Cash', 'account_category': 'ASSET', 'side': 'DEBIT', 'amount_cents': 2500},
                    {'account_code': '4000', 'account_name': 'Revenue', 'account_category': 'REVENUE', 'side': 'CREDIT', 'amount_cents': 2500},
                ],
            )
            assert j1.status == 'POSTED' and j1.number == 1 and len(j1.lines) == 2
            assert await py_jo.get_journal('tenant-beta', 'j-py-1') is None

            ev1 = await py_jo.append_outbox_event(
                tenant_id='tenant-alpha',
                stream_id='orders',
                aggregate_type='Journal',
                aggregate_id='j-py-1',
                event_type='JournalPosted',
                payload={'journalId': 'j-py-1', 'amountCents': 2500},
                event_id='ev-py-1',
            )
            assert ev1.sequence == 1 and ev1.status == 'PENDING'
        finally:
            await engine.dispose()

        # 2. Express: read j-py-1, replay idempotent sourceId, reverse into #2, append outbox seq=2, lease & publish ev-py-1
        express_script = r"""
import { Pool } from 'pg';
import { CanonicalJournalsOutboxRepository } from './src/infrastructure/canonical/CanonicalJournalsOutboxRepository';
(async () => {
  const pool = new Pool({ connectionString: process.env.APP_DSN });
  const repo = new CanonicalJournalsOutboxRepository(pool, process.env.CANONICAL_SCHEMA);
  try {
    const readJ1 = await repo.getJournal('tenant-alpha', 'j-py-1');
    const replay = await repo.postJournal({
      tenantId: 'tenant-alpha', journalId: 'j-py-1-dup', entryDate: '2026-12-03', description: 'Dup',
      accountingMethod: 'ACCRUAL', currency: 'USD', actorId: 'actor-exp', kind: 'MANUAL', sourceId: 'src-py-1',
      lines: [
        { accountCode: '1000', accountName: 'Cash', accountCategory: 'ASSET', side: 'DEBIT', amountCents: 2500 },
        { accountCode: '4000', accountName: 'Revenue', accountCategory: 'REVENUE', side: 'CREDIT', amountCents: 2500 },
      ],
    });
    const rev = await repo.reverseJournal({
      tenantId: 'tenant-alpha', originalJournalId: 'j-py-1', reversalId: 'j-exp-rev-1',
      entryDate: '2026-12-03', actorId: 'actor-exp',
    });
    const betaJ = await repo.getJournal('tenant-beta', 'j-py-1');

    const ev2 = await repo.appendOutboxEvent({
      tenantId: 'tenant-alpha', streamId: 'orders', aggregateType: 'Journal', aggregateId: 'j-exp-rev-1',
      eventType: 'JournalReversed', payload: { reversalOf: 'j-py-1' }, eventId: 'ev-exp-2',
    });
    const leased = await repo.leaseNextOutboxEvent('tenant-alpha', 'tok-exp');
    const badPub = await repo.markOutboxPublished('tenant-alpha', 'ev-py-1', 'wrong-tok');
    const okPub = await repo.markOutboxPublished('tenant-alpha', 'ev-py-1', 'tok-exp');
    console.log(JSON.stringify({ readJ1, replay, rev, betaJ, ev2, leased, badPub, okPub }));
  } finally {
    await pool.end();
  }
})();
"""
        exp_out = _run_node_ts(EXPRESS_REPO, express_script, {'APP_DSN': app_dsn, 'CANONICAL_SCHEMA': schema})
        assert exp_out['readJ1']['number'] == 1
        assert exp_out['replay']['id'] == 'j-py-1'
        assert exp_out['rev']['number'] == 2 and exp_out['rev']['reversalOf'] == 'j-py-1'
        assert exp_out['betaJ'] is None
        assert exp_out['ev2']['sequence'] == 2
        assert exp_out['leased']['id'] == 'ev-py-1' and exp_out['leased']['status'] == 'INFLIGHT'
        assert exp_out['badPub'] is False and exp_out['okPub'] is True

        # 3. GraphQL: read reversal #2, post journal #3, lease ev-exp-2
        gql_script = r"""
import { Pool } from 'pg';
import { CanonicalJournalsOutboxRepository } from './src/infrastructure/canonical/CanonicalJournalsOutboxRepository';
(async () => {
  const pool = new Pool({ connectionString: process.env.APP_DSN });
  const repo = new CanonicalJournalsOutboxRepository(pool, process.env.CANONICAL_SCHEMA);
  try {
    const rev = await repo.getJournal('tenant-alpha', 'j-exp-rev-1');
    const j3 = await repo.postJournal({
      tenantId: 'tenant-alpha', journalId: 'j-gql-3', entryDate: '2026-12-03', description: 'Restock entry',
      accountingMethod: 'CASH', currency: 'USD', actorId: 'actor-gql', kind: 'INVENTORY',
      lines: [
        { accountCode: '1400', accountName: 'Inventory', accountCategory: 'ASSET', side: 'DEBIT', amountCents: 1200 },
        { accountCode: '1000', accountName: 'Cash', accountCategory: 'ASSET', side: 'CREDIT', amountCents: 1200 },
      ],
    });
    const leased = await repo.leaseNextOutboxEvent('tenant-alpha', 'tok-gql');
    console.log(JSON.stringify({ rev, j3, leased }));
  } finally {
    await pool.end();
  }
})();
"""
        gql_out = _run_node_ts(GQL_REPO, gql_script, {'APP_DSN': app_dsn, 'CANONICAL_SCHEMA': schema})
        assert gql_out['rev']['reversalOf'] == 'j-py-1'
        assert gql_out['j3']['number'] == 3 and gql_out['j3']['status'] == 'POSTED'
        assert gql_out['leased']['id'] == 'ev-exp-2' and gql_out['leased']['sequence'] == 2

        # 4. PHP: read j-gql-3, prove PostgreSQL immutability trigger rejects UPDATE on posted journal,
        #         verify fenced publish of ev-exp-2, and verify tenant-beta isolation
        pdo_dsn, pdo_user, pdo_pass = _to_pdo_dsn(app_dsn)
        php_code = r"""
require 'vendor/autoload.php';
use InventoryApp\Infrastructure\Canonical\CanonicalJournalsOutboxRepository;
$pdo = new PDO(getenv('PDO_DSN'), getenv('PDO_USER'), getenv('PDO_PASS'), [PDO::ATTR_ERRMODE => PDO::ERRMODE_EXCEPTION]);
$schema = getenv('CANONICAL_SCHEMA');
$repo = new CanonicalJournalsOutboxRepository($pdo, $schema);
$j3 = $repo->getJournal('tenant-alpha', 'j-gql-3');
$betaJ = $repo->getJournal('tenant-beta', 'j-gql-3');

$immutabilityEnforced = false;
$pdo->beginTransaction();
$pdo->prepare("SELECT set_config('inventory.tenant_id', 'tenant-alpha', true)")->execute();
try {
    $pdo->exec("UPDATE \"{$schema}\".\"journals\" SET description = 'tampered' WHERE tenant_id = 'tenant-alpha' AND id = 'j-gql-3'");
    $pdo->commit();
} catch (PDOException $e) {
    $pdo->rollBack();
    $immutabilityEnforced = ($e->getCode() === '23514');
}

$wrongPub = $repo->markOutboxPublished('tenant-alpha', 'ev-exp-2', 'wrong-tok');
$okPub = $repo->markOutboxPublished('tenant-alpha', 'ev-exp-2', 'tok-gql');
$betaLease = $repo->leaseNextOutboxEvent('tenant-beta', 'tok-beta');
echo json_encode([
    'j3' => $j3,
    'betaJ' => $betaJ,
    'immutabilityEnforced' => $immutabilityEnforced,
    'wrongPub' => $wrongPub,
    'okPub' => $okPub,
    'betaLease' => $betaLease,
]) . "\n";
"""
        php_out = _run_php(
            PHP_REPO,
            php_code,
            {'PDO_DSN': pdo_dsn, 'PDO_USER': pdo_user, 'PDO_PASS': pdo_pass, 'CANONICAL_SCHEMA': schema},
        )
        assert php_out['j3']['number'] == 3 and php_out['j3']['status'] == 'POSTED'
        assert php_out['betaJ'] is None
        assert php_out['immutabilityEnforced'] is True
        assert php_out['wrongPub'] is False and php_out['okPub'] is True
        assert php_out['betaLease'] is None

    finally:
        with psycopg.connect(admin_dsn, autocommit=True, connect_timeout=5) as admin:
            admin.execute(sql.SQL('DROP SCHEMA IF EXISTS {} CASCADE').format(sql.Identifier(schema)))
            admin.execute(sql.SQL('DROP ROLE IF EXISTS {}').format(sql.Identifier(app_role)))


@pytest.mark.asyncio
async def test_identity_and_rbac_cross_backend_under_forced_rls():
    """Verify all 4 backends share canonical Identity & RBAC (migrations 0001+0003) under forced RLS."""
    admin_dsn = os.getenv('CANONICAL_SCHEMA_TEST_DATABASE_URL')
    if not admin_dsn:
        pytest.skip('Set CANONICAL_SCHEMA_TEST_DATABASE_URL for PostgreSQL shared-storage tests')

    if not (PYTHON_REPO / 'src/infrastructure/canonical/identity_repository.py').exists():
        pytest.skip('python-ddd-inventory canonical identity repository not checked out')

    suffix = uuid.uuid4().hex[:12]
    schema = f'canonical_id_{suffix}'
    app_role = f'canonical_id_app_{suffix}'
    app_pass = f'pass_{suffix}'

    with psycopg.connect(admin_dsn, autocommit=True, connect_timeout=5) as admin:
        with admin.transaction():
            run(admin, 'apply', schema)
        admin.execute(
            sql.SQL('CREATE ROLE {} LOGIN PASSWORD {} NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS').format(
                sql.Identifier(app_role),
                sql.Literal(app_pass),
            )
        )
        admin.execute(sql.SQL('GRANT USAGE ON SCHEMA {} TO {}').format(sql.Identifier(schema), sql.Identifier(app_role)))
        admin.execute(
            sql.SQL('GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA {} TO {}').format(
                sql.Identifier(schema),
                sql.Identifier(app_role),
            )
        )

    app_dsn = _replace_dsn_credentials(admin_dsn, app_role, app_pass)

    try:
        # 1. Python: seed tenant-alpha, permissions, roles, user (normalized email), assign role-editor
        sys.path.insert(0, str(PYTHON_REPO))
        try:
            from sqlalchemy.ext.asyncio import create_async_engine
            from src.infrastructure.canonical.identity_repository import CanonicalIdentityRepository
        finally:
            if sys.path and sys.path[0] == str(PYTHON_REPO):
                sys.path.pop(0)

        engine = create_async_engine(_to_asyncpg_dsn(app_dsn))
        try:
            py_id = CanonicalIdentityRepository(engine, schema=schema)
            t_alpha = await py_id.upsert_tenant('tenant-alpha', 'Alpha Co', {'region': 'us-west'})
            assert t_alpha.id == 'tenant-alpha' and t_alpha.source_metadata == {'region': 'us-west'}

            for perm in ('inventory:read', 'inventory:write', 'audit:read'):
                await py_id.upsert_permission('tenant-alpha', perm)
            await py_id.upsert_role('tenant-alpha', 'role-editor', 'Editor')
            await py_id.upsert_role('tenant-alpha', 'role-auditor', 'Auditor')
            await py_id.grant_permission_to_role('tenant-alpha', 'role-editor', 'inventory:read')
            await py_id.grant_permission_to_role('tenant-alpha', 'role-editor', 'inventory:write')
            await py_id.grant_permission_to_role('tenant-alpha', 'role-auditor', 'audit:read')

            u1 = await py_id.create_user(
                'tenant-alpha',
                'u-alice',
                '  ALICE@Example.COM ',
                '$2b$12$canonicalhash',
                display_name='Alice',
                source_metadata={'origin': 'python'},
            )
            assert u1.email == 'alice@example.com' and u1.role == 'NONE' and u1.active is True

            proj1 = await py_id.assign_role_to_user('tenant-alpha', 'u-alice', 'role-editor')
            assert proj1 == 'role-editor'
            assert await py_id.has_permission('tenant-alpha', 'u-alice', 'inventory:write') is True
            assert await py_id.has_permission('tenant-alpha', 'u-alice', 'audit:read') is False
        finally:
            await engine.dispose()

        # 2. Express: read u-alice by mixed-case email, assign second role (-> MULTIPLE), verify RLS isolation
        express_script = r"""
import { Pool } from 'pg';
import { CanonicalIdentityRepository } from './src/infrastructure/canonical/CanonicalIdentityRepository';
(async () => {
  const pool = new Pool({ connectionString: process.env.APP_DSN });
  const repo = new CanonicalIdentityRepository(pool, process.env.CANONICAL_SCHEMA);
  try {
    const byEmail = await repo.getUserByEmail('tenant-alpha', 'ALICE@example.com');
    const projected = await repo.assignRoleToUser('tenant-alpha', 'u-alice', 'role-auditor');
    const canWrite = await repo.hasPermission('tenant-alpha', 'u-alice', 'inventory:write');
    const canAudit = await repo.hasPermission('tenant-alpha', 'u-alice', 'audit:read');
    const betaUser = await repo.getUserByEmail('tenant-beta', 'alice@example.com');
    const betaPerms = await repo.listRolePermissions('tenant-beta', 'role-editor');
    console.log(JSON.stringify({ byEmail, projected, canWrite, canAudit, betaUser, betaPerms }));
  } finally {
    await pool.end();
  }
})();
"""
        exp_out = _run_node_ts(EXPRESS_REPO, express_script, {'APP_DSN': app_dsn, 'CANONICAL_SCHEMA': schema})
        assert exp_out['byEmail']['id'] == 'u-alice' and exp_out['byEmail']['role'] == 'role-editor'
        assert exp_out['projected'] == 'MULTIPLE'
        assert exp_out['canWrite'] is True and exp_out['canAudit'] is True
        assert exp_out['betaUser'] is None and exp_out['betaPerms'] == []

        # 3. GraphQL: inspect full UserAuthorization, revoke role-editor (-> role-auditor), verify write denied
        gql_script = r"""
import { Pool } from 'pg';
import { CanonicalIdentityRepository } from './src/infrastructure/canonical/CanonicalIdentityRepository';
(async () => {
  const pool = new Pool({ connectionString: process.env.APP_DSN });
  const repo = new CanonicalIdentityRepository(pool, process.env.CANONICAL_SCHEMA);
  try {
    const authBefore = await repo.getUserAuthorization('tenant-alpha', 'u-alice');
    const revoked = await repo.revokeRoleFromUser('tenant-alpha', 'u-alice', 'role-editor');
    const canWriteAfter = await repo.hasPermission('tenant-alpha', 'u-alice', 'inventory:write');
    const canAuditAfter = await repo.hasPermission('tenant-alpha', 'u-alice', 'audit:read');
    console.log(JSON.stringify({ authBefore, revoked, canWriteAfter, canAuditAfter }));
  } finally {
    await pool.end();
  }
})();
"""
        gql_out = _run_node_ts(GQL_REPO, gql_script, {'APP_DSN': app_dsn, 'CANONICAL_SCHEMA': schema})
        assert gql_out['authBefore']['user']['role'] == 'MULTIPLE'
        assert [r['id'] for r in gql_out['authBefore']['roles']] == ['role-auditor', 'role-editor']
        assert gql_out['authBefore']['permissions'] == ['audit:read', 'inventory:read', 'inventory:write']
        assert gql_out['revoked'] == {'removed': True, 'projectedRole': 'role-auditor'}
        assert gql_out['canWriteAfter'] is False and gql_out['canAuditAfter'] is True

        # 4. PHP: create tenant-beta with SAME email (per-tenant uniqueness), deactivate u-alice in tenant-alpha,
        #         and verify inactive user is denied even with active user_roles membership
        pdo_dsn, pdo_user, pdo_pass = _to_pdo_dsn(app_dsn)
        php_code = r"""
require 'vendor/autoload.php';
use InventoryApp\Infrastructure\Canonical\CanonicalIdentityRepository;
$pdo = new PDO(getenv('PDO_DSN'), getenv('PDO_USER'), getenv('PDO_PASS'), [PDO::ATTR_ERRMODE => PDO::ERRMODE_EXCEPTION]);
$schema = getenv('CANONICAL_SCHEMA');
$repo = new CanonicalIdentityRepository($pdo, $schema);

$betaTenant = $repo->upsertTenant('tenant-beta', 'Beta Co');
$betaAlice = $repo->createUser('tenant-beta', 'u-alice', 'alice@example.com', '$2b$12$betahash', 'NONE', true, 'Beta Alice');
$betaCanAudit = $repo->hasPermission('tenant-beta', 'u-alice', 'audit:read');

$deactivated = $repo->setUserActive('tenant-alpha', 'u-alice', false);
$alphaAuthAfter = $repo->getUserAuthorization('tenant-alpha', 'u-alice');
$alphaCanAuditInactive = $repo->hasPermission('tenant-alpha', 'u-alice', 'audit:read');

echo json_encode([
    'betaTenant' => $betaTenant,
    'betaAlice' => $betaAlice,
    'betaCanAudit' => $betaCanAudit,
    'deactivated' => $deactivated,
    'alphaAuthAfter' => $alphaAuthAfter,
    'alphaCanAuditInactive' => $alphaCanAuditInactive,
]) . "\n";
"""
        php_out = _run_php(
            PHP_REPO,
            php_code,
            {'PDO_DSN': pdo_dsn, 'PDO_USER': pdo_user, 'PDO_PASS': pdo_pass, 'CANONICAL_SCHEMA': schema},
        )
        assert php_out['betaTenant']['id'] == 'tenant-beta'
        assert php_out['betaAlice']['email'] == 'alice@example.com' and php_out['betaAlice']['tenantId'] == 'tenant-beta'
        assert php_out['betaCanAudit'] is False
        assert php_out['deactivated']['active'] is False
        assert [r['id'] for r in php_out['alphaAuthAfter']['roles']] == ['role-auditor']
        assert php_out['alphaCanAuditInactive'] is False

    finally:
        with psycopg.connect(admin_dsn, autocommit=True, connect_timeout=5) as admin:
            admin.execute(sql.SQL('DROP SCHEMA IF EXISTS {} CASCADE').format(sql.Identifier(schema)))
            admin.execute(sql.SQL('DROP ROLE IF EXISTS {}').format(sql.Identifier(app_role)))


@pytest.mark.asyncio
async def test_storage_mode_canonical_http_cross_backend_under_forced_rls():
    """Verify live STORAGE_MODE=canonical HTTP routers across Python, Express, GraphQL, and PHP on PostgreSQL 16."""
    admin_dsn = os.getenv('CANONICAL_SCHEMA_TEST_DATABASE_URL')
    if not admin_dsn:
        pytest.skip('Set CANONICAL_SCHEMA_TEST_DATABASE_URL for PostgreSQL shared-storage tests')

    if not (PYTHON_REPO / 'src/presentation/canonical_router.py').exists():
        pytest.skip('python-ddd-inventory canonical_router not checked out')

    suffix = uuid.uuid4().hex[:12]
    schema = f'canonical_http_{suffix}'
    app_role = f'canonical_http_app_{suffix}'
    app_pass = f'pass_{suffix}'
    jwt_secret = f'canonical_http_secret_{suffix}'

    with psycopg.connect(admin_dsn, autocommit=True, connect_timeout=5) as admin:
        with admin.transaction():
            run(admin, 'apply', schema)
        admin.execute(
            sql.SQL('CREATE ROLE {} LOGIN PASSWORD {} NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS').format(
                sql.Identifier(app_role),
                sql.Literal(app_pass),
            )
        )
        admin.execute(sql.SQL('GRANT USAGE ON SCHEMA {} TO {}').format(sql.Identifier(schema), sql.Identifier(app_role)))
        admin.execute(
            sql.SQL('GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA {} TO {}').format(
                sql.Identifier(schema),
                sql.Identifier(app_role),
            )
        )

    app_dsn = _replace_dsn_credentials(admin_dsn, app_role, app_pass)

    import jwt as pyjwt
    import httpx
    from fastapi import FastAPI, Request
    from fastapi.responses import JSONResponse

    token_alpha = pyjwt.encode(
        {'sub': 'u-admin', 'tenantId': 'tenant-alpha', 'roles': ['ADMIN'], 'jti': 's-1', 'ver': 1},
        jwt_secret,
        algorithm='HS256',
    )
    token_beta = pyjwt.encode(
        {'sub': 'u-admin', 'tenantId': 'tenant-beta', 'roles': ['ADMIN'], 'jti': 's-2', 'ver': 1},
        jwt_secret,
        algorithm='HS256',
    )

    old_env = {k: os.environ.get(k) for k in ('STORAGE_MODE', 'CANONICAL_SCHEMA', 'CANONICAL_DATABASE_URL', 'JWT_SECRET')}
    os.environ['STORAGE_MODE'] = 'canonical'
    os.environ['CANONICAL_SCHEMA'] = schema
    os.environ['CANONICAL_DATABASE_URL'] = app_dsn
    os.environ['JWT_SECRET'] = jwt_secret

    try:
        # 1. Python FastAPI canonical_router over ASGI HTTP
        sys.path.insert(0, str(PYTHON_REPO))
        try:
            from src.infrastructure.canonical.runtime import dispose_canonical_runtime
            from src.presentation.canonical_router import router as py_canonical_router
        finally:
            if sys.path and sys.path[0] == str(PYTHON_REPO):
                sys.path.pop(0)

        py_app = FastAPI()

        @py_app.middleware('http')
        async def _py_auth(request: Request, call_next):
            auth = request.headers.get('Authorization', '')
            if auth.startswith('Bearer '):
                try:
                    request.state.claims = pyjwt.decode(auth[7:], jwt_secret, algorithms=['HS256'])
                except Exception:
                    return JSONResponse({'detail': 'Invalid token'}, status_code=401)
            return await call_next(request)

        py_app.include_router(py_canonical_router)

        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=py_app), base_url='http://py.test') as client:
                h_alpha = {'Authorization': f'Bearer {token_alpha}'}
                assert (await client.get('/api/v1/canonical/status')).status_code == 401
                r_status = await client.get('/api/v1/canonical/status', headers=h_alpha)
                assert r_status.status_code == 200 and r_status.json() == {'storageMode': 'canonical', 'canonicalSchema': schema}

                r_tenant = await client.post(
                    '/api/v1/canonical/tenants',
                    headers=h_alpha,
                    json={'name': 'Alpha Co', 'locationId': 'loc-1', 'locationName': 'Main'},
                )
                assert r_tenant.status_code == 200 and r_tenant.json()['id'] == 'tenant-alpha'

                r_var = await client.post(
                    '/api/v1/canonical/catalog/variants',
                    headers=h_alpha,
                    json={
                        'productId': 'p-http-1',
                        'productName': 'HTTP Widget',
                        'variantId': 'v-http-1',
                        'sku': 'SKU-HTTP-1',
                        'priceCents': 1500,
                        'currency': 'USD',
                        'primaryBarcode': 'BC-HTTP-1',
                    },
                )
                assert r_var.status_code == 200

                r_recv = await client.post(
                    '/api/v1/canonical/stock/receive',
                    headers=h_alpha,
                    json={'variantId': 'v-http-1', 'locationId': 'loc-1', 'quantity': 25, 'mutationId': 'm-http-1'},
                )
                assert r_recv.status_code == 200 and r_recv.json()['version'] == 1

                r_role = await client.post(
                    '/api/v1/canonical/identity/roles',
                    headers=h_alpha,
                    json={'id': 'role-ops', 'name': 'Ops', 'permissions': ['inventory:write']},
                )
                assert r_role.status_code == 200

                r_user = await client.post(
                    '/api/v1/canonical/identity/users',
                    headers=h_alpha,
                    json={
                        'id': 'u-http-1',
                        'email': 'OPS@Example.COM',
                        'passwordHash': '$2b$12$httphash',
                        'roleIds': ['role-ops'],
                    },
                )
                assert r_user.status_code == 200 and r_user.json()['role'] == 'role-ops'

                r_j = await client.post(
                    '/api/v1/canonical/journals',
                    headers=h_alpha,
                    json={
                        'journalId': 'j-http-1',
                        'entryDate': '2026-12-03',
                        'description': 'HTTP sale',
                        'lines': [
                            {'accountCode': '1000', 'accountName': 'Cash', 'accountCategory': 'ASSET', 'side': 'DEBIT', 'amountCents': 1500},
                            {'accountCode': '4000', 'accountName': 'Revenue', 'accountCategory': 'REVENUE', 'side': 'CREDIT', 'amountCents': 1500},
                        ],
                    },
                )
                assert r_j.status_code == 200 and r_j.json()['number'] == 1
        finally:
            await dispose_canonical_runtime()

        # 2. Express/Fastify canonicalRoutes over live local HTTP server
        express_http_script = r"""
import fastify from 'fastify';
import jwt from 'jsonwebtoken';
import canonicalRoutes from './src/infrastructure/http/routes/canonical.routes';
import { closeCanonicalRuntime } from './src/infrastructure/canonical/CanonicalStorageRuntime';

(async () => {
  const app = fastify();
  app.addHook('preHandler', async (req: any) => {
    const auth = req.headers.authorization || '';
    if (typeof auth === 'string' && auth.startsWith('Bearer ')) {
      req.user = jwt.verify(auth.slice(7), process.env.JWT_SECRET!, { algorithms: ['HS256'] });
    }
  });
  app.register(canonicalRoutes, { prefix: '/api/v1/canonical' });
  const addr = await app.listen({ port: 0, host: '127.0.0.1' });
  try {
    const hAlpha = { Authorization: `Bearer ${process.env.TOKEN_ALPHA}`, 'Content-Type': 'application/json' };
    const hBeta = { Authorization: `Bearer ${process.env.TOKEN_BETA}` };

    const sBefore = await (await fetch(`${addr}/api/v1/canonical/stock/sku/SKU-HTTP-1/loc-1`, { headers: hAlpha })).json();
    const disp = await (await fetch(`${addr}/api/v1/canonical/stock/dispatch`, {
      method: 'POST', headers: hAlpha,
      body: JSON.stringify({ variantId: 'v-http-1', locationId: 'loc-1', quantity: 7, mutationId: 'm-http-2', expectedVersion: 1 }),
    })).json();
    const j1 = await (await fetch(`${addr}/api/v1/canonical/journals/j-http-1`, { headers: hAlpha })).json();
    const betaRes = await fetch(`${addr}/api/v1/canonical/stock/sku/SKU-HTTP-1/loc-1`, { headers: hBeta });
    console.log(JSON.stringify({ sBefore, disp, j1, betaStatus: betaRes.status }));
  } finally {
    await app.close();
    await closeCanonicalRuntime();
  }
})();
"""
        exp_out = _run_node_ts(
            EXPRESS_REPO,
            express_http_script,
            {
                'STORAGE_MODE': 'canonical',
                'CANONICAL_SCHEMA': schema,
                'CANONICAL_DATABASE_URL': app_dsn,
                'JWT_SECRET': jwt_secret,
                'TOKEN_ALPHA': token_alpha,
                'TOKEN_BETA': token_beta,
            },
        )
        assert exp_out['sBefore']['quantity'] == '25.000000'
        assert exp_out['disp']['quantity'] == '18.000000' and exp_out['disp']['version'] == 2
        assert exp_out['j1']['number'] == 1 and exp_out['j1']['status'] == 'POSTED'
        assert exp_out['betaStatus'] == 404

        # 3. GraphQL Express createCanonicalRouter over live local HTTP server
        gql_http_script = r"""
import express from 'express';
import http from 'http';
import { createCanonicalRouter } from './src/infrastructure/http/canonicalRouter';
import { closeCanonicalRuntime } from './src/infrastructure/canonical/CanonicalStorageRuntime';

(async () => {
  const app = express();
  app.use('/api/v1/canonical', createCanonicalRouter());
  const server = await new Promise<http.Server>((resolve) => {
    const s = app.listen(0, '127.0.0.1', () => resolve(s));
  });
  const port = (server.address() as any).port;
  const base = `http://127.0.0.1:${port}`;
  try {
    const hAlpha = { Authorization: `Bearer ${process.env.TOKEN_ALPHA}`, 'Content-Type': 'application/json' };
    const status = await (await fetch(`${base}/api/v1/canonical/status`, { headers: hAlpha })).json();
    const stock = await (await fetch(`${base}/api/v1/canonical/stock/sku/SKU-HTTP-1/loc-1`, { headers: hAlpha })).json();
    const ev = await (await fetch(`${base}/api/v1/canonical/outbox`, {
      method: 'POST', headers: hAlpha,
      body: JSON.stringify({
        streamId: 'http-orders', aggregateType: 'Stock', aggregateId: 'v-http-1',
        eventType: 'StockDispatched', payload: { qty: 7 }, eventId: 'ev-http-1',
      }),
    })).json();
    const perm = await (await fetch(`${base}/api/v1/canonical/identity/users/u-http-1/permissions/inventory:write`, { headers: hAlpha })).json();
    console.log(JSON.stringify({ status, stock, ev, perm }));
  } finally {
    await new Promise<void>((resolve) => server.close(() => resolve()));
    await closeCanonicalRuntime();
  }
})();
"""
        gql_out = _run_node_ts(
            GQL_REPO,
            gql_http_script,
            {
                'STORAGE_MODE': 'canonical',
                'CANONICAL_SCHEMA': schema,
                'CANONICAL_DATABASE_URL': app_dsn,
                'JWT_SECRET': jwt_secret,
                'TOKEN_ALPHA': token_alpha,
            },
        )
        assert gql_out['status'] == {'storageMode': 'canonical', 'canonicalSchema': schema}
        assert gql_out['stock']['quantity'] == '18.000000' and gql_out['stock']['version'] == 2
        assert gql_out['ev']['id'] == 'ev-http-1' and gql_out['ev']['sequence'] == 1
        assert gql_out['perm']['allowed'] is True

        # 4. PHP CanonicalHttpHandler live against the same PostgreSQL 16 canonical schema
        php_http_code = r"""
require 'vendor/autoload.php';
use InventoryApp\Infrastructure\Canonical\CanonicalHttpHandler;

$hAlpha = ['Authorization' => 'Bearer ' . getenv('TOKEN_ALPHA')];
$hBeta  = ['Authorization' => 'Bearer ' . getenv('TOKEN_BETA')];

$unauth = CanonicalHttpHandler::handle('GET', '/api/v1/canonical/status', [], []);
$mismatch = CanonicalHttpHandler::handle('GET', '/api/v1/canonical/status', array_merge($hAlpha, ['X-Tenant-Id' => 'tenant-beta']), []);
$status = CanonicalHttpHandler::handle('GET', '/api/v1/canonical/status', $hAlpha, []);
$stock = CanonicalHttpHandler::handle('GET', '/api/v1/canonical/stock/sku/SKU-HTTP-1/loc-1', $hAlpha, []);
$journal = CanonicalHttpHandler::handle('GET', '/api/v1/canonical/journals/j-http-1', $hAlpha, []);
$permAlpha = CanonicalHttpHandler::handle('GET', '/api/v1/canonical/identity/users/u-http-1/permissions/inventory:write', $hAlpha, []);
$permBeta = CanonicalHttpHandler::handle('GET', '/api/v1/canonical/identity/users/u-http-1/permissions/inventory:write', $hBeta, []);

echo json_encode([
    'unauth' => $unauth['status'],
    'mismatch' => $mismatch['status'],
    'status' => $status,
    'stock' => $stock,
    'journal' => $journal,
    'permAlpha' => $permAlpha,
    'permBeta' => $permBeta,
]) . "\n";
"""
        php_out = _run_php(
            PHP_REPO,
            php_http_code,
            {
                'STORAGE_MODE': 'canonical',
                'CANONICAL_SCHEMA': schema,
                'CANONICAL_DATABASE_URL': app_dsn,
                'JWT_SECRET': jwt_secret,
                'TOKEN_ALPHA': token_alpha,
                'TOKEN_BETA': token_beta,
            },
        )
        assert php_out['unauth'] == 401
        assert php_out['mismatch'] == 403
        assert php_out['status'] == {'status': 200, 'body': {'storageMode': 'canonical', 'canonicalSchema': schema}}
        assert php_out['stock']['status'] == 200 and php_out['stock']['body']['quantity'] == '18.000000' and php_out['stock']['body']['version'] == 2
        assert php_out['journal']['status'] == 200 and php_out['journal']['body']['number'] == 1
        assert php_out['permAlpha']['body']['allowed'] is True
        assert php_out['permBeta']['body']['allowed'] is False

    finally:
        for k, v in old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        with psycopg.connect(admin_dsn, autocommit=True, connect_timeout=5) as admin:
            admin.execute(sql.SQL('DROP SCHEMA IF EXISTS {} CASCADE').format(sql.Identifier(schema)))
            admin.execute(sql.SQL('DROP ROLE IF EXISTS {}').format(sql.Identifier(app_role)))


@pytest.mark.asyncio
async def test_extended_feature_stores_0004_cross_backend_under_forced_rls():
    """Verify all 4 backends share migration 0004 extended feature stores under forced RLS."""
    admin_dsn = os.getenv('CANONICAL_SCHEMA_TEST_DATABASE_URL')
    if not admin_dsn:
        pytest.skip('Set CANONICAL_SCHEMA_TEST_DATABASE_URL for PostgreSQL shared-storage tests')

    if not (PYTHON_REPO / 'src/infrastructure/canonical/extended_features_repository.py').exists():
        pytest.skip('python-ddd-inventory canonical extended_features_repository not checked out')

    suffix = uuid.uuid4().hex[:12]
    schema = f'canonical_ext_{suffix}'
    app_role = f'canonical_ext_app_{suffix}'
    app_pass = f'pass_{suffix}'

    with psycopg.connect(admin_dsn, autocommit=True, connect_timeout=5) as admin:
        with admin.transaction():
            run(admin, 'apply', schema)
        admin.execute(
            sql.SQL('CREATE ROLE {} LOGIN PASSWORD {} NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS').format(
                sql.Identifier(app_role),
                sql.Literal(app_pass),
            )
        )
        admin.execute(sql.SQL('GRANT USAGE ON SCHEMA {} TO {}').format(sql.Identifier(schema), sql.Identifier(app_role)))
        admin.execute(
            sql.SQL('GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA {} TO {}').format(
                sql.Identifier(schema),
                sql.Identifier(app_role),
            )
        )

    app_dsn = _replace_dsn_credentials(admin_dsn, app_role, app_pass)

    try:
        # 1. Python: seed tenants/locations/variants + accounting period, 2 FIFO cost layers, lot, serial, kit, supplier/PO, transfer
        sys.path.insert(0, str(PYTHON_REPO))
        try:
            from sqlalchemy.ext.asyncio import create_async_engine
            from src.infrastructure.canonical.catalog_stock_repository import CanonicalCatalogStockRepository
            from src.infrastructure.canonical.extended_features_repository import CanonicalExtendedFeaturesRepository
        finally:
            if sys.path and sys.path[0] == str(PYTHON_REPO):
                sys.path.pop(0)

        engine = create_async_engine(_to_asyncpg_dsn(app_dsn))
        try:
            cs = CanonicalCatalogStockRepository(engine, schema=schema)
            await cs.ensure_tenant_and_location('tenant-alpha', 'Alpha Co', 'loc-1', 'Main')
            await cs.ensure_tenant_and_location('tenant-alpha', 'Alpha Co', 'loc-2', 'Overflow')
            await cs.ensure_tenant_and_location('tenant-beta', 'Beta Co', 'loc-1', 'Beta')
            await cs.upsert_product_and_variant('tenant-alpha', 'p-1', 'Widget', 'v-comp', 'SKU-COMP', 'Widget', 500, 'USD')
            await cs.upsert_product_and_variant('tenant-alpha', 'p-2', 'Widget Kit', 'v-kit', 'SKU-KIT', 'Widget Kit', 900, 'USD')

            ext = CanonicalExtendedFeaturesRepository(engine, schema=schema)
            p_q4 = await ext.create_accounting_period('tenant-alpha', 'per-q4', '2026 Q4', '2026-10-01', '2026-12-31')
            assert p_q4.status == 'OPEN'

            await ext.add_cost_layer('tenant-alpha', 'cl-1', 'v-comp', 'loc-1', 4, 100, currency='USD', method='FIFO')
            await ext.add_cost_layer('tenant-alpha', 'cl-2', 'v-comp', 'loc-1', 5, 200, currency='USD', method='FIFO')

            lot = await ext.upsert_lot('tenant-alpha', 'lot-1', 'v-comp', 'loc-1', 'LOT-001', 9)
            assert lot.lot_number == 'LOT-001'
            sn = await ext.register_serial('tenant-alpha', 'sn-1', 'v-comp', 'SN-001', location_id='loc-1', lot_id='lot-1', unit_cost_cents=100, currency='USD')
            assert sn.serial_number == 'SN-001'

            await ext.set_kit_component('tenant-alpha', 'v-kit', 'v-comp', 2)
            sup = await ext.upsert_supplier('tenant-alpha', 'sup-1', 'SUP-1', 'Acme Supply', email='ORDERS@Acme.Test')
            assert sup.email == 'orders@acme.test'

            po = await ext.create_purchase_order(
                'tenant-alpha', 'po-1', 'sup-1', 'loc-1', 'PO-100', 'USD',
                [{'id': 'pol-1', 'variant_id': 'v-comp', 'ordered_quantity': 10, 'unit_cost_cents': 150}],
            )
            assert po.status == 'SUBMITTED' and len(po.lines) == 1

            tr = await ext.create_transfer(
                'tenant-alpha', 'tr-1', 'loc-1', 'loc-2',
                [{'id': 'tl-1', 'variant_id': 'v-comp', 'quantity': 5}],
            )
            assert tr.status == 'IN_TRANSIT'
        finally:
            await engine.dispose()

        # 2. Express: consume 6 units FIFO (4*100 + 2*200 = 800c), partial-receive PO (4/10), read SN-001, verify tenant-beta isolation
        express_script = r"""
import { Pool } from 'pg';
import { CanonicalExtendedFeaturesRepository } from './src/infrastructure/canonical/CanonicalExtendedFeaturesRepository';
(async () => {
  const pool = new Pool({ connectionString: process.env.APP_DSN });
  const repo = new CanonicalExtendedFeaturesRepository(pool, process.env.CANONICAL_SCHEMA);
  try {
    const consumed = await repo.consumeCostLayers({
      tenantId: 'tenant-alpha', variantId: 'v-comp', locationId: 'loc-1', quantity: 6, method: 'FIFO',
    });
    const poPartial = await repo.receivePurchaseOrderLine('tenant-alpha', 'po-1', 'v-comp', 4);
    const sn = await repo.getSerialByNumber('tenant-alpha', 'SN-001');
    const betaSn = await repo.getSerialByNumber('tenant-beta', 'SN-001');
    const betaPo = await repo.getPurchaseOrder('tenant-beta', 'po-1');
    console.log(JSON.stringify({ consumed, poPartial, sn, betaSn, betaPo }));
  } finally {
    await pool.end();
  }
})();
"""
        exp_out = _run_node_ts(EXPRESS_REPO, express_script, {'APP_DSN': app_dsn, 'CANONICAL_SCHEMA': schema})
        assert exp_out['consumed']['totalCostCents'] == 800
        assert len(exp_out['consumed']['allocations']) == 2
        assert exp_out['poPartial']['status'] == 'PARTIALLY_RECEIVED'
        assert exp_out['sn']['id'] == 'sn-1'
        assert exp_out['betaSn'] is None and exp_out['betaPo'] is None

        # 3. GraphQL: receive remaining PO (6/10 -> RECEIVED), receive transfer (5/5 -> RECEIVED), list kit, close period
        gql_script = r"""
import { Pool } from 'pg';
import { CanonicalExtendedFeaturesRepository } from './src/infrastructure/canonical/CanonicalExtendedFeaturesRepository';
(async () => {
  const pool = new Pool({ connectionString: process.env.APP_DSN });
  const repo = new CanonicalExtendedFeaturesRepository(pool, process.env.CANONICAL_SCHEMA);
  try {
    const poDone = await repo.receivePurchaseOrderLine('tenant-alpha', 'po-1', 'v-comp', 6);
    const trDone = await repo.receiveTransferLine('tenant-alpha', 'tr-1', 'v-comp', 5);
    const kit = await repo.listKitComponents('tenant-alpha', 'v-kit');
    const closed = await repo.closeAccountingPeriod('tenant-alpha', 'per-q4', 'u-cfo');
    console.log(JSON.stringify({ poDone, trDone, kit, closed }));
  } finally {
    await pool.end();
  }
})();
"""
        gql_out = _run_node_ts(GQL_REPO, gql_script, {'APP_DSN': app_dsn, 'CANONICAL_SCHEMA': schema})
        assert gql_out['poDone']['status'] == 'RECEIVED'
        assert gql_out['trDone']['status'] == 'RECEIVED'
        assert len(gql_out['kit']) == 1 and gql_out['kit'][0]['quantity'] == '2.000000'
        assert gql_out['closed']['status'] == 'CLOSED' and gql_out['closed']['closedBy'] == 'u-cfo'

        # 4. PHP: verify closed period, RECEIVED PO & transfer, consume remaining 3 units (3*200=600c), and verify insufficient error
        pdo_dsn, pdo_user, pdo_pass = _to_pdo_dsn(app_dsn)
        php_code = r"""
require 'vendor/autoload.php';
use InventoryApp\Infrastructure\Canonical\CanonicalExtendedFeaturesRepository;
use InventoryApp\Infrastructure\Canonical\InsufficientCostLayersException;

$pdo = new PDO(getenv('PDO_DSN'), getenv('PDO_USER'), getenv('PDO_PASS'), [PDO::ATTR_ERRMODE => PDO::ERRMODE_EXCEPTION]);
$repo = new CanonicalExtendedFeaturesRepository($pdo, getenv('CANONICAL_SCHEMA'));

$period = $repo->getAccountingPeriod('tenant-alpha', 'per-q4');
$po = $repo->getPurchaseOrder('tenant-alpha', 'po-1');
$tr = $repo->getTransfer('tenant-alpha', 'tr-1');
$consumed = $repo->consumeCostLayers('tenant-alpha', 'v-comp', 'loc-1', 3, 'FIFO');

$insufficientThrown = false;
try {
    $repo->consumeCostLayers('tenant-alpha', 'v-comp', 'loc-1', 1, 'FIFO');
} catch (InsufficientCostLayersException $e) {
    $insufficientThrown = true;
}

echo json_encode([
    'period' => $period,
    'po' => $po,
    'tr' => $tr,
    'consumed' => $consumed,
    'insufficientThrown' => $insufficientThrown,
]) . "\n";
"""
        php_out = _run_php(
            PHP_REPO,
            php_code,
            {'PDO_DSN': pdo_dsn, 'PDO_USER': pdo_user, 'PDO_PASS': pdo_pass, 'CANONICAL_SCHEMA': schema},
        )
        assert php_out['period']['status'] == 'CLOSED'
        assert php_out['po']['status'] == 'RECEIVED'
        assert php_out['tr']['status'] == 'RECEIVED'
        assert php_out['consumed']['totalCostCents'] == 600
        assert php_out['insufficientThrown'] is True

    finally:
        with psycopg.connect(admin_dsn, autocommit=True, connect_timeout=5) as admin:
            admin.execute(sql.SQL('DROP SCHEMA IF EXISTS {} CASCADE').format(sql.Identifier(schema)))
            admin.execute(sql.SQL('DROP ROLE IF EXISTS {}').format(sql.Identifier(app_role)))


@pytest.mark.asyncio
async def test_extended_feature_http_0004_cross_backend_under_forced_rls():
    """Verify all 17 migration 0004 HTTP routes across Python, Express, GraphQL, and PHP on PostgreSQL 16 under forced RLS."""
    admin_dsn = os.getenv('CANONICAL_SCHEMA_TEST_DATABASE_URL')
    if not admin_dsn:
        pytest.skip('Set CANONICAL_SCHEMA_TEST_DATABASE_URL for PostgreSQL shared-storage tests')

    if not (PYTHON_REPO / 'src/presentation/canonical_router.py').exists():
        pytest.skip('python-ddd-inventory canonical_router not checked out')

    suffix = uuid.uuid4().hex[:12]
    schema = f'canonical_http04_{suffix}'
    app_role = f'canonical_http04_app_{suffix}'
    app_pass = f'pass_{suffix}'
    jwt_secret = f'canonical_http04_secret_{suffix}'

    with psycopg.connect(admin_dsn, autocommit=True, connect_timeout=5) as admin:
        with admin.transaction():
            run(admin, 'apply', schema)
        admin.execute(
            sql.SQL('CREATE ROLE {} LOGIN PASSWORD {} NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS').format(
                sql.Identifier(app_role),
                sql.Literal(app_pass),
            )
        )
        admin.execute(sql.SQL('GRANT USAGE ON SCHEMA {} TO {}').format(sql.Identifier(schema), sql.Identifier(app_role)))
        admin.execute(
            sql.SQL('GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA {} TO {}').format(
                sql.Identifier(schema),
                sql.Identifier(app_role),
            )
        )

    app_dsn = _replace_dsn_credentials(admin_dsn, app_role, app_pass)

    import jwt as pyjwt
    import httpx
    from fastapi import FastAPI, Request
    from fastapi.responses import JSONResponse

    token_alpha = pyjwt.encode(
        {'sub': 'u-admin', 'tenantId': 'tenant-alpha', 'roles': ['ADMIN'], 'jti': 's-1', 'ver': 1},
        jwt_secret,
        algorithm='HS256',
    )
    token_beta = pyjwt.encode(
        {'sub': 'u-admin', 'tenantId': 'tenant-beta', 'roles': ['ADMIN'], 'jti': 's-2', 'ver': 1},
        jwt_secret,
        algorithm='HS256',
    )

    old_env = {k: os.environ.get(k) for k in ('STORAGE_MODE', 'CANONICAL_SCHEMA', 'CANONICAL_DATABASE_URL', 'JWT_SECRET')}
    os.environ['STORAGE_MODE'] = 'canonical'
    os.environ['CANONICAL_SCHEMA'] = schema
    os.environ['CANONICAL_DATABASE_URL'] = app_dsn
    os.environ['JWT_SECRET'] = jwt_secret

    try:
        # 1. Python FastAPI canonical_router: seed tenants, locations, variants + all 0004 write endpoints
        sys.path.insert(0, str(PYTHON_REPO))
        try:
            from src.infrastructure.canonical.runtime import dispose_canonical_runtime
            from src.presentation.canonical_router import router as py_canonical_router
        finally:
            if sys.path and sys.path[0] == str(PYTHON_REPO):
                sys.path.pop(0)

        py_app = FastAPI()

        @py_app.middleware('http')
        async def _py_auth(request: Request, call_next):
            auth = request.headers.get('Authorization', '')
            if auth.startswith('Bearer '):
                try:
                    request.state.claims = pyjwt.decode(auth[7:], jwt_secret, algorithms=['HS256'])
                except Exception:
                    return JSONResponse({'detail': 'Invalid token'}, status_code=401)
            return await call_next(request)

        py_app.include_router(py_canonical_router)

        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=py_app), base_url='http://py.test') as client:
                h_alpha = {'Authorization': f'Bearer {token_alpha}'}
                h_beta = {'Authorization': f'Bearer {token_beta}'}

                assert (await client.post('/api/v1/canonical/tenants', headers=h_alpha, json={'name': 'Alpha Co', 'locationId': 'loc-1', 'locationName': 'Main'})).status_code == 200
                assert (await client.post('/api/v1/canonical/tenants', headers=h_alpha, json={'name': 'Alpha Co', 'locationId': 'loc-2', 'locationName': 'Overflow'})).status_code == 200
                assert (await client.post('/api/v1/canonical/tenants', headers=h_beta, json={'name': 'Beta Co', 'locationId': 'loc-1', 'locationName': 'Beta'})).status_code == 200

                assert (await client.post('/api/v1/canonical/catalog/variants', headers=h_alpha, json={
                    'productId': 'p-1', 'productName': 'Widget', 'variantId': 'v-comp', 'sku': 'SKU-COMP', 'priceCents': 500, 'currency': 'USD',
                })).status_code == 200
                assert (await client.post('/api/v1/canonical/catalog/variants', headers=h_alpha, json={
                    'productId': 'p-2', 'productName': 'Widget Kit', 'variantId': 'v-kit', 'sku': 'SKU-KIT', 'priceCents': 900, 'currency': 'USD',
                })).status_code == 200

                r_per = await client.post('/api/v1/canonical/periods', headers=h_alpha, json={
                    'id': 'per-http-q4', 'name': '2026 Q4', 'startDate': '2026-10-01', 'endDate': '2026-12-31',
                })
                assert r_per.status_code == 200 and r_per.json()['status'] == 'OPEN'

                assert (await client.post('/api/v1/canonical/cost-layers', headers=h_alpha, json={
                    'id': 'cl-http-1', 'variantId': 'v-comp', 'locationId': 'loc-1', 'quantity': 4, 'unitCostCents': 100, 'currency': 'USD', 'method': 'FIFO',
                })).status_code == 200
                assert (await client.post('/api/v1/canonical/cost-layers', headers=h_alpha, json={
                    'id': 'cl-http-2', 'variantId': 'v-comp', 'locationId': 'loc-1', 'quantity': 5, 'unitCostCents': 200, 'currency': 'USD', 'method': 'FIFO',
                })).status_code == 200

                r_lot = await client.post('/api/v1/canonical/lots', headers=h_alpha, json={
                    'id': 'lot-http-1', 'variantId': 'v-comp', 'locationId': 'loc-1', 'lotNumber': 'LOT-HTTP-001', 'quantity': 9,
                })
                assert r_lot.status_code == 200 and r_lot.json()['lot_number'] == 'LOT-HTTP-001'

                r_sn = await client.post('/api/v1/canonical/serials', headers=h_alpha, json={
                    'id': 'sn-http-1', 'variantId': 'v-comp', 'serialNumber': 'SN-HTTP-001', 'locationId': 'loc-1', 'lotId': 'lot-http-1', 'unitCostCents': 100, 'currency': 'USD',
                })
                assert r_sn.status_code == 200 and r_sn.json()['serial_number'] == 'SN-HTTP-001'

                assert (await client.post('/api/v1/canonical/kits/components', headers=h_alpha, json={
                    'kitVariantId': 'v-kit', 'componentVariantId': 'v-comp', 'quantity': 2,
                })).status_code == 200

                r_sup = await client.post('/api/v1/canonical/suppliers', headers=h_alpha, json={
                    'id': 'sup-http-1', 'code': 'SUP-HTTP-1', 'name': 'Acme Supply', 'email': 'ORDERS@Acme.Test',
                })
                assert r_sup.status_code == 200 and r_sup.json()['email'] == 'orders@acme.test'

                r_po = await client.post('/api/v1/canonical/purchase-orders', headers=h_alpha, json={
                    'id': 'po-http-1', 'supplierId': 'sup-http-1', 'locationId': 'loc-1', 'poNumber': 'PO-HTTP-100', 'currency': 'USD',
                    'lines': [{'id': 'pol-http-1', 'variant_id': 'v-comp', 'ordered_quantity': 10, 'unit_cost_cents': 150}],
                })
                assert r_po.status_code == 200 and r_po.json()['status'] == 'SUBMITTED'

                r_tr = await client.post('/api/v1/canonical/transfers', headers=h_alpha, json={
                    'id': 'tr-http-1', 'fromLocationId': 'loc-1', 'toLocationId': 'loc-2',
                    'lines': [{'id': 'tl-http-1', 'variant_id': 'v-comp', 'quantity': 5}],
                })
                assert r_tr.status_code == 200 and r_tr.json()['status'] == 'IN_TRANSIT'
        finally:
            await dispose_canonical_runtime()

        # 2. Express/Fastify canonicalRoutes: FIFO consume 6 (800c), partial receive PO (4/10), read serial, verify tenant-beta 404
        express_http_script = r"""
import fastify from 'fastify';
import jwt from 'jsonwebtoken';
import canonicalRoutes from './src/infrastructure/http/routes/canonical.routes';
import { closeCanonicalRuntime } from './src/infrastructure/canonical/CanonicalStorageRuntime';

(async () => {
  const app = fastify();
  app.addHook('preHandler', async (req: any) => {
    const auth = req.headers.authorization || '';
    if (typeof auth === 'string' && auth.startsWith('Bearer ')) {
      req.user = jwt.verify(auth.slice(7), process.env.JWT_SECRET!, { algorithms: ['HS256'] });
    }
  });
  app.register(canonicalRoutes, { prefix: '/api/v1/canonical' });
  const addr = await app.listen({ port: 0, host: '127.0.0.1' });
  try {
    const hAlpha = { Authorization: `Bearer ${process.env.TOKEN_ALPHA}`, 'Content-Type': 'application/json' };
    const hBeta = { Authorization: `Bearer ${process.env.TOKEN_BETA}` };

    const consumed = await (await fetch(`${addr}/api/v1/canonical/cost-layers/consume`, {
      method: 'POST', headers: hAlpha,
      body: JSON.stringify({ variantId: 'v-comp', locationId: 'loc-1', quantity: 6, method: 'FIFO' }),
    })).json();
    const poPartial = await (await fetch(`${addr}/api/v1/canonical/purchase-orders/po-http-1/receive`, {
      method: 'POST', headers: hAlpha,
      body: JSON.stringify({ variantId: 'v-comp', quantity: 4 }),
    })).json();
    const sn = await (await fetch(`${addr}/api/v1/canonical/serials/SN-HTTP-001`, { headers: hAlpha })).json();
    const betaSnStatus = (await fetch(`${addr}/api/v1/canonical/serials/SN-HTTP-001`, { headers: hBeta })).status;
    const betaPoStatus = (await fetch(`${addr}/api/v1/canonical/purchase-orders/po-http-1`, { headers: hBeta })).status;
    console.log(JSON.stringify({ consumed, poPartial, sn, betaSnStatus, betaPoStatus }));
  } finally {
    await app.close();
    await closeCanonicalRuntime();
  }
})();
"""
        exp_out = _run_node_ts(
            EXPRESS_REPO,
            express_http_script,
            {
                'STORAGE_MODE': 'canonical',
                'CANONICAL_SCHEMA': schema,
                'CANONICAL_DATABASE_URL': app_dsn,
                'JWT_SECRET': jwt_secret,
                'TOKEN_ALPHA': token_alpha,
                'TOKEN_BETA': token_beta,
            },
        )
        assert exp_out['consumed']['totalCostCents'] == 800
        assert len(exp_out['consumed']['allocations']) == 2
        assert exp_out['poPartial']['status'] == 'PARTIALLY_RECEIVED'
        assert exp_out['sn']['id'] == 'sn-http-1'
        assert exp_out['betaSnStatus'] == 404 and exp_out['betaPoStatus'] == 404

        # 3. GraphQL Express createCanonicalRouter: receive remaining PO (6/10), receive transfer (5/5), list kit, close period
        gql_http_script = r"""
import express from 'express';
import http from 'http';
import { createCanonicalRouter } from './src/infrastructure/http/canonicalRouter';
import { closeCanonicalRuntime } from './src/infrastructure/canonical/CanonicalStorageRuntime';

(async () => {
  const app = express();
  app.use('/api/v1/canonical', createCanonicalRouter());
  const server = await new Promise<http.Server>((resolve) => {
    const s = app.listen(0, '127.0.0.1', () => resolve(s));
  });
  const port = (server.address() as any).port;
  const base = `http://127.0.0.1:${port}`;
  try {
    const hAlpha = { Authorization: `Bearer ${process.env.TOKEN_ALPHA}`, 'Content-Type': 'application/json' };
    const poDone = await (await fetch(`${base}/api/v1/canonical/purchase-orders/po-http-1/receive`, {
      method: 'POST', headers: hAlpha,
      body: JSON.stringify({ variantId: 'v-comp', quantity: 6 }),
    })).json();
    const trDone = await (await fetch(`${base}/api/v1/canonical/transfers/tr-http-1/receive`, {
      method: 'POST', headers: hAlpha,
      body: JSON.stringify({ variantId: 'v-comp', quantity: 5 }),
    })).json();
    const kit = await (await fetch(`${base}/api/v1/canonical/kits/v-kit/components`, { headers: hAlpha })).json();
    const closed = await (await fetch(`${base}/api/v1/canonical/periods/per-http-q4/close`, {
      method: 'POST', headers: hAlpha,
      body: JSON.stringify({ closedBy: 'u-cfo' }),
    })).json();
    console.log(JSON.stringify({ poDone, trDone, kit, closed }));
  } finally {
    await new Promise<void>((resolve) => server.close(() => resolve()));
    await closeCanonicalRuntime();
  }
})();
"""
        gql_out = _run_node_ts(
            GQL_REPO,
            gql_http_script,
            {
                'STORAGE_MODE': 'canonical',
                'CANONICAL_SCHEMA': schema,
                'CANONICAL_DATABASE_URL': app_dsn,
                'JWT_SECRET': jwt_secret,
                'TOKEN_ALPHA': token_alpha,
            },
        )
        assert gql_out['poDone']['status'] == 'RECEIVED'
        assert gql_out['trDone']['status'] == 'RECEIVED'
        assert len(gql_out['kit']) == 1 and gql_out['kit'][0]['quantity'] == '2.000000'
        assert gql_out['closed']['status'] == 'CLOSED' and gql_out['closed']['closedBy'] == 'u-cfo'

        # 4. PHP CanonicalHttpHandler: read closed period, RECEIVED PO & transfer, consume remaining 3 (600c), verify 409 & beta 404
        php_http_code = r"""
require 'vendor/autoload.php';
use InventoryApp\Infrastructure\Canonical\CanonicalHttpHandler;

$hAlpha = ['Authorization' => 'Bearer ' . getenv('TOKEN_ALPHA')];
$hBeta  = ['Authorization' => 'Bearer ' . getenv('TOKEN_BETA')];

$period = CanonicalHttpHandler::handle('GET', '/api/v1/canonical/periods/per-http-q4', $hAlpha, []);
$betaPeriod = CanonicalHttpHandler::handle('GET', '/api/v1/canonical/periods/per-http-q4', $hBeta, []);
$po = CanonicalHttpHandler::handle('GET', '/api/v1/canonical/purchase-orders/po-http-1', $hAlpha, []);
$tr = CanonicalHttpHandler::handle('GET', '/api/v1/canonical/transfers/tr-http-1', $hAlpha, []);
$consumed = CanonicalHttpHandler::handle('POST', '/api/v1/canonical/cost-layers/consume', $hAlpha, [
    'variantId' => 'v-comp', 'locationId' => 'loc-1', 'quantity' => 3, 'method' => 'FIFO',
]);
$overConsume = CanonicalHttpHandler::handle('POST', '/api/v1/canonical/cost-layers/consume', $hAlpha, [
    'variantId' => 'v-comp', 'locationId' => 'loc-1', 'quantity' => 1, 'method' => 'FIFO',
]);

echo json_encode([
    'period' => $period,
    'betaPeriod' => $betaPeriod['status'],
    'po' => $po,
    'tr' => $tr,
    'consumed' => $consumed,
    'overConsume' => $overConsume['status'],
]) . "\n";
"""
        php_out = _run_php(
            PHP_REPO,
            php_http_code,
            {
                'STORAGE_MODE': 'canonical',
                'CANONICAL_SCHEMA': schema,
                'CANONICAL_DATABASE_URL': app_dsn,
                'JWT_SECRET': jwt_secret,
                'TOKEN_ALPHA': token_alpha,
                'TOKEN_BETA': token_beta,
            },
        )
        assert php_out['period']['status'] == 200 and php_out['period']['body']['status'] == 'CLOSED'
        assert php_out['betaPeriod'] == 404
        assert php_out['po']['status'] == 200 and php_out['po']['body']['status'] == 'RECEIVED'
        assert php_out['tr']['status'] == 200 and php_out['tr']['body']['status'] == 'RECEIVED'
        assert php_out['consumed']['status'] == 200 and php_out['consumed']['body']['totalCostCents'] == 600
        assert php_out['overConsume'] == 409

    finally:
        for k, v in old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        with psycopg.connect(admin_dsn, autocommit=True, connect_timeout=5) as admin:
            admin.execute(sql.SQL('DROP SCHEMA IF EXISTS {} CASCADE').format(sql.Identifier(schema)))
            admin.execute(sql.SQL('DROP ROLE IF EXISTS {}').format(sql.Identifier(app_role)))
