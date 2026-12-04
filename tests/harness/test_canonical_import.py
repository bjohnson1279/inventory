"""Import real legacy fixtures into canonical PostgreSQL; rollback all changes."""
from decimal import Decimal
import os
import uuid

import psycopg
from psycopg import sql
import pytest

from scripts.canonical_schema import SchemaError, run, select_schema
from scripts.import_canonical_data import convert, execute, load_tables


@pytest.fixture
def legacy():
    dsn = os.getenv('CANONICAL_SCHEMA_TEST_DATABASE_URL')
    if not dsn: pytest.skip('Set CANONICAL_SCHEMA_TEST_DATABASE_URL')
    with psycopg.connect(dsn,connect_timeout=5) as conn:
        try:
            source, target = 'legacy_' + uuid.uuid4().hex, 'target_' + uuid.uuid4().hex
            conn.execute(sql.SQL('CREATE SCHEMA {}').format(sql.Identifier(source)))
            select_schema(conn,source)
            conn.execute('''
                CREATE TABLE tenants(id text PRIMARY KEY,name text,created_at timestamptz);
                CREATE TABLE roles(id text PRIMARY KEY,name text);
                CREATE TABLE role_permissions(role_id text,permission text);
                CREATE TABLE users(id text PRIMARY KEY,tenant_id text,email text,password_hash text,name text,active boolean);
                CREATE TABLE user_roles(user_id text,role_id text);
                CREATE TABLE locations(id text PRIMARY KEY,name text,type text);
                CREATE TABLE products(id text PRIMARY KEY,tenant_id text,sku text,name text,price numeric,department text);
                CREATE TABLE product_variants(id text PRIMARY KEY,product_id text,sku text,tracking_mode text);
                CREATE TABLE barcodes(id text PRIMARY KEY,value text,variant_id text,is_primary boolean,symbology text);
                CREATE TABLE inventory_items(id text PRIMARY KEY,sku text,location_id text,quantity numeric,allocated numeric,in_transit numeric,version integer);
                INSERT INTO tenants VALUES ('a','A',NULL),('b','B',NULL);
                INSERT INTO roles VALUES ('admin','Administrator'),('viewer','Viewer');
                INSERT INTO role_permissions VALUES ('admin','inventory:receive'),('viewer','inventory:read');
                INSERT INTO users VALUES ('u1','a',' SHOP@EXAMPLE.INVALID ','encoded-hash','Operator',false);
                INSERT INTO user_roles VALUES ('u1','admin'),('u1','viewer');
                INSERT INTO locations VALUES ('shop','Shop','STOREFRONT');
                INSERT INTO products VALUES ('p1','a','SKU','A Shirt',12.34,'Apparel');
                INSERT INTO product_variants VALUES ('v1','p1','SKU','serial');
                INSERT INTO barcodes VALUES ('barcode','123','v1',true,'EAN13');
                INSERT INTO inventory_items VALUES ('stock','SKU','shop',3.25,1.25,2,7);
            ''')
            run(conn,'apply',target)
            manifest = {'source_id':'fixture','source_schema':source,'target_schema':target,'currency':'USD','location_owners':{'shop':['a']}}
            yield conn,manifest
        finally:
            conn.rollback()


def apply(conn,manifest):
    plan = execute(conn,manifest)
    assert plan['issues'] == []
    return execute(conn,manifest,True,plan['plan_digest'])


def test_import_preserves_identity_catalog_stock_and_sources(legacy):
    conn, manifest = legacy
    before = load_tables(conn,manifest['source_schema'])
    plan = execute(conn,manifest)
    assert plan['issues'] == []
    select_schema(conn,manifest['target_schema'])
    assert conn.execute('SELECT count(*) FROM tenants').fetchone()[0] == 0
    report = execute(conn,manifest,True,plan['plan_digest'])
    assert report['applied'] and report['reconciled_rows'] == 22
    select_schema(conn,manifest['target_schema'])
    assert conn.execute('SELECT email,password_hash,display_name,active,role FROM users').fetchone() == ('shop@example.invalid','encoded-hash','Operator',False,'MULTIPLE')
    assert conn.execute('SELECT count(*) FROM user_roles').fetchone()[0] == 2
    assert conn.execute('SELECT count(*) FROM roles').fetchone()[0] == 4
    assert conn.execute('SELECT price_cents,currency,source_metadata->>\'tracking_mode\' FROM variants').fetchone() == (1234,'USD','serial')
    assert conn.execute('SELECT quantity,allocated,in_transit,version FROM stock').fetchone() == (Decimal('3.25'),Decimal('1.25'),Decimal('2'),7)
    assert conn.execute("SELECT source_metadata ? 'password_hash' FROM users").fetchone()[0] is False
    assert conn.execute('SELECT count(*) FROM import_rows').fetchone()[0] == report['reconciled_rows']
    assert load_tables(conn,manifest['source_schema']) == before


