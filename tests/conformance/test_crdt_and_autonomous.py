"""Cross-backend black-box conformance tests for Roadmap 6.5 (CRDTs) & 6.6 (Autonomous Inventory)."""
from urllib.parse import quote
import pytest
from api import key, rows

CRDT_SELECTION = (
    'tenantId sku locationId '
    'increments{regionId count} decrements{regionId count} '
    'value version updatedAt'
)
AUTONOMOUS_LOG_SELECTION = 'id tenantId sku action quantity mode status triggerSource createdAt decidedAt'


def _vector_map(raw):
    if isinstance(raw, list):
        return {entry['regionId']: int(entry['count']) for entry in raw}
    assert isinstance(raw, dict), f'Expected CRDT region vector dict or list, got {type(raw).__name__}'
    return {str(region): int(count) for region, count in raw.items()}


def _to_gql_entries(mapping):
    return [{'regionId': region, 'count': count} for region, count in mapping.items()]


async def _crdt_increment(api, sku, location, region, amount, reject=False):
    if api.gql:
        return await api.graphql(
            'crdtIncrement',
            {
                'sku': ('String!', sku),
                'locationId': ('String!', location),
                'regionId': ('String!', region),
                'amount': ('Int!', amount),
            },
            CRDT_SELECTION,
            mutation=True,
            reject=reject,
        )
    return await api.rest(
        'POST',
        '/crdt/increment',
        {'sku': sku, 'locationId': location, 'regionId': region, 'amount': amount},
        reject=reject,
    )


async def _crdt_decrement(api, sku, location, region, amount, reject=False):
    if api.gql:
        return await api.graphql(
            'crdtDecrement',
            {
                'sku': ('String!', sku),
                'locationId': ('String!', location),
                'regionId': ('String!', region),
                'amount': ('Int!', amount),
            },
            CRDT_SELECTION,
            mutation=True,
            reject=reject,
        )
    return await api.rest(
        'POST',
        '/crdt/decrement',
        {'sku': sku, 'locationId': location, 'regionId': region, 'amount': amount},
        reject=reject,
    )


async def _crdt_merge(api, sku, location, increments, decrements, reject=False):
    if api.gql:
        return await api.graphql(
            'crdtMerge',
            {
                'sku': ('String!', sku),
                'locationId': ('String!', location),
                'increments': ('[CrdtRegionEntryInput!]!', _to_gql_entries(increments)),
                'decrements': ('[CrdtRegionEntryInput!]!', _to_gql_entries(decrements)),
            },
            CRDT_SELECTION,
            mutation=True,
            reject=reject,
        )
    return await api.rest(
        'POST',
        '/crdt/merge',
        {'sku': sku, 'locationId': location, 'increments': increments, 'decrements': decrements},
        reject=reject,
    )


async def _crdt_state(api, sku, location):
    if api.gql:
        return await api.graphql(
            'crdtState',
            {'sku': ('String!', sku), 'locationId': ('String!', location)},
            CRDT_SELECTION,
        )
    return await api.rest('GET', f'/crdt/state/{quote(sku, safe="")}/{quote(location, safe="")}')


async def _crdt_states(api):
    if api.gql:
        return rows(await api.graphql('crdtStates', selection=CRDT_SELECTION))
    return rows(await api.rest('GET', '/crdt/states'), 'states')


