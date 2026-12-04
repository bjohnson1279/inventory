"""Plan/apply an insert-only, reconciled import from a legacy schema in one DB.

Supports the shared PHP/TS identity/catalog/stock layout. Populated unsupported
tables block the import; no source rows are changed. A plan digest binds apply
to the exact source, target and ownership manifest inspected during planning.
"""
from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
import hashlib
import json
import os
from pathlib import Path
import sys
from uuid import UUID

import psycopg
from psycopg import sql
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

try:
    from scripts.canonical_schema import SchemaError, run as check_schema, validate_schema
except ModuleNotFoundError:  # python scripts/import_canonical_data.py
    from canonical_schema import SchemaError, run as check_schema, validate_schema

EXCLUDED = {'tenant_registry': 'Connection routing configuration, not tenant business records',
            '_prisma_migrations': 'Legacy migration history', 'schema_migrations': 'Legacy migration history'}
SUPPORTED_CORE = {'tenants','users','roles','permissions','user_roles','role_permissions',
                  'locations','products','product_variants','barcodes','barcode_assignments',
                  'inventory_items','inventories','product_locations'}
SLICE_TABLES = {
    'journals': {'journals', 'journal_lines'},
    'outbox': {'outbox_streams', 'outbox_events'},
    'extended': {
        'accounting_periods', 'cost_layers', 'lots', 'serial_numbers', 'kit_components',
        'suppliers', 'purchase_orders', 'purchase_order_lines', 'transfers', 'transfer_lines',
    },
}
SUPPORTED = SUPPORTED_CORE
TABLES_WITHOUT_METADATA = {'journals', 'journal_lines', 'outbox_streams', 'outbox_events'}
KEYS = {
    'tenants': ('id',), 'roles': ('tenant_id','id'), 'permissions': ('tenant_id','id'),
    'users': ('tenant_id','id'), 'role_permissions': ('tenant_id','role_id','permission_id'),
    'user_roles': ('tenant_id','user_id','role_id'), 'locations': ('tenant_id','id'),
    'products': ('tenant_id','id'), 'variants': ('tenant_id','id'),
    'barcodes': ('tenant_id','value'), 'stock': ('tenant_id','variant_id','location_id'),
    'journals': ('tenant_id','id'), 'journal_lines': ('tenant_id','id'),
    'outbox_streams': ('tenant_id','id'), 'outbox_events': ('tenant_id','id'),
    'accounting_periods': ('tenant_id','id'), 'cost_layers': ('tenant_id','id'),
    'lots': ('tenant_id','id'), 'serial_numbers': ('tenant_id','id'),
    'kit_components': ('tenant_id','kit_variant_id','component_variant_id'),
    'suppliers': ('tenant_id','id'), 'purchase_orders': ('tenant_id','id'),
    'purchase_order_lines': ('tenant_id','id'), 'transfers': ('tenant_id','id'),
    'transfer_lines': ('tenant_id','id'),
}
CORE_LOCK_TABLES = (
    'tenants', 'roles', 'permissions', 'users', 'role_permissions', 'user_roles',
    'locations', 'products', 'variants', 'barcodes', 'stock',
)


def enabled_slices(manifest):
    raw = manifest.get('include_slices') or []
    if not isinstance(raw, list):
        raise SchemaError('manifest include_slices must be a list')
    unknown = set(raw) - set(SLICE_TABLES)
    if unknown:
        raise SchemaError(f'Unknown include_slices entries: {sorted(unknown)}')
    return set(raw)


def parse_exact_cents(row, cents_key, amount_key, label, allow_zero=True):
    if row.get(cents_key) is not None:
        val = int(row[cents_key])
    elif row.get(amount_key) is not None:
        cents = Decimal(str(row[amount_key])) * 100
        if not cents.is_finite() or cents != cents.to_integral_value():
            raise SchemaError(f'{label}: amount is not exact integer cents')
        val = int(cents)
    else:
        raise SchemaError(f'{label}: missing {cents_key}/{amount_key}')
    lo = 0 if allow_zero else 1
    if not lo <= val <= 9007199254740991:
        raise SchemaError(f'{label}: cents out of exact integer bounds')
    return val


def parse_qty(raw, label, positive=False):
    q = Decimal(str(raw))
    if not q.is_finite() or q != q.quantize(Decimal('.000001')):
        raise SchemaError(f'{label}: invalid decimal quantity')
    if positive and q <= 0:
        raise SchemaError(f'{label}: quantity must be > 0')
    if not positive and q < 0:
        raise SchemaError(f'{label}: quantity must be >= 0')
    return q


def json_value(value):
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, UUID):
        return str(value)
    raise TypeError(type(value).__name__)


def encoded(value):
    return json.dumps(value, default=json_value, sort_keys=True, separators=(',', ':'), ensure_ascii=False)


def digest(value):
    return hashlib.sha256(encoded(value).encode()).hexdigest()


def metadata(row):
    # Preserve unmapped business fields, but never duplicate credential hashes.
    return json.loads(encoded({k:v for k,v in row.items() if k not in ('password_hash','token_hash')}))


