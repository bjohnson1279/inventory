"""Reports on PostgreSQL 16 under a NOBYPASSRLS runtime role (migrations 0008 and 0009).

The report contents live in the schema (`build_report`, `report_csv`, `report_next_run`), so they
are proven here once instead of once per backend: figures, tenant isolation, input rules, export
escaping and the immutability of finished executions.
"""
from __future__ import annotations

import csv
import io
import json
from datetime import datetime, timedelta, timezone

import psycopg
import pytest

from tests.harness.test_canonical_approvals import ALPHA, BETA, _as_tenant, restricted_store  # noqa: F401

NOW = datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc)  # a Thursday


def _seed(app: psycopg.Connection, tenant: str, cost: int) -> None:
    """Three SKUs: fully costed, partly costed (value unknown), and one with a formula-like SKU."""
    app.execute("INSERT INTO locations(tenant_id,id,name) VALUES (%s,'shop','Front')", (tenant,))
    app.execute("INSERT INTO products(tenant_id,id,name) VALUES (%s,'p','Shirt')", (tenant,))
    for variant, sku, quantity, allocated in (('v1', 'A-1', '7.5', 2), ('v2', 'B-2', 4, 0), ('v3', '=1+1,"x"', 0, 0)):
        app.execute(
            "INSERT INTO variants(tenant_id,id,product_id,sku,name,currency) VALUES (%s,%s,'p',%s,'n','USD')", (tenant, variant, sku))
        app.execute(
            "INSERT INTO stock(tenant_id,variant_id,location_id,quantity,allocated) VALUES (%s,%s,'shop',%s,%s)",
            (tenant, variant, quantity, allocated))
    for key, variant, quantity, unit, days in (('l1', 'v1', '2.5', cost, 100), ('l2', 'v1', 5, cost * 2, 10), ('l3', 'v2', 3, cost, 45)):
        app.execute(
            "INSERT INTO cost_layers(tenant_id,id,variant_id,location_id,initial_quantity,remaining_quantity,unit_cost_cents,currency,received_at)"
            " VALUES (%s,%s,%s,'shop',10,%s,%s,'USD',%s)", (tenant, key, variant, quantity, unit, NOW - timedelta(days=days)))
    for key, delta, after, at in (('m1', 10, 10, NOW - timedelta(days=2)), ('m2', '-2.5', '7.5', NOW - timedelta(days=1))):
        app.execute(
            "INSERT INTO stock_movements(tenant_id,id,mutation_id,variant_id,location_id,quantity_delta,reason,occurred_at,quantity_after,version_after)"
            " VALUES (%s,%s,%s,'v1','shop',%s,'move',%s,%s,1)", (tenant, key, key, delta, at, after))
    journals = (
        ('j1', 1, '2026-11-30', (('1000', 'Cash', 'ASSET', 'DEBIT', 900), ('3000', 'Capital', 'equity', 'CREDIT', 900))),
        ('j2', 2, '2026-12-10', (('1000', 'Cash', 'asset', 'DEBIT', 500), ('4000', 'Sales', 'REVENUE', 'CREDIT', 500))),
        ('j3', 3, '2026-12-11', (('5000', 'Rent', 'EXPENSE', 'DEBIT', 200), ('1000', 'Cash', 'ASSET', 'CREDIT', 200))),
    )
    for journal, number, date, lines in journals:
        app.execute(
            "INSERT INTO journals(tenant_id,id,number,entry_date,description,accounting_method,currency,actor_id,kind)"
            " VALUES (%s,%s,%s,%s,'x','ACCRUAL','USD','u','MANUAL')", (tenant, journal, number, date))
        for index, line in enumerate(lines):
            app.execute(
                'INSERT INTO journal_lines(tenant_id,id,journal_id,account_code,account_name,account_category,side,amount_cents)'
                ' VALUES (%s,%s,%s,%s,%s,%s,%s,%s)', (tenant, f'{journal}-{index}', journal, *line))
        app.execute("UPDATE journals SET status='POSTED' WHERE id=%s", (journal,))
    app.execute(
        "INSERT INTO report_definitions(tenant_id,id,name,report_type,created_by) VALUES (%s,'rd','Stock','STOCK','u')", (tenant,))