def test_repeat_import_is_insert_only_and_idempotent(legacy):
    conn, manifest = legacy
    first = apply(conn,manifest)
    second = apply(conn,manifest)
    assert second['insert'] == 0
    assert second['already_present'] == first['reconciled_rows']


@pytest.mark.parametrize('change', [
    "UPDATE products SET price=12.35",
    "INSERT INTO products VALUES ('p2','a','OTHER','Other',1,'Apparel')",
])
def test_source_changed_since_plan_blocks_import(legacy,change):
    conn,manifest=legacy
    plan=execute(conn,manifest)
    select_schema(conn,manifest['source_schema'])
    conn.execute(change)
    with pytest.raises(SchemaError,match='Plan digest changed'):
        execute(conn,manifest,True,plan['plan_digest'])
    select_schema(conn,manifest['target_schema'])
    assert conn.execute('SELECT count(*) FROM tenants').fetchone()[0] == 0


def test_no_overwrite_after_import_or_source_change(legacy):
    conn,manifest=legacy
    apply(conn,manifest)
    select_schema(conn,manifest['target_schema'])
    conn.execute("UPDATE variants SET price_cents=1235")
    plan=execute(conn,manifest)
    assert any('refusing overwrite' in issue for issue in plan['issues'])
    with pytest.raises(SchemaError,match='Import blocked'):
        execute(conn,manifest,True,plan['plan_digest'])


def test_deleted_source_and_modified_imported_source_are_detected(legacy):
    conn,manifest=legacy
    apply(conn,manifest)
    select_schema(conn,manifest['source_schema'])
    conn.execute('DELETE FROM barcodes')
    assert any('disappeared' in issue for issue in execute(conn,manifest)['issues'])
    select_schema(conn,manifest['source_schema'])
    conn.execute("UPDATE users SET password_hash='new-hash'")
    assert any('changed since prior import' in issue for issue in execute(conn,manifest)['issues'])


def test_tampered_crosswalk_is_detected(legacy):
    conn,manifest=legacy
    apply(conn,manifest)
    select_schema(conn,manifest['target_schema'])
    conn.execute("UPDATE import_rows SET target_key='{}' WHERE target_table='users'")
    assert any('changed since prior import' in issue for issue in execute(conn,manifest)['issues'])


@pytest.mark.parametrize('change,expected', [
    ("CREATE TABLE journals(id text); INSERT INTO journals VALUES ('journal')",'dedicated importer'),
    ("UPDATE products SET price=NULL",'missing price'),
    ("UPDATE products SET price=1.001",'exact nonnegative cents'),
    ("UPDATE products SET price=-1",'exact nonnegative cents'),
    ("UPDATE inventory_items SET allocated=100",'invalid stock'),
    ("INSERT INTO users VALUES ('u2','a','shop@example.invalid','another','Duplicate',true)",'email collision'),
    ("UPDATE product_variants SET product_id='missing'",'unknown parent'),
    ("UPDATE user_roles SET role_id='missing'",'unknown role'),
])
def test_unsafe_source_shapes_fail_closed(legacy,change,expected):
    conn,manifest=legacy
    select_schema(conn,manifest['source_schema'])
    conn.execute(change)
    plan=execute(conn,manifest)
    assert any(expected in issue for issue in plan['issues'])
    select_schema(conn,manifest['target_schema'])
    assert conn.execute('SELECT count(*) FROM tenants').fetchone()[0] == 0


def test_location_ownership_must_be_explicit_and_real(legacy):
    conn,manifest=legacy
    for owners,expected in [({},'explicit location_owners'),({'shop':['missing']},'does not exist')]:
        altered={**manifest,'location_owners':owners}
        assert any(expected in issue for issue in execute(conn,altered)['issues'])


def test_ambiguous_sku_across_tenants_does_not_merge_stock(legacy):
    conn,manifest=legacy
    select_schema(conn,manifest['source_schema'])
    conn.execute("INSERT INTO products VALUES ('p2','b','SKU','B Shirt',4,'Apparel')")
    conn.execute("INSERT INTO product_variants VALUES ('v2','p2','SKU','quantity')")
    assert any('ambiguous or unknown SKU owner' in issue for issue in execute(conn,manifest)['issues'])


def test_dry_run_validates_db_constraints_without_writes(legacy):
    conn,manifest=legacy
    select_schema(conn,manifest['source_schema'])
    conn.execute("INSERT INTO barcodes VALUES ('b2','456','v1',true,'EAN13')")
    plan=execute(conn,manifest)
    assert any('Target constraint validation failed' in issue for issue in plan['issues'])
    select_schema(conn,manifest['target_schema'])
    assert conn.execute('SELECT count(*) FROM tenants').fetchone()[0] == 0