@dataclass
class Record:
    source_table: str
    source_key: str
    source_hash: str
    table: str
    values: dict

    @property
    def key(self):
        return {name:self.values[name] for name in KEYS[self.table]}

    @property
    def tenant(self):
        return self.values['id'] if self.table == 'tenants' else self.values['tenant_id']


def load_tables(conn, schema):
    names = [row[0] for row in conn.execute("SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname=%s AND c.relkind IN ('r','p') AND NOT c.relispartition ORDER BY c.relname", (schema,))]
    result = {}
    for name in names:
        # Routing metadata contains encrypted database credentials; count only.
        if name in EXCLUDED:
            count = conn.execute(sql.SQL('SELECT count(*) FROM {}.{}').format(sql.Identifier(schema),sql.Identifier(name))).fetchone()[0]
            result[name] = {'excluded_count': count}
        else:
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute(sql.SQL('SELECT * FROM {}.{}').format(sql.Identifier(schema),sql.Identifier(name)))
                result[name] = sorted(cur.fetchall(), key=encoded)
    return result


def convert(source, manifest):
    """Pure conversion: reject ambiguity instead of guessing tenant or SKU ownership."""
    issues, records = [], []
    seen = {}
    tenants = {str(r['id']) for r in source.get('tenants', [])}
    slices = enabled_slices(manifest)
    allowed_tables = set(SUPPORTED_CORE)
    for s in slices:
        allowed_tables |= SLICE_TABLES[s]

    def add(stable, row, target, values, key=None):
        # Empty legacy timestamps use the DB insertion default; preserve NULL in metadata.
        if target not in TABLES_WITHOUT_METADATA:
            values['source_metadata'] = metadata(row)
        identity = (target, encoded({name:values[name] for name in KEYS[target]}))
        record = Record(stable, encoded(key if key is not None else {k:row[k] for k in ('id',) if k in row}), digest(row), target, values)
        if identity in seen:
            issues.append(f'Multiple source rows target the same {target} key')
            return
        seen[identity] = record
        records.append(record)

    def owned(table, row):
        tenant = row.get('tenant_id')
        if tenant is not None:
            if str(tenant) not in tenants:
                raise SchemaError(f'{table}: tenant is absent from tenants')
            return [str(tenant)]
        # Roles and permission definitions are explicitly global in this layout.
        return sorted(tenants)

    for table, rows in source.items():
        if table not in allowed_tables and table not in EXCLUDED and rows:
            issues.append(f'{table}: {len(rows)} rows need a dedicated importer')
    if not tenants and any(source.get(table) for table in allowed_tables - {'tenants'}):
        issues.append('No tenant records; cannot assign populated legacy data')
    try:
        for row in source.get('tenants', []):
            values = {'id':str(row['id']), 'name':row['name']}
            if row.get('created_at'): values['created_at'] = row['created_at']
            add('tenants', row, 'tenants', values)
        role_owners = {}
        for row in source.get('roles', []):
            for tenant in owned('roles', row):
                role_owners[(tenant,str(row['id']))] = True
                add('roles', row, 'roles', {'tenant_id':tenant,'id':str(row['id']),'name':row['name']})

        permission_defs = {str(r['id']):r for r in source.get('permissions', [])}
        permission_ids = set(permission_defs)
        for row in source.get('role_permissions', []):
            permission_ids.add(str(row.get('permission', row.get('permission_id'))))
        for tenant in sorted(tenants):
            for identifier in sorted(permission_ids):
                row = permission_defs.get(identifier, {'id':identifier})
                if row.get('tenant_id') is not None and str(row['tenant_id']) != tenant: continue
                add('permissions' if identifier in permission_defs else 'role_permissions', row, 'permissions', {'tenant_id':tenant,'id':identifier}, {'permission':identifier})
        for row in source.get('role_permissions', []):
            role = str(row['role_id'])
            assigned = False
            for tenant in owned('role_permissions', row):
                if (tenant,role) not in role_owners: continue
                assigned = True
                permission = str(row.get('permission',row.get('permission_id')))
                add('role_permissions', row, 'role_permissions', {'tenant_id':tenant,'role_id':role,'permission_id':permission}, {'role':role,'permission':permission})
            if not assigned: raise SchemaError('role_permissions: unknown or cross-tenant role')

        user_index = {str(r['id']):r for r in source.get('users', [])}
        memberships = {}
        for row in source.get('user_roles', []):
            user = user_index.get(str(row['user_id']))
            if user is None: raise SchemaError('user_roles: unknown user')
            tenant, role = str(user['tenant_id']), str(row['role_id'])
            if (tenant,role) not in role_owners: raise SchemaError('user_roles: cross-tenant or unknown role')
            memberships.setdefault(str(user['id']), []).append(role)
        emails = set()
        for row in source.get('users', []):
            tenant = str(row['tenant_id'])
            if tenant not in tenants: raise SchemaError('users: unknown tenant')
            email = row['email'].strip().lower()
            if (tenant,email) in emails: raise SchemaError('users: normalized email collision')
            emails.add((tenant,email))
            roles = sorted(memberships.get(str(row['id']), []))
            # This compatibility field never grants a missing membership.
            role = roles[0] if len(roles) == 1 else ('MULTIPLE' if roles else 'NONE')
            values = {'tenant_id':tenant,'id':str(row['id']),'email':email,'password_hash':row['password_hash'],
                      'display_name':row.get('name'),'active':row['active'],'role':role}
            if row.get('created_at'): values['created_at'] = row['created_at']
            add('users', row, 'users', values)
        for row in source.get('user_roles', []):
            tenant = str(user_index[str(row['user_id'])]['tenant_id'])
            add('user_roles', row, 'user_roles', {'tenant_id':tenant,'user_id':str(row['user_id']),'role_id':str(row['role_id'])}, {'user':str(row['user_id']),'role':str(row['role_id'])})

        location_keys = set()
        for row in source.get('locations', []):
            owners = [str(row['tenant_id'])] if row.get('tenant_id') else manifest.get('location_owners', {}).get(str(row['id']))
            if not owners: raise SchemaError('locations: explicit location_owners mapping required')
            if len(set(owners)) != len(owners): raise SchemaError('locations: duplicate owner')
            for tenant in owners:
                if tenant not in tenants: raise SchemaError('locations: mapped tenant does not exist')
                location_keys.add((tenant,str(row['id'])))
                add('locations', row, 'locations', {'tenant_id':tenant,'id':str(row['id']),'name':row['name']})

        parents = {}
        for row in source.get('products', []):
            owners = owned('products', row)
            if len(owners) != 1 and row.get('tenant_id') is None:
                raise SchemaError('products: unscoped parent requires a dedicated tenant mapping')
            if not owners: raise SchemaError('products: unknown tenant')
            tenant = owners[0]
            parents[str(row['id'])] = (tenant,row)
            values = {'tenant_id':tenant,'id':str(row['id']),'name':row['name'],'description':row.get('description')}
            if row.get('created_at'): values['created_at'] = row['created_at']
            add('products', row, 'products', values)
        variants = list(source.get('product_variants', []))
        explicit_parents = {str(r['product_id']) for r in variants}
        for parent_id, (tenant,row) in parents.items():
            if parent_id not in explicit_parents and row.get('sku'):
                variants.append({**row,'product_id':parent_id,'_single_sku':True})
        variant_index, sku_index = {}, {}
        for row in variants:
            parent = parents.get(str(row['product_id']))
            if parent is None: raise SchemaError('product_variants: unknown parent')
            tenant, product = parent
            if row.get('tenant_id') is not None and str(row['tenant_id']) != tenant: raise SchemaError('product_variants: cross-tenant parent')
            sku = str(row['sku'])
            if (tenant,sku) in sku_index: raise SchemaError('product_variants: duplicate tenant SKU')
            amount = row.get('price_amount',row.get('price',product.get('price_amount',product.get('price'))))
            # An unknown selling price cannot safely become a zero-priced item.
            if amount is None: raise SchemaError('product_variants: missing price; explicit pricing migration required')
            cents = Decimal(str(amount)) * 100
            if not cents.is_finite() or cents != cents.to_integral_value() or not 0 <= cents <= 9007199254740991:
                raise SchemaError('product_variants: price is not exact nonnegative cents')
            currency = row.get('currency') or product.get('currency') or manifest.get('currency')
            if not currency: raise SchemaError('product_variants: currency required')
            identifier = str(row['id'])
            sku_index[(tenant,sku)] = identifier
            variant_index[identifier] = (tenant,identifier)
            add('products' if row.get('_single_sku') else 'product_variants', row, 'variants', {'tenant_id':tenant,'id':identifier,'product_id':str(row['product_id']),
                'sku':sku,'name':row.get('name',product['name']),'price_cents':int(cents),'currency':currency,'base_unit':row.get('base_unit','each')})
        for table in ('barcodes','barcode_assignments'):
            for row in source.get(table, []):
                variant = variant_index.get(str(row['variant_id']))
                if variant is None: raise SchemaError(f'{table}: unknown variant')
                tenant, identifier = variant
                if row.get('tenant_id') is not None and str(row['tenant_id']) != tenant: raise SchemaError(f'{table}: cross-tenant barcode')
                add(table, row, 'barcodes', {'tenant_id':tenant,'variant_id':identifier,'value':row.get('value',row.get('barcode_value')),'is_primary':row['is_primary']})

        for table in ('inventory_items','inventories','product_locations'):
            for row in source.get(table, []):
                if table == 'product_locations':
                    parent = parents.get(str(row['product_id']))
                    if parent is None: raise SchemaError('product_locations: unknown product')
                    tenant, product = parent
                    identifier = sku_index.get((tenant,str(product.get('sku'))))
                    if identifier is None: raise SchemaError('product_locations: ambiguous product/variant stock')
                    if row.get('open_box_quantity',0) or row.get('damaged_quantity',0):
                        raise SchemaError('product_locations: nonzero condition stock needs a disposition migration')
                    quantity, allocated, transit = row['stock_quantity'],row['allocated_quantity'],row['in_transit_quantity']
                else:
                    matches = [(t,v) for (t,sku),v in sku_index.items() if sku == str(row['sku']) and (not row.get('tenant_id') or t == str(row['tenant_id']))]
                    if len(matches) != 1: raise SchemaError(f'{table}: ambiguous or unknown SKU owner')
                    tenant, identifier = matches[0]
                    quantity, allocated, transit = row['quantity'],row['allocated'],row['in_transit']
                location = str(row.get('location_id',row.get('locationId')))
                if (tenant,location) not in location_keys: raise SchemaError(f'{table}: missing tenant location')
                quantities = [Decimal(str(v)) for v in (quantity,allocated,transit)]
                if any(not v.is_finite() or v < 0 or v != v.quantize(Decimal('.000001')) for v in quantities) or quantities[1] > quantities[0]:
                    raise SchemaError(f'{table}: invalid stock quantities')
                add(table, row, 'stock', {'tenant_id':tenant,'variant_id':identifier,'location_id':location,'quantity':quantities[0],
                    'allocated':quantities[1],'in_transit':quantities[2],'version':row.get('version',row.get('version_id',0))}, {'variant':identifier,'location':location})

        if 'journals' in slices:
            journal_rows = list(source.get('journals', []))
            # Order non-reversal journals before reversals so self-FK (tenant_id, reversal_of) resolves cleanly.
            journal_rows.sort(key=lambda r: (1 if r.get('reversal_of') else 0, str(r.get('tenant_id')), int(r.get('number', 0)), str(r.get('id'))))
            journal_keys = {}
            for row in journal_rows:
                tenant = str(row['tenant_id'])
                if tenant not in tenants: raise SchemaError('journals: unknown tenant')
                jid = str(row['id'])
                currency = str(row.get('currency') or manifest.get('currency') or '').upper()
                if len(currency) != 3: raise SchemaError('journals: 3-letter currency required')
                status = str(row.get('status', 'DRAFT')).upper()
                if status not in ('DRAFT', 'POSTED'): raise SchemaError('journals: invalid status')
                method = str(row.get('accounting_method', 'ACCRUAL')).upper()
                if method not in ('CASH', 'ACCRUAL'): raise SchemaError('journals: invalid accounting_method')
                kind = str(row.get('kind', 'MANUAL')).upper()
                entry_date = row['entry_date'] if isinstance(row['entry_date'], date) else date.fromisoformat(str(row['entry_date']))
                values = {
                    'tenant_id': tenant, 'id': jid, 'number': int(row['number']), 'entry_date': entry_date,
                    'description': str(row['description']), 'accounting_method': method, 'currency': currency,
                    'status': status, 'source_id': row.get('source_id'), 'reversal_of': row.get('reversal_of'),
                    'reference_id': row.get('reference_id'), 'actor_id': str(row['actor_id']), 'kind': kind,
                }
                if row.get('created_at'): values['created_at'] = row['created_at']
                journal_keys[(tenant, jid)] = status
                add('journals', row, 'journals', values)

            line_totals = {k: [0, 0, 0] for k in journal_keys}
            for row in source.get('journal_lines', []):
                tenant, jid = str(row['tenant_id']), str(row['journal_id'])
                if (tenant, jid) not in journal_keys: raise SchemaError('journal_lines: unknown journal')
                side = str(row['side']).upper()
                if side not in ('DEBIT', 'CREDIT'): raise SchemaError('journal_lines: invalid side')
                cents = parse_exact_cents(row, 'amount_cents', 'amount', 'journal_lines', allow_zero=False)
                line_totals[(tenant, jid)][0] += 1
                if side == 'DEBIT': line_totals[(tenant, jid)][1] += cents
                else: line_totals[(tenant, jid)][2] += cents
                add('journal_lines', row, 'journal_lines', {
                    'tenant_id': tenant, 'id': str(row['id']), 'journal_id': jid,
                    'account_code': str(row['account_code']), 'account_name': str(row['account_name']),
                    'account_category': str(row['account_category']), 'side': side, 'amount_cents': cents,
                    'memo': row.get('memo'),
                })
            for (tenant, jid), status in journal_keys.items():
                cnt, deb, cred = line_totals[(tenant, jid)]
                if status == 'POSTED' and (cnt < 2 or cnt > 100 or deb <= 0 or deb != cred):
                    raise SchemaError(f'journals: posted journal {jid} failed balance reconciliation')

        if 'outbox' in slices:
            stream_max = {}
            explicit_streams = {}
            for row in source.get('outbox_streams', []):
                tenant, sid = str(row['tenant_id']), str(row['id'])
                if tenant not in tenants: raise SchemaError('outbox_streams: unknown tenant')
                explicit_streams[(tenant, sid)] = row
                stream_max[(tenant, sid)] = max(int(row.get('next_sequence', 1)), 1)
            event_rows = list(source.get('outbox_events', []))
            for row in event_rows:
                tenant, sid, seq = str(row['tenant_id']), str(row['stream_id']), int(row['sequence'])
                if tenant not in tenants: raise SchemaError('outbox_events: unknown tenant')
                if seq < 1: raise SchemaError('outbox_events: sequence must be >= 1')
                stream_max[(tenant, sid)] = max(stream_max.get((tenant, sid), 1), seq + 1)
            for (tenant, sid), next_seq in sorted(stream_max.items()):
                src_row = explicit_streams.get((tenant, sid), {'tenant_id': tenant, 'id': sid, 'next_sequence': next_seq})
                add('outbox_streams', src_row, 'outbox_streams', {'tenant_id': tenant, 'id': sid, 'next_sequence': next_seq}, {'tenant_id': tenant, 'id': sid})
            for row in event_rows:
                tenant = str(row['tenant_id'])
                payload = row['payload']
                if isinstance(payload, str):
                    raise SchemaError('outbox_events: payload must be a JSON object, not an encoded string')
                if not isinstance(payload, dict):
                    raise SchemaError('outbox_events: payload must be a JSON object')
                status = str(row.get('status', 'PENDING')).upper()
                values = {
                    'tenant_id': tenant, 'id': str(row['id']), 'stream_id': str(row['stream_id']),
                    'sequence': int(row['sequence']), 'aggregate_type': str(row['aggregate_type']),
                    'aggregate_id': str(row['aggregate_id']), 'event_type': str(row['event_type']),
                    'payload': payload, 'status': status, 'attempts': int(row.get('attempts', 0)),
                    'cycle_attempts': int(row.get('cycle_attempts', 0)), 'version': int(row.get('version', 0)),
                    'next_attempt_at': row.get('next_attempt_at'), 'last_attempt_at': row.get('last_attempt_at'),
                    'last_error': row.get('last_error'), 'lease_token': row.get('lease_token'),
                    'lease_expires_at': row.get('lease_expires_at'), 'published_at': row.get('published_at'),
                }
                if row.get('occurred_at'): values['occurred_at'] = row['occurred_at']
                add('outbox_events', row, 'outbox_events', values)

        if 'extended' in slices:
            for row in source.get('accounting_periods', []):
                tenant = str(row['tenant_id'])
                if tenant not in tenants: raise SchemaError('accounting_periods: unknown tenant')
                sd = row['start_date'] if isinstance(row['start_date'], date) else date.fromisoformat(str(row['start_date']))
                ed = row['end_date'] if isinstance(row['end_date'], date) else date.fromisoformat(str(row['end_date']))
                values = {
                    'tenant_id': tenant, 'id': str(row['id']), 'name': str(row['name']),
                    'start_date': sd, 'end_date': ed, 'status': str(row.get('status', 'OPEN')).upper(),
                    'closed_at': row.get('closed_at'), 'closed_by': row.get('closed_by'),
                }
                if row.get('created_at'): values['created_at'] = row['created_at']
                add('accounting_periods', row, 'accounting_periods', values)
            for row in source.get('cost_layers', []):
                tenant, vid, lid = str(row['tenant_id']), str(row['variant_id']), str(row['location_id'])
                if (tenant, lid) not in location_keys or variant_index.get(vid) != (tenant, vid):
                    raise SchemaError('cost_layers: unknown variant or location')
                init_q = parse_qty(row['initial_quantity'], 'cost_layers', positive=True)
                rem_q = parse_qty(row['remaining_quantity'], 'cost_layers', positive=False)
                if rem_q > init_q: raise SchemaError('cost_layers: remaining_quantity exceeds initial_quantity')
                cents = parse_exact_cents(row, 'unit_cost_cents', 'unit_cost', 'cost_layers')
                values = {
                    'tenant_id': tenant, 'id': str(row['id']), 'variant_id': vid, 'location_id': lid,
                    'method': str(row.get('method', 'FIFO')).upper(), 'initial_quantity': init_q,
                    'remaining_quantity': rem_q, 'unit_cost_cents': cents,
                    'currency': str(row.get('currency') or manifest.get('currency') or 'USD').upper(),
                    'source_movement_id': row.get('source_movement_id'), 'version': int(row.get('version', 0)),
                }
                if row.get('received_at'): values['received_at'] = row['received_at']
                add('cost_layers', row, 'cost_layers', values)
            lot_keys = set()
            for row in source.get('lots', []):
                tenant, vid, lid = str(row['tenant_id']), str(row['variant_id']), str(row['location_id'])
                if (tenant, lid) not in location_keys or variant_index.get(vid) != (tenant, vid):
                    raise SchemaError('lots: unknown variant or location')
                lot_keys.add((tenant, str(row['id'])))
                values = {
                    'tenant_id': tenant, 'id': str(row['id']), 'variant_id': vid, 'location_id': lid,
                    'lot_number': str(row['lot_number']), 'quantity': parse_qty(row.get('quantity', 0), 'lots'),
                    'manufactured_at': row.get('manufactured_at'), 'expires_at': row.get('expires_at'),
                    'status': str(row.get('status', 'ACTIVE')).upper(),
                }
                if row.get('created_at'): values['created_at'] = row['created_at']
                add('lots', row, 'lots', values)
            for row in source.get('serial_numbers', []):
                tenant, vid = str(row['tenant_id']), str(row['variant_id'])
                if variant_index.get(vid) != (tenant, vid): raise SchemaError('serial_numbers: unknown variant')
                lid = str(row['location_id']) if row.get('location_id') is not None else None
                if lid is not None and (tenant, lid) not in location_keys: raise SchemaError('serial_numbers: unknown location')
                lot_id = str(row['lot_id']) if row.get('lot_id') is not None else None
                if lot_id is not None and (tenant, lot_id) not in lot_keys: raise SchemaError('serial_numbers: unknown lot')
                cents = parse_exact_cents(row, 'unit_cost_cents', 'unit_cost', 'serial_numbers') if (row.get('unit_cost_cents') is not None or row.get('unit_cost') is not None) else None
                values = {
                    'tenant_id': tenant, 'id': str(row['id']), 'variant_id': vid, 'location_id': lid,
                    'lot_id': lot_id, 'serial_number': str(row['serial_number']),
                    'status': str(row.get('status', 'AVAILABLE')).upper(),
                    'unit_cost_cents': cents, 'currency': str(row['currency']).upper() if row.get('currency') else None,
                }
                if row.get('created_at'): values['created_at'] = row['created_at']
                add('serial_numbers', row, 'serial_numbers', values)
            for row in source.get('kit_components', []):
                tenant, kvid, cvid = str(row['tenant_id']), str(row['kit_variant_id']), str(row['component_variant_id'])
                if variant_index.get(kvid) != (tenant, kvid) or variant_index.get(cvid) != (tenant, cvid):
                    raise SchemaError('kit_components: unknown kit or component variant')
                add('kit_components', row, 'kit_components', {
                    'tenant_id': tenant, 'kit_variant_id': kvid, 'component_variant_id': cvid,
                    'quantity': parse_qty(row['quantity'], 'kit_components', positive=True),
                }, {'kit': kvid, 'component': cvid})
            supplier_keys = set()
            for row in source.get('suppliers', []):
                tenant = str(row['tenant_id'])
                if tenant not in tenants: raise SchemaError('suppliers: unknown tenant')
                supplier_keys.add((tenant, str(row['id'])))
                email = row['email'].strip().lower() if row.get('email') and str(row['email']).strip() else None
                values = {
                    'tenant_id': tenant, 'id': str(row['id']), 'code': str(row['code']), 'name': str(row['name']),
                    'email': email, 'currency': str(row.get('currency') or manifest.get('currency') or 'USD').upper(),
                    'active': bool(row.get('active', True)),
                }
                if row.get('created_at'): values['created_at'] = row['created_at']
                add('suppliers', row, 'suppliers', values)
            po_keys = set()
            for row in source.get('purchase_orders', []):
                tenant, sid, lid = str(row['tenant_id']), str(row['supplier_id']), str(row['location_id'])
                if (tenant, sid) not in supplier_keys or (tenant, lid) not in location_keys:
                    raise SchemaError('purchase_orders: unknown supplier or location')
                po_keys.add((tenant, str(row['id'])))
                values = {
                    'tenant_id': tenant, 'id': str(row['id']), 'supplier_id': sid, 'location_id': lid,
                    'po_number': str(row['po_number']), 'status': str(row.get('status', 'DRAFT')).upper(),
                    'currency': str(row.get('currency') or manifest.get('currency') or 'USD').upper(),
                    'expected_at': row.get('expected_at'),
                }
                if row.get('created_at'): values['created_at'] = row['created_at']
                add('purchase_orders', row, 'purchase_orders', values)
            for row in source.get('purchase_order_lines', []):
                tenant, pid, vid = str(row['tenant_id']), str(row['purchase_order_id']), str(row['variant_id'])
                if (tenant, pid) not in po_keys or variant_index.get(vid) != (tenant, vid):
                    raise SchemaError('purchase_order_lines: unknown purchase order or variant')
                oqty = parse_qty(row['ordered_quantity'], 'purchase_order_lines', positive=True)
                rqty = parse_qty(row.get('received_quantity', 0), 'purchase_order_lines')
                if rqty > oqty: raise SchemaError('purchase_order_lines: received_quantity exceeds ordered_quantity')
                cents = parse_exact_cents(row, 'unit_cost_cents', 'unit_cost', 'purchase_order_lines')
                add('purchase_order_lines', row, 'purchase_order_lines', {
                    'tenant_id': tenant, 'id': str(row['id']), 'purchase_order_id': pid, 'variant_id': vid,
                    'ordered_quantity': oqty, 'received_quantity': rqty, 'unit_cost_cents': cents,
                })
            transfer_keys = set()
            for row in source.get('transfers', []):
                tenant, flid, tlid = str(row['tenant_id']), str(row['from_location_id']), str(row['to_location_id'])
                if (tenant, flid) not in location_keys or (tenant, tlid) not in location_keys:
                    raise SchemaError('transfers: unknown from/to location')
                transfer_keys.add((tenant, str(row['id'])))
                values = {
                    'tenant_id': tenant, 'id': str(row['id']), 'from_location_id': flid, 'to_location_id': tlid,
                    'status': str(row.get('status', 'DRAFT')).upper(),
                    'shipped_at': row.get('shipped_at'), 'received_at': row.get('received_at'),
                }
                if row.get('created_at'): values['created_at'] = row['created_at']
                add('transfers', row, 'transfers', values)
            for row in source.get('transfer_lines', []):
                tenant, tid, vid = str(row['tenant_id']), str(row['transfer_id']), str(row['variant_id'])
                if (tenant, tid) not in transfer_keys or variant_index.get(vid) != (tenant, vid):
                    raise SchemaError('transfer_lines: unknown transfer or variant')
                qty = parse_qty(row['quantity'], 'transfer_lines', positive=True)
                rqty = parse_qty(row.get('received_quantity', 0), 'transfer_lines')
                if rqty > qty: raise SchemaError('transfer_lines: received_quantity exceeds quantity')
                add('transfer_lines', row, 'transfer_lines', {
                    'tenant_id': tenant, 'id': str(row['id']), 'transfer_id': tid, 'variant_id': vid,
                    'quantity': qty, 'received_quantity': rqty,
                })
    except (KeyError, TypeError, ValueError, ArithmeticError) as exc:
        issues.append(f'Unsupported or invalid legacy shape ({type(exc).__name__})')
    except SchemaError as exc:
        issues.append(str(exc))
    return records, issues