@pytest.fixture
def app(restricted_store):  # noqa: F811
    with psycopg.connect(restricted_store['app_dsn'], connect_timeout=5) as conn:
        for tenant, cost in ((ALPHA, 100), (BETA, 999)):
            with conn.transaction():
                _as_tenant(conn, restricted_store['schema'], tenant)
                _seed(conn, tenant, cost)
        yield conn, restricted_store['schema']


def _build(conn, kind: str, filters: dict | None = None) -> dict:
    return conn.execute('SELECT build_report(%s, %s, %s)', (kind, json.dumps(filters or {}), NOW)).fetchone()[0]


def _pick(result: dict, *columns: str) -> list[tuple]:
    assert all(set(row) == set(result['columns']) for row in result['rows']), 'every row has exactly the declared columns'
    return [tuple(row[c] for c in columns) for row in result['rows']]


def test_report_figures(app):
    conn, schema = app
    with conn.transaction():
        _as_tenant(conn, schema, ALPHA)
        stock = _build(conn, 'STOCK', {'sku': 'A-1'})
        assert _pick(stock, 'sku', 'quantity', 'allocated', 'available') == [('A-1', '7.5', '2', '5.5')]
        assert stock['complete'] is True and stock['generatedAt'] == '2026-12-24T12:00:00.000Z'

        value = _build(conn, 'INVENTORY_VALUATION')
        # 2.5 @ 100 + 5 @ 200. B-2 holds 4 but only 3 are costed: unknown, not 300.
        assert _pick(value, 'sku', 'valueCents', 'complete') == [('=1+1,"x"', 0, True), ('A-1', 1250, True), ('B-2', None, False)]
        assert value['complete'] is False

        aging = _build(conn, 'INVENTORY_AGING')
        assert _pick(aging, 'sku', 'age0To30', 'age31To60', 'age61To90', 'ageOver90', 'ageUnknown')[1:] == [
            ('A-1', '5', '0', '0', '2.5', '0'), ('B-2', '0', '3', '0', '0', '1')]

        assert _pick(_build(conn, 'MOVEMENTS'), 'movementId', 'quantityDelta', 'quantityAfter') == [('m1', '10', '10'), ('m2', '-2.5', '7.5')]
        day = {'fromDate': '2026-12-23', 'toDate': '2026-12-23'}
        assert _pick(_build(conn, 'MOVEMENTS', day), 'movementId') == [('m2',)], 'both ends of the range are inclusive UTC days'

        trial = _build(conn, 'TRIAL_BALANCE')
        assert _pick(trial, 'accountCode', 'debitCents', 'creditCents') == [
            ('1000', 1200, 0), ('3000', 0, 900), ('4000', 0, 500), ('5000', 200, 0)]
        assert _pick(_build(conn, 'TRIAL_BALANCE', {'asOf': '2026-11-30'}), 'accountCode') == [('1000',), ('3000',)]
        assert _pick(_build(conn, 'INCOME_STATEMENT', {'fromDate': '2026-12-01'}), 'accountCode', 'amountCents') == [('4000', 500), ('5000', 200)]
        sheet = _pick(_build(conn, 'BALANCE_SHEET'), 'accountName', 'accountCategory', 'amountCents')
        assert sheet == [('Cash', 'ASSET', 1200), ('Capital', 'EQUITY', 900), ('Current earnings', 'EQUITY', 300)]