def test_mid_import_failure_rolls_back_all_rows(legacy):
    conn,manifest=legacy
    select_schema(conn,manifest['source_schema'])
    conn.execute("INSERT INTO barcodes VALUES ('b2','456','v1',true,'EAN13')")
    plan=execute(conn,manifest)
    with pytest.raises(psycopg.errors.UniqueViolation),conn.transaction():
        execute(conn,manifest,True,plan['plan_digest'])
    select_schema(conn,manifest['target_schema'])
    assert conn.execute('SELECT count(*) FROM tenants').fetchone()[0] == 0
    assert conn.execute('SELECT count(*) FROM import_rows').fetchone()[0] == 0


def test_unprivileged_migration_does_not_report_rls_filtered_success(legacy):
    conn,manifest=legacy
    role='import_role_'+uuid.uuid4().hex
    conn.execute(sql.SQL('CREATE ROLE {} NOLOGIN').format(sql.Identifier(role)))
    conn.execute(sql.SQL('SET LOCAL ROLE {}').format(sql.Identifier(role)))
    with pytest.raises(SchemaError,match='BYPASSRLS'):
        execute(conn,manifest)
    conn.execute('RESET ROLE')


def test_single_sku_product_is_preserved_as_parent_and_variant(legacy):
    conn,manifest=legacy
    select_schema(conn,manifest['source_schema'])
    conn.execute('DELETE FROM barcodes; DELETE FROM product_variants')
    apply(conn,manifest)
    select_schema(conn,manifest['target_schema'])
    assert conn.execute('SELECT id,product_id,price_cents FROM variants').fetchone() == ('p1','p1',1234)


def test_missing_tenant_cannot_silently_drop_global_roles():
    records,issues=convert({'roles':[{'id':'admin','name':'Admin'}]}, {})
    assert records == []
    assert any('No tenant records' in issue for issue in issues)


def test_import_journals_with_reversals_and_reconciliation(legacy):
    conn, manifest = legacy
    select_schema(conn, manifest['source_schema'])
    conn.execute('''
        CREATE TABLE journals(
            tenant_id text, id text, number bigint, entry_date date, description text,
            accounting_method text, currency text, status text, source_id text,
            reversal_of text, reference_id text, actor_id text, kind text
        );
        CREATE TABLE journal_lines(
            tenant_id text, id text, journal_id text, account_code text, account_name text,
            account_category text, side text, amount_cents bigint, memo text
        );
        INSERT INTO journals VALUES
            ('a','j1',1,'2026-12-03','Initial sale','ACCRUAL','USD','POSTED','src-1',NULL,NULL,'u1','MANUAL'),
            ('a','j2',2,'2026-12-03','Reversal','ACCRUAL','USD','POSTED',NULL,'j1',NULL,'u1','REVERSAL');
        INSERT INTO journal_lines VALUES
            ('a','jl1','j1','1000','Cash','ASSET','DEBIT',2500,NULL),
            ('a','jl2','j1','4000','Sales','REVENUE','CREDIT',2500,NULL),
            ('a','jl3','j2','4000','Sales','REVENUE','DEBIT',2500,NULL),
            ('a','jl4','j2','1000','Cash','ASSET','CREDIT',2500,NULL);
    ''')
    m = {**manifest, 'include_slices': ['journals']}
    first = apply(conn, m)
    assert first['applied'] is True
    assert first['journal_reconciliation'] == {
        'journal_count': 2,
        'posted_count': 2,
        'debit_cents_total': 5000,
        'credit_cents_total': 5000,
    }
    second = apply(conn, m)
    assert second['insert'] == 0 and second['already_present'] == first['reconciled_rows']

    # Unbalanced posted journal must fail closed
    select_schema(conn, manifest['source_schema'])
    conn.execute("INSERT INTO journals VALUES ('a','j3',3,'2026-12-03','Bad','ACCRUAL','USD','POSTED',NULL,NULL,NULL,'u1','MANUAL')")
    conn.execute("INSERT INTO journal_lines VALUES ('a','jl5','j3','1000','Cash','ASSET','DEBIT',100,NULL),('a','jl6','j3','4000','Sales','REVENUE','CREDIT',99,NULL)")
    bad_plan = execute(conn, m)
    assert any('balance reconciliation' in issue for issue in bad_plan['issues'])