def select_row(conn, schema, record):
    where = sql.SQL(' AND ').join(sql.SQL('{} = %s').format(sql.Identifier(k)) for k in record.key)
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(sql.SQL('SELECT * FROM {}.{} WHERE {}').format(sql.Identifier(schema),sql.Identifier(record.table),where), list(record.key.values()))
        return cur.fetchone()


def parameters(values):
    return [Jsonb(v) if isinstance(v,dict) else v for v in values]


def insert_records(conn, target, records):
    posted_journals = []
    for record in records:
        if select_row(conn,target,record) is None:
            values = dict(record.values)
            if record.table == 'journals' and values.get('status') == 'POSTED':
                # Insert as DRAFT so journal_lines_immutable allows attaching lines before posting.
                values['status'] = 'DRAFT'
                posted_journals.append(record)
            names = list(values)
            conn.execute(sql.SQL('INSERT INTO {}.{} ({}) VALUES ({})').format(sql.Identifier(target),sql.Identifier(record.table),
                sql.SQL(',').join(map(sql.Identifier,names)),sql.SQL(',').join(sql.Placeholder() for _ in names)), parameters(values.values()))
    for record in posted_journals:
        conn.execute(
            sql.SQL("UPDATE {}.journals SET status = 'POSTED' WHERE tenant_id = %s AND id = %s").format(sql.Identifier(target)),
            (record.values['tenant_id'], record.values['id']),
        )
    conn.execute('SET CONSTRAINTS ALL IMMEDIATE')
    for record in records:
        imported = select_row(conn,target,record)
        if imported is None or any(imported[k] != v for k,v in record.values.items()): raise SchemaError('Post-import row reconciliation failed')