def test_row_order_does_not_depend_on_the_database_locale(app):
    """Text sorts by bytes. A linguistic collation puts a-9 before B-2, and C puts it after."""
    conn, schema = app
    with conn.transaction():
        _as_tenant(conn, schema, ALPHA)
        conn.execute("INSERT INTO locations(tenant_id,id,name) VALUES (%s,'Zone','Back')", (ALPHA,))
        conn.execute("INSERT INTO variants(tenant_id,id,product_id,sku,name,currency) VALUES (%s,'v4','p','a-9','n','USD')", (ALPHA,))
        for variant, location in (('v4', 'shop'), ('v1', 'Zone')):
            conn.execute("INSERT INTO stock(tenant_id,variant_id,location_id,quantity) VALUES (%s,%s,%s,0)", (ALPHA, variant, location))
        for kind in ('STOCK', 'INVENTORY_VALUATION', 'INVENTORY_AGING'):
            assert _pick(_build(conn, kind), 'sku', 'locationId') == [
                ('=1+1,"x"', 'shop'), ('A-1', 'Zone'), ('A-1', 'shop'), ('B-2', 'shop'), ('a-9', 'shop')], kind

        for key in ('n', 'M'):
            conn.execute(
                "INSERT INTO stock_movements(tenant_id,id,mutation_id,variant_id,location_id,quantity_delta,reason,occurred_at,quantity_after,version_after)"
                " VALUES (%s,%s,%s,'v1','shop',1,'move',%s,1,1)", (ALPHA, key, key, NOW - timedelta(days=1)))
        assert _pick(_build(conn, 'MOVEMENTS'), 'movementId') == [('m1',), ('M',), ('m2',), ('n',)]

        conn.execute(
            "INSERT INTO journals(tenant_id,id,number,entry_date,description,accounting_method,currency,actor_id,kind)"
            " VALUES (%s,'j4',4,'2026-12-12','x','ACCRUAL','USD','u','MANUAL')", (ALPHA,))
        for index, (code, category, side) in enumerate((
                ('a1', 'ASSET', 'DEBIT'), ('B1', 'ASSET', 'CREDIT'), ('a2', 'EXPENSE', 'DEBIT'), ('B2', 'EXPENSE', 'CREDIT'))):
            conn.execute(
                'INSERT INTO journal_lines(tenant_id,id,journal_id,account_code,account_name,account_category,side,amount_cents)'
                " VALUES (%s,%s,'j4',%s,'n',%s,%s,5)", (ALPHA, f'j4-{index}', code, category, side))
        conn.execute("UPDATE journals SET status='POSTED' WHERE id='j4'")
        for kind, tail in (('TRIAL_BALANCE', ['5000', 'B1', 'B2', 'a1', 'a2']), ('INCOME_STATEMENT', ['4000', '5000', 'B2', 'a2']),
                           ('BALANCE_SHEET', ['1000', 'B1', 'a1', '3000', None])):
            codes = [row['accountCode'] for row in _build(conn, kind)['rows']]
            assert codes[-len(tail):] == tail, kind


def test_reports_only_contain_the_current_tenant(app):
    conn, schema = app
    with conn.transaction():
        _as_tenant(conn, schema, BETA)
        assert _pick(_build(conn, 'INVENTORY_VALUATION', {'sku': 'A-1'}), 'valueCents') == [(12488,)]  # 12487.5 rounded
        assert conn.execute("UPDATE report_definitions SET name='mine' WHERE tenant_id=%s", (ALPHA,)).rowcount == 0
    with conn.transaction():
        _as_tenant(conn, schema, None)
        conn.execute("SELECT set_config('inventory.tenant_id', '', true)")
        for kind in ('STOCK', 'INVENTORY_VALUATION', 'INVENTORY_AGING', 'MOVEMENTS', 'TRIAL_BALANCE', 'INCOME_STATEMENT', 'BALANCE_SHEET'):
            assert _build(conn, kind)['rows'] == [], f'{kind} without a tenant must be empty'
        for table in ('report_definitions', 'report_schedules', 'report_executions'):
            assert conn.execute(f'SELECT count(*) FROM {table}').fetchone()[0] == 0
    with pytest.raises(psycopg.errors.InsufficientPrivilege), conn.transaction():
        _as_tenant(conn, schema, BETA)
        conn.execute("INSERT INTO report_definitions(tenant_id,id,name,report_type,created_by) VALUES (%s,'x','x','STOCK','u')", (ALPHA,))
    with pytest.raises(psycopg.errors.ForeignKeyViolation), conn.transaction():
        _as_tenant(conn, schema, BETA)
        conn.execute("DELETE FROM report_definitions")
        conn.execute("INSERT INTO report_executions(tenant_id,id,report_definition_id,name,report_type,filters,format,requested_by)"
                     " VALUES (%s,'e','rd','x','STOCK','{}','csv','u')", (BETA,))


def test_csv_round_trips_and_defuses_formulas(app):
    conn, schema = app
    with conn.transaction():
        _as_tenant(conn, schema, ALPHA)
        text = conn.execute("SELECT report_csv(build_report('INVENTORY_VALUATION', '{}', %s))", (NOW,)).fetchone()[0]
        parsed = list(csv.reader(io.StringIO(text, newline='')))
        assert parsed[0] == ['sku', 'locationId', 'quantity', 'baseUnit', 'valueCents', 'currency', 'complete']
        assert [r[0] for r in parsed[1:]] == ['\'=1+1,"x"', 'A-1', 'B-2']
        assert parsed[3][4] == '' and text.endswith('\r\n')
        moves = conn.execute("SELECT report_csv(build_report('MOVEMENTS', '{}', %s))", (NOW,)).fetchone()[0]
        assert [r[3] for r in csv.reader(io.StringIO(moves, newline=''))][1:] == ['10', '-2.5'], 'negative numbers stay numbers'
        empty = conn.execute("SELECT report_csv(build_report('STOCK', '{\"sku\":\"none\"}', %s))", (NOW,)).fetchone()[0]
        assert empty == 'sku,locationId,quantity,allocated,available,inTransit,baseUnit,stockVersion\r\n'