def test_import_outbox_preserves_published_and_rejects_string_payload(legacy):
    conn, manifest = legacy
    select_schema(conn, manifest['source_schema'])
    conn.execute('''
        CREATE TABLE outbox_events(
            tenant_id text, id text, stream_id text, sequence bigint, aggregate_type text,
            aggregate_id text, event_type text, payload jsonb, status text, attempts integer,
            cycle_attempts integer, version bigint, published_at timestamptz
        );
        INSERT INTO outbox_events VALUES
            ('a','ev1','orders',1,'Order','o1','OrderCreated','{"total":100}'::jsonb,'PUBLISHED',1,1,1,now()),
            ('a','ev2','orders',2,'Order','o2','OrderCreated','{"total":200}'::jsonb,'PENDING',0,0,0,NULL);
    ''')
    m = {**manifest, 'include_slices': ['outbox']}
    rep = apply(conn, m)
    assert rep['applied'] is True
    select_schema(conn, manifest['target_schema'])
    assert conn.execute("SELECT next_sequence FROM outbox_streams WHERE tenant_id='a' AND id='orders'").fetchone()[0] == 3
    assert conn.execute("SELECT status FROM outbox_events WHERE id='ev1'").fetchone()[0] == 'PUBLISHED'

    # Double-encoded JSON string payload must fail closed
    select_schema(conn, manifest['source_schema'])
    conn.execute("INSERT INTO outbox_events VALUES ('a','ev3','orders',3,'Order','o3','Bad','\"stringified\"'::jsonb,'PENDING',0,0,0,NULL)")
    bad_plan = execute(conn, m)
    assert any('JSON object' in issue for issue in bad_plan['issues'])


def test_import_extended_0004_feature_stores_reconciles_all_tables(legacy):
    conn, manifest = legacy
    select_schema(conn, manifest['source_schema'])
    conn.execute('''
        INSERT INTO locations VALUES ('back','Backroom','WAREHOUSE');
        INSERT INTO product_variants VALUES ('v-kit','p1','SKU-KIT','standard');
        CREATE TABLE accounting_periods(tenant_id text, id text, name text, start_date date, end_date date, status text);
        CREATE TABLE cost_layers(tenant_id text, id text, variant_id text, location_id text, method text, initial_quantity numeric, remaining_quantity numeric, unit_cost_cents bigint, currency text);
        CREATE TABLE lots(tenant_id text, id text, variant_id text, location_id text, lot_number text, quantity numeric, status text);
        CREATE TABLE serial_numbers(tenant_id text, id text, variant_id text, location_id text, lot_id text, serial_number text, status text);
        CREATE TABLE kit_components(tenant_id text, kit_variant_id text, component_variant_id text, quantity numeric);
        CREATE TABLE suppliers(tenant_id text, id text, code text, name text, email text, currency text, active boolean);
        CREATE TABLE purchase_orders(tenant_id text, id text, supplier_id text, location_id text, po_number text, status text, currency text);
        CREATE TABLE purchase_order_lines(tenant_id text, id text, purchase_order_id text, variant_id text, ordered_quantity numeric, received_quantity numeric, unit_cost_cents bigint);
        CREATE TABLE transfers(tenant_id text, id text, from_location_id text, to_location_id text, status text);
        CREATE TABLE transfer_lines(tenant_id text, id text, transfer_id text, variant_id text, quantity numeric, received_quantity numeric);
        INSERT INTO accounting_periods VALUES ('a','per1','2026-Q4','2026-10-01','2026-12-31','OPEN');
        INSERT INTO cost_layers VALUES ('a','cl1','v1','shop','FIFO',10,6,500,'USD');
        INSERT INTO lots VALUES ('a','lot1','v1','shop','LOT-1',6,'ACTIVE');
        INSERT INTO serial_numbers VALUES ('a','sn1','v1','shop','lot1','SN-001','AVAILABLE');
        INSERT INTO kit_components VALUES ('a','v-kit','v1',2);
        INSERT INTO suppliers VALUES ('a','sup1','SUP-1','Acme','ORDERS@Acme.Test','USD',true);
        INSERT INTO purchase_orders VALUES ('a','po1','sup1','shop','PO-1','PARTIALLY_RECEIVED','USD');
        INSERT INTO purchase_order_lines VALUES ('a','pol1','po1','v1',10,4,500);
        INSERT INTO transfers VALUES ('a','tr1','shop','back','IN_TRANSIT');
        INSERT INTO transfer_lines VALUES ('a','tl1','tr1','v1',3,1);
    ''')
    m = {
        **manifest,
        'location_owners': {'shop': ['a'], 'back': ['a']},
        'include_slices': ['extended'],
    }
    first = apply(conn, m)
    assert first['applied'] is True
    for tbl in (
        'accounting_periods', 'cost_layers', 'lots', 'serial_numbers', 'kit_components',
        'suppliers', 'purchase_orders', 'purchase_order_lines', 'transfers', 'transfer_lines',
    ):
        assert first['target_counts'][tbl] == 1
    second = apply(conn, m)
    assert second['insert'] == 0 and second['already_present'] == first['reconciled_rows']