def execute(conn, manifest, apply=False, expected_plan=None):
    source_schema, target = manifest['source_schema'],manifest.get('target_schema','inventory')
    validate_schema(target)
    if source_schema == target: raise SchemaError('Source and target schemas must differ')
    if not manifest.get('source_id') or len(manifest['source_id']) > 100: raise SchemaError('source_id must be 1–100 characters')
    # RLS-filtered reads must never look like an empty successful migration.
    privileged = conn.execute('SELECT rolsuper OR rolbypassrls FROM pg_roles WHERE rolname=current_user').fetchone()[0]
    if not privileged: raise SchemaError('Use a migration administrator with BYPASSRLS; runtime roles cannot import')
    check_schema(conn, 'check', target)
    source = load_tables(conn, source_schema)
    if not source: raise SchemaError('Source schema has no tables')
    if apply:
        # Freeze source writes and canonical changes while reconciling the copy.
        names = sorted(source)
        conn.execute(sql.SQL('LOCK TABLE {} IN SHARE MODE').format(sql.SQL(',').join(sql.SQL('{}.{}').format(sql.Identifier(source_schema),sql.Identifier(t)) for t in names)))
        lock_targets = list(CORE_LOCK_TABLES)
        for s in sorted(enabled_slices(manifest)):
            lock_targets.extend(sorted(SLICE_TABLES[s]))
        lock_targets.append('import_rows')
        conn.execute(sql.SQL('LOCK TABLE {} IN SHARE ROW EXCLUSIVE MODE').format(sql.SQL(',').join(sql.SQL('{}.{}').format(sql.Identifier(target),sql.Identifier(t)) for t in lock_targets)))
        source = load_tables(conn, source_schema)
    records, issues = convert(source, manifest)
    target_rows = load_tables(conn, target)
    expected_receipts = {(r.tenant,r.source_table,r.source_key,r.table) for r in records}
    for receipt in target_rows['import_rows']:
        if receipt['source_id'] == manifest['source_id'] and (receipt['tenant_id'],receipt['source_table'],receipt['source_key'],receipt['target_table']) not in expected_receipts:
            issues.append('Previously imported source record disappeared; explicit reconciliation required')
    plan_digest = digest({'manifest':manifest,'source':source,'target':target_rows})
    existing, inserting = 0, 0
    for record in records:
        row = select_row(conn, target, record)
        if row is None:
            inserting += 1
        elif any(row[k] != v for k,v in record.values.items()):
            issues.append(f'{record.table}: existing target differs; refusing overwrite')
        else:
            existing += 1
        receipt = conn.execute(sql.SQL('SELECT source_hash,target_hash,target_key FROM {}.import_rows WHERE tenant_id=%s AND source_id=%s AND source_table=%s AND source_key=%s AND target_table=%s').format(sql.Identifier(target)),
            (record.tenant,manifest['source_id'],record.source_table,record.source_key,record.table)).fetchone()
        if receipt and (receipt[0] != record.source_hash or row is None or receipt[1] != digest(row) or receipt[2] != record.key):
            issues.append(f'{record.table}: imported source or target changed since prior import')
    report = {'source_id':manifest['source_id'],'source_schema':source_schema,'target_schema':target,'plan_digest':plan_digest,
        'source_counts':{t:(r['excluded_count'] if t in EXCLUDED else len(r)) for t,r in source.items()},
        'excluded':{t:reason for t,reason in EXCLUDED.items() if t in source},
        'target_counts':dict(sorted(Counter(r.table for r in records).items())),
        'insert':inserting,'already_present':existing,'issues':sorted(set(issues)),'applied':False}
    if 'journals' in enabled_slices(manifest):
        j_recs = [r for r in records if r.table == 'journals']
        jl_recs = [r for r in records if r.table == 'journal_lines']
        report['journal_reconciliation'] = {
            'journal_count': len(j_recs),
            'posted_count': sum(1 for r in j_recs if r.values['status'] == 'POSTED'),
            'debit_cents_total': sum(r.values['amount_cents'] for r in jl_recs if r.values['side'] == 'DEBIT'),
            'credit_cents_total': sum(r.values['amount_cents'] for r in jl_recs if r.values['side'] == 'CREDIT'),
        }
    if not apply:
        if not report['issues']:
            conn.execute('SAVEPOINT canonical_import_preview')
            try:
                insert_records(conn,target,records)
            except psycopg.Error as exc:
                report['issues'].append(f'Target constraint validation failed ({exc.sqlstate})')
            finally:
                conn.execute('ROLLBACK TO SAVEPOINT canonical_import_preview')
                conn.execute('RELEASE SAVEPOINT canonical_import_preview')
        return report
    if report['issues']: raise SchemaError('Import blocked: ' + '; '.join(report['issues']))
    if expected_plan != plan_digest: raise SchemaError('Plan digest changed or missing; generate and review a new dry-run plan')
    insert_records(conn,target,records)
    for record in records:
        imported = select_row(conn,target,record)
        conn.execute(sql.SQL('INSERT INTO {}.import_rows(tenant_id,source_id,source_table,source_key,target_table,target_key,source_hash,target_hash) VALUES (%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING').format(sql.Identifier(target)),
            (record.tenant,manifest['source_id'],record.source_table,record.source_key,record.table,Jsonb(record.key),record.source_hash,digest(imported)))
    if load_tables(conn,source_schema) != source: raise SchemaError('Source changed during import')
    report['applied'] = True
    report['reconciled_rows'] = len(records)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command',choices=('plan','apply'))
    parser.add_argument('--manifest',type=Path,required=True)
    parser.add_argument('--expect-plan')
    parser.add_argument('--report',type=Path,required=True)
    args = parser.parse_args()
    dsn = os.getenv('CANONICAL_DATABASE_URL')
    if not dsn: parser.error('Set CANONICAL_DATABASE_URL')
    try:
        manifest = json.loads(args.manifest.read_text(encoding='utf-8'))
        with psycopg.connect(dsn,connect_timeout=5) as conn:
            report = execute(conn,manifest,args.command == 'apply',args.expect_plan)
        # Success is reported only after commit. DB receipts remain authoritative
        # if the report filesystem fails after a successful database commit.
        args.report.write_text(json.dumps(report,indent=2)+'\n',encoding='utf-8')
        print(json.dumps(report,indent=2))
        return 1 if report['issues'] else 0
    except SchemaError as exc:
        print(str(exc),file=sys.stderr)
    except psycopg.Error as exc:
        print(f'PostgreSQL import failed ({exc.sqlstate or type(exc).__name__}); transaction rolled back',file=sys.stderr)
    except (OSError, ValueError, KeyError) as exc:
        print(f'Manifest/report operation failed ({type(exc).__name__}); inspect import_rows before retrying an apply',file=sys.stderr)
    return 1


if __name__ == '__main__':
    raise SystemExit(main())