@pytest.mark.parametrize('kind, filters', [
    ('NONSENSE', {}), ('STOCK', {'asOf': '2026-01-01'}), ('STOCK', {'sku': ''}), ('STOCK', {'sku': 5}), ('STOCK', ['sku']),
    ('BALANCE_SHEET', {'asOf': '2026-02-30'}), ('BALANCE_SHEET', {'asOf': 'today'}), ('BALANCE_SHEET', {'asOf': 'infinity'}),
    ('MOVEMENTS', {'fromDate': '2026-02-02', 'toDate': '2026-02-01'}),
])
def test_invalid_definitions_are_refused_with_a_message(app, kind, filters):
    conn, schema = app
    with pytest.raises(psycopg.errors.InvalidParameterValue), conn.transaction():
        _as_tenant(conn, schema, ALPHA)
        conn.execute("INSERT INTO report_definitions(tenant_id,id,name,report_type,filters,created_by) VALUES (%s,'bad','x',%s,%s,'u')",
                     (ALPHA, kind, json.dumps(filters)))


def test_schedules_run_daily_or_weekly_in_utc(app):
    conn, schema = app
    conn.execute(f'SET search_path TO "{schema}"')
    conn.execute("SET TIME ZONE 'America/Denver'")
    for cron, expected in (('0 13 * * *', (24, 13)), ('0 12 * * *', (25, 12)), ('30 9 * * 0', (27, 9)), ('0 13 * * 4', (24, 13)), ('0 9 * * 4', (31, 9))):
        at = conn.execute('SELECT report_next_run(%s, %s)', (cron, NOW)).fetchone()[0].astimezone(timezone.utc)
        assert (at.day, at.hour) == expected, cron
    conn.commit()
    for cron in ('* * * * *', '60 1 * * *', '0 24 * * *', '0 9 1 * *', '0 9 * * 7', ''):
        with pytest.raises(psycopg.errors.InvalidParameterValue), conn.transaction():
            conn.execute(f'SET LOCAL search_path TO "{schema}"')
            conn.execute('SELECT report_next_run(%s, now())', (cron,))


def test_executions_are_queued_once_and_immutable_when_finished(app):
    conn, schema = app
    insert = ("INSERT INTO report_executions(tenant_id,id,report_definition_id,schedule_id,scheduled_for,name,report_type,filters,format,requested_by)"
              " VALUES (%s,%s,'rd','rs',%s,'Stock','STOCK','{}','csv','u')")
    with conn.transaction():
        _as_tenant(conn, schema, ALPHA)
        conn.execute("INSERT INTO report_schedules(tenant_id,id,report_definition_id,cron_expression,next_run_at,created_by)"
                     " VALUES (%s,'rs','rd','0 9 * * *',%s,'u')", (ALPHA, NOW))
        conn.execute(insert, (ALPHA, 'e1', NOW))
    with pytest.raises(psycopg.errors.UniqueViolation), conn.transaction():
        _as_tenant(conn, schema, ALPHA)
        conn.execute(insert, (ALPHA, 'e2', NOW))
    finish = "UPDATE report_executions SET status='COMPLETED', completed_at=now(), result=%s WHERE id='e1'"
    for statement, params in (
        ("UPDATE report_executions SET filters='{\"sku\":\"A-1\"}' WHERE id='e1'", None),
        (finish, ('{}',)), (finish, (None,)),
        ("UPDATE report_executions SET status='FAILED', completed_at=now() WHERE id='e1'", None),
    ):
        with pytest.raises(psycopg.errors.CheckViolation), conn.transaction():
            _as_tenant(conn, schema, ALPHA)
            conn.execute(statement, params)
    with conn.transaction():
        _as_tenant(conn, schema, ALPHA)
        assert conn.execute(finish, (json.dumps(_build(conn, 'STOCK')),)).rowcount == 1
    for statement in ("UPDATE report_executions SET status='QUEUED', completed_at=NULL, result=NULL WHERE id='e1'", "DELETE FROM report_executions"):
        with pytest.raises(psycopg.errors.CheckViolation), conn.transaction():
            _as_tenant(conn, schema, ALPHA)
            conn.execute(statement)