def _autonomous_items(api, specs):
    """Build backend-appropriate stock snapshots from (sku, stock, min_stock) tuples."""
    if api.gql:
        return [
            {
                'sku': sku,
                'name': f'Autonomous {sku}',
                'currentStock': stock,
                'safetyStock': max(1, min_stock // 2),
                'avgDailySales': float(max(1, min_stock - (min_stock // 2))) / 5.0,
                'supplierLeadTimeDays': 5,
                'unitCost': 10.0,
                'supplierId': 'SUP-CONFORMANCE',
            }
            for sku, stock, min_stock in specs
        ]
    return [{'sku': sku, 'stock': stock, 'minStock': min_stock} for sku, stock, min_stock in specs]


async def _autonomous_run(api, specs, mode='HUMAN_IN_THE_LOOP', reject=False):
    items = _autonomous_items(api, specs)
    if api.gql:
        return await api.graphql(
            'runAutonomousCycle',
            {
                'items': ('[AutonomousStockItemInput!]!', items),
                'mode': ('String', mode),
            },
            f'runCount logs{{{AUTONOMOUS_LOG_SELECTION}}}',
            mutation=True,
            reject=reject,
        )
    return await api.rest('POST', '/autonomous/run', {'mode': mode, 'items': items}, reject=reject)


async def _autonomous_logs(api, status=None):
    if api.gql:
        args = {'status': ('String', status)} if status is not None else {}
        return rows(await api.graphql('autonomousLogs', args, AUTONOMOUS_LOG_SELECTION))
    params = {'status': status} if status is not None else None
    return rows(await api.rest('GET', '/autonomous/logs', params=params), 'logs')


async def _autonomous_decide(api, log_id, decision, reject=False):
    assert decision in ('approve', 'reject')
    if api.gql:
        field = 'approveAutonomousLog' if decision == 'approve' else 'rejectAutonomousLog'
        return await api.graphql(
            field,
            {'id': ('ID!', log_id)},
            AUTONOMOUS_LOG_SELECTION,
            mutation=True,
            reject=reject,
        )
    return await api.rest('POST', f'/autonomous/logs/{quote(log_id, safe="")}/{decision}', reject=reject)


@pytest.mark.asyncio
async def test_crdt_increment_decrement_and_readback(scenario_api):
    api = scenario_api
    sku = 'CF-CRDT-' + key()[:12].upper()
    location = 'WH-CRDT-' + key()[:8].upper()

    first = await _crdt_increment(api, sku, location, 'us-east-1', 10)
    assert first['value'] == 10 and first['version'] == 1
    assert _vector_map(first['increments']) == {'us-east-1': 10}

    second = await _crdt_increment(api, sku, location, 'eu-west-1', 5)
    assert second['value'] == 15 and second['version'] == 2
    assert _vector_map(second['increments']) == {'us-east-1': 10, 'eu-west-1': 5}

    third = await _crdt_decrement(api, sku, location, 'us-east-1', 3)
    assert third['value'] == 12 and third['version'] == 3
    assert _vector_map(third['decrements']) == {'us-east-1': 3}

    fetched = await _crdt_state(api, sku, location)
    assert fetched['sku'] == sku and fetched['locationId'] == location
    assert fetched['value'] == 12 and fetched['version'] == 3

    listed = [s for s in await _crdt_states(api) if s['sku'] == sku and s['locationId'] == location]
    assert len(listed) == 1 and listed[0]['value'] == 12


@pytest.mark.asyncio
async def test_crdt_merge_idempotency_and_convergence(scenario_api):
    api = scenario_api
    sku = 'CF-CRDT-M-' + key()[:12].upper()
    location = 'WH-MERGE-' + key()[:8].upper()

    await _crdt_increment(api, sku, location, 'us-east-1', 7)

    remote_inc = {'us-east-1': 4, 'eu-west-1': 9}
    remote_dec = {'eu-west-1': 2}
    merged = await _crdt_merge(api, sku, location, remote_inc, remote_dec)
    assert _vector_map(merged['increments']) == {'us-east-1': 7, 'eu-west-1': 9}
    assert _vector_map(merged['decrements']) == {'eu-west-1': 2}
    assert merged['value'] == 14

    # Re-merging the exact same remote replica vector must be idempotent (no double-counting).
    merged_again = await _crdt_merge(api, sku, location, remote_inc, remote_dec)
    assert merged_again['value'] == 14
    assert _vector_map(merged_again['increments']) == {'us-east-1': 7, 'eu-west-1': 9}
    assert _vector_map(merged_again['decrements']) == {'eu-west-1': 2}

    # Negative counter entries must be rejected across all backends.
    await _crdt_merge(api, sku, location, {'us-east-1': -1}, {}, reject=True)


@pytest.mark.asyncio
async def test_autonomous_human_in_the_loop_approve_and_reject(scenario_api):
    api = scenario_api
    sku_approve = 'CF-AUTO-A-' + key()[:10].upper()
    sku_reject = 'CF-AUTO-R-' + key()[:10].upper()
    sku_healthy = 'CF-AUTO-OK-' + key()[:10].upper()

    result = await _autonomous_run(
        api,
        [(sku_approve, 2, 20), (sku_reject, 1, 15), (sku_healthy, 100, 10)],
        mode='HUMAN_IN_THE_LOOP',
    )
    assert result['runCount'] == 2
    logs = rows(result['logs'])
    by_sku = {log['sku']: log for log in logs}
    assert set(by_sku.keys()) == {sku_approve, sku_reject}
    for log in logs:
        assert log['status'] == 'PENDING_APPROVAL'
        assert log['mode'] == 'HUMAN_IN_THE_LOOP'
        assert log['quantity'] > 0
        assert log['decidedAt'] is None

    approved = await _autonomous_decide(api, by_sku[sku_approve]['id'], 'approve')
    assert approved['status'] == 'EXECUTED' and approved['decidedAt'] is not None

    rejected = await _autonomous_decide(api, by_sku[sku_reject]['id'], 'reject')
    assert rejected['status'] == 'REJECTED' and rejected['decidedAt'] is not None

    # Re-approving an already decided log must be rejected.
    await _autonomous_decide(api, by_sku[sku_approve]['id'], 'approve', reject=True)

    executed_ids = {log['id'] for log in await _autonomous_logs(api, status='EXECUTED')}
    rejected_ids = {log['id'] for log in await _autonomous_logs(api, status='REJECTED')}
    assert by_sku[sku_approve]['id'] in executed_ids and by_sku[sku_reject]['id'] not in executed_ids
    assert by_sku[sku_reject]['id'] in rejected_ids and by_sku[sku_approve]['id'] not in rejected_ids


@pytest.mark.asyncio
async def test_autonomous_fully_autonomous_and_validation(scenario_api):
    api = scenario_api
    sku_auto = 'CF-AUTO-F-' + key()[:10].upper()
    sku_healthy = 'CF-AUTO-H-' + key()[:10].upper()

    result = await _autonomous_run(
        api,
        [(sku_auto, 3, 25), (sku_healthy, 120, 10)],
        mode='FULLY_AUTONOMOUS',
    )
    assert result['runCount'] == 1
    logs = rows(result['logs'])
    assert len(logs) == 1
    log = logs[0]
    assert log['sku'] == sku_auto
    assert log['mode'] == 'FULLY_AUTONOMOUS'
    assert log['status'] == 'EXECUTED'
    assert log['decidedAt'] is not None

    executed_ids = {entry['id'] for entry in await _autonomous_logs(api, status='EXECUTED')}
    assert log['id'] in executed_ids

    # Unsupported execution modes must be rejected across all backends.
    await _autonomous_run(api, [(sku_auto, 3, 25)], mode='INVALID_MODE', reject=True)