# The operations every backend calls. They return the JSON the backends send, so a definition,
# schedule or execution looks the same whichever backend answers.

def _call(conn, schema, tenant, statement, *params):
    with conn.transaction():
        _as_tenant(conn, schema, tenant)
        return [row[0] for row in conn.execute(statement, params).fetchall()]


def test_run_report_stores_a_downloadable_result(app):
    conn, schema = app
    [run] = _call(conn, schema, ALPHA, "SELECT run_report('rd', 'e1', 'csv', 'u-1')")
    assert run['id'] == 'e1' and run['tenantId'] == ALPHA and run['reportDefinitionId'] == 'rd'
    assert (run['status'], run['format'], run['type'], run['requestedBy']) == ('COMPLETED', 'csv', 'STOCK', 'u-1')
    assert (run['rowCount'], run['complete'], run['error']) == (3, True, None)
    assert run['createdAt'].endswith('Z') and run['completedAt'].endswith('Z')
    assert _call(conn, schema, ALPHA, "SELECT get_report_execution('e1')") == [run]
    assert _call(conn, schema, ALPHA, 'SELECT * FROM list_report_executions(10)') == [run]
    [content] = _call(conn, schema, ALPHA, "SELECT report_content('e1')")
    assert content.startswith('sku,locationId') and content.count('\r\n') == 4

    _call(conn, schema, ALPHA, "SELECT run_report('rd', 'e2', 'json', 'u-1')")
    [content] = _call(conn, schema, ALPHA, "SELECT report_content('e2')")
    assert [r['sku'] for r in json.loads(content)['rows']] == ['=1+1,"x"', 'A-1', 'B-2']


def test_report_operations_do_not_cross_tenants(app):
    conn, schema = app
    _call(conn, schema, ALPHA, "SELECT create_report('only-alpha', 'Aging', NULL, 'INVENTORY_AGING', '{}', 'u')")
    _call(conn, schema, ALPHA, "SELECT run_report('only-alpha', 'e1', 'csv', 'u')")
    _call(conn, schema, ALPHA, "SELECT schedule_report('only-alpha', 's1', '0 9 * * *', 'csv', 'INTERNAL', 'u')")
    for statement in (
        "SELECT run_report('only-alpha', 'e9', 'csv', 'u')", "SELECT get_report_execution('e1')", "SELECT report_content('e1')",
        "SELECT schedule_report('only-alpha', 's9', '0 9 * * *', 'csv', 'INTERNAL', 'u')", "SELECT set_report_schedule_active('s1', false)",
    ):
        assert _call(conn, schema, BETA, statement) == [None], statement
    for listing in ('list_report_executions(10)', 'list_report_schedules()'):
        assert _call(conn, schema, BETA, f'SELECT * FROM {listing}') == []
    assert [r['id'] for r in _call(conn, schema, BETA, 'SELECT * FROM list_reports()')] == ['rd']


def test_create_report_returns_the_definition(app):
    conn, schema = app
    [report] = _call(conn, schema, ALPHA, "SELECT create_report('r2', ' Shop stock ', NULL, 'STOCK', '{\"locationId\":\"shop\"}', 'u-1')")
    assert {k: v for k, v in report.items() if k != 'createdAt'} == {
        'id': 'r2', 'tenantId': ALPHA, 'name': 'Shop stock', 'description': None, 'type': 'STOCK',
        'filters': {'locationId': 'shop'}, 'createdBy': 'u-1'}
    assert [r['id'] for r in _call(conn, schema, ALPHA, 'SELECT * FROM list_reports()')] == ['rd', 'r2']


@pytest.mark.parametrize('statement', [
    "SELECT create_report('x', ' ', NULL, 'STOCK', '{}', 'u')",
    "SELECT create_report('x', NULL, NULL, 'STOCK', '{}', 'u')",
    "SELECT create_report('x', repeat('n', 201), NULL, 'STOCK', '{}', 'u')",
    "SELECT create_report('x', 'n', NULL, NULL, '{}', 'u')",
    "SELECT create_report('x', 'n', NULL, repeat('T', 40), '{}', 'u')",
    "SELECT run_report('rd', 'x', 'pdf', 'u')",
    "SELECT schedule_report('rd', 'x', '0 9 * * *', 'xlsx', 'INTERNAL', 'u')",
    "SELECT schedule_report('rd', 'x', '0 9 * * *', 'csv', 'EMAIL', 'u')",
    "SELECT schedule_report('rd', 'x', NULL, 'csv', 'INTERNAL', 'u')",
])
def test_bad_input_is_an_invalid_parameter(app, statement):
    conn, schema = app
    with pytest.raises(psycopg.errors.InvalidParameterValue):
        _call(conn, schema, ALPHA, statement)


def test_a_report_that_is_too_long_fails_instead_of_being_cut(app):
    conn, schema = app
    with conn.transaction():
        _as_tenant(conn, schema, ALPHA)
        conn.execute(
            "INSERT INTO stock_movements(tenant_id,id,mutation_id,variant_id,location_id,quantity_delta,reason,occurred_at,quantity_after,version_after)"
            " SELECT %s, 'x'||n, 'x'||n, 'v1', 'shop', 1, 'move', now(), 1, 1 FROM generate_series(1, 9999) n", (ALPHA,))
    _call(conn, schema, ALPHA, "SELECT create_report('m', 'Moves', NULL, 'MOVEMENTS', '{}', 'u')")
    [run] = _call(conn, schema, ALPHA, "SELECT run_report('m', 'e1', 'csv', 'u')")
    assert run['status'] == 'FAILED' and '10,000' in run['error'] and run['rowCount'] is None
    assert _call(conn, schema, ALPHA, "SELECT report_content('e1')") == [None]


def test_due_schedules_run_once_and_move_to_their_next_time(app):
    conn, schema = app
    [schedule] = _call(conn, schema, ALPHA, "SELECT schedule_report('rd', 's1', '0 9 * * *', 'json', 'INTERNAL', 'u-1')")
    assert (schedule['active'], schedule['cronExpression'], schedule['format'], schedule['lastRunAt']) == (True, '0 9 * * *', 'json', None)
    assert 'T09:00:00.000Z' in schedule['nextRunAt']
    assert _call(conn, schema, ALPHA, 'SELECT * FROM run_due_reports(10)') == [], 'nothing is due yet'

    past = "UPDATE report_schedules SET next_run_at = now() - interval '3 days' RETURNING id"
    _call(conn, schema, ALPHA, past)
    assert _call(conn, schema, BETA, 'SELECT * FROM run_due_reports(10)') == []
    [run] = _call(conn, schema, ALPHA, 'SELECT * FROM run_due_reports(10)')
    assert (run['scheduleId'], run['status'], run['format'], run['requestedBy']) == ('s1', 'COMPLETED', 'json', 'u-1')
    assert _call(conn, schema, ALPHA, 'SELECT * FROM run_due_reports(10)') == [], 'missed days are not replayed'
    [after] = _call(conn, schema, ALPHA, 'SELECT * FROM list_report_schedules()')
    assert after['lastRunAt'] is not None and after['nextRunAt'] == schedule['nextRunAt']

    [paused] = _call(conn, schema, ALPHA, "SELECT set_report_schedule_active('s1', false)")
    assert paused['active'] is False
    _call(conn, schema, ALPHA, past)
    assert _call(conn, schema, ALPHA, 'SELECT * FROM run_due_reports(10)') == []
    [resumed] = _call(conn, schema, ALPHA, "SELECT set_report_schedule_active('s1', true)")
    assert resumed['nextRunAt'] == schedule['nextRunAt'], 'resuming never runs a time that passed while paused'


def test_two_workers_never_run_the_same_due_schedule(app, restricted_store):  # noqa: F811
    conn, schema = app
    _call(conn, schema, ALPHA, "SELECT schedule_report('rd', 's1', '0 9 * * *', 'csv', 'INTERNAL', 'u')")
    _call(conn, schema, ALPHA, "UPDATE report_schedules SET next_run_at = now() - interval '1 day' RETURNING id")
    with psycopg.connect(restricted_store['app_dsn'], connect_timeout=5) as other:
        with conn.transaction():
            _as_tenant(conn, schema, ALPHA)
            assert len(conn.execute('SELECT * FROM run_due_reports(10)').fetchall()) == 1
            assert _call(other, schema, ALPHA, 'SELECT * FROM run_due_reports(10)') == []
        assert _call(other, schema, ALPHA, 'SELECT * FROM run_due_reports(10)') == []
