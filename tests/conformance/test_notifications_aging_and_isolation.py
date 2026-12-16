"""Cross-backend black-box conformance tests for Roadmap 15.4 (Aging), 15.3 (Notifications), and 12.1 (Tenant Isolation)."""
import uuid
import httpx
import pytest
from urllib.parse import quote
from api import API, key, rows
from scripts.conformance_runtime import bootstrap, origin


@pytest.mark.asyncio
async def test_inventory_aging_report(scenario_api):
    api = scenario_api
    product = await api.product()
    await api.move('receive', product['sku'], 12, cost=250)

    if api.gql:
        report = await api.graphql(
            'generateAgingReport',
            {'tenantId': ('ID!', api.tenant)},
            'generatedAt buckets{bucket sku quantity value}',
        )
        assert report.get('generatedAt')
        buckets = rows(report, 'buckets')
        fresh = [b for b in buckets if b['bucket'] == '0_30_DAYS' and b['quantity'] >= 12]
        assert fresh, f'Expected received stock in 0_30_DAYS aging bucket, got {buckets}'
    elif api.python:
        analysis = await api.rest(
            'GET',
            f'/aging/{quote(product["sku"], safe="")}',
            params={'location_id': api.location},
        )
        assert analysis['sku'] == product['sku']
        assert analysis['aging_bucket'] == '0_30_DAYS'
        assert analysis['is_dead_stock'] is False
        assert analysis['locked_capital_cents'] == 3000
    elif api.php:
        report = await api.rest('GET', f'/aging/report/{quote(api.tenant, safe="")}')
        assert report['agingBucket'] == '0_30_DAYS'
        assert report['currentQuantity'] >= 12
        assert report['lockedCapitalCents'] >= 3000
        assert report['isDeadStock'] is False
    else:
        report = await api.rest('GET', f'/aging/report/{quote(api.tenant, safe="")}')
        assert report['tenantId'] == api.tenant
        assert report['totalQuantity'] >= 12
        assert report['totalValueCents'] >= 3000
        fresh = [b for b in rows(report, 'buckets') if b['bucket'] == '0_30_DAYS']
        assert len(fresh) == 1 and fresh[0]['quantity'] >= 12


@pytest.mark.asyncio
async def test_notification_inbox_readback(scenario_api):
    api = scenario_api
    if api.gql:
        items = rows(await api.graphql('notifications', {'tenantId': ('ID!', api.tenant)}, 'id title message isRead'))
    elif api.php:
        items = rows(await api.rest('GET', '/notifications'), 'notifications')
    elif api.python:
        items = rows(await api.rest('GET', '/notifications'))
    else:
        items = rows(await api.rest('GET', f'/notifications/{quote(api.tenant, safe="")}'))

    assert isinstance(items, list)
    for item in items:
        assert item.get('id')
        assert 'message' in item or 'title' in item


@pytest.mark.asyncio
async def test_cross_tenant_isolation(scenario_api, backend, bootstrap_client, tls_context):
    alpha = scenario_api
    product = await alpha.product()
    await alpha.move('receive', product['sku'], 15, cost=100)

    report_name = 'Alpha Secret Report ' + key()[:8]
    if alpha.gql:
        await alpha.graphql(
            'createReport',
            {
                'name': ('String!', report_name),
                'description': ('String', 'Tenant-scoped report'),
                'type': ('String!', 'STOCK'),
                'filters': ('String', '{}'),
                'grouping': ('String', '{}'),
            },
            'id name',
            mutation=True,
        )
    else:
        payload = {'name': report_name, 'description': 'Tenant-scoped report', 'type': 'STOCK', 'filters': {}}
        if alpha.python:
            payload['mutationId'] = key()
        else:
            payload['grouping'] = {}
        await alpha.rest('POST', '/reports', payload)

    webhook = await alpha.webhook(
        'create',
        payload={
            'targetUrl': 'https://conformance.invalid/alpha-' + key()[:8],
            'secret': 'alpha-secret-' + key()[:8],
            'eventTypes': ['StockReceived'],
        },
    )

    try:
        # Bootstrap an independent second tenant on the same backend
        bootstrap_client.cookies.clear()
        beta_identity = bootstrap(bootstrap_client, backend, alpha.url, uuid.uuid4().hex, True)
        assert beta_identity.tenant_id != alpha.tenant

        async with httpx.AsyncClient(
            base_url=origin(alpha.url),
            timeout=10,
            follow_redirects=False,
            verify=tls_context,
            headers={'Authorization': 'Bearer ' + beta_identity.token},
        ) as beta_client:
            beta = API(backend, beta_client, alpha.url, beta_identity)

            # 1. Beta must not see Alpha's saved report
            if beta.gql:
                beta_reports = rows(await beta.graphql('reports', selection='id name'))
            else:
                beta_reports = rows(await beta.rest('GET', '/reports'), 'reports')
            assert not any(r.get('name') == report_name for r in beta_reports), (
                f'Cross-tenant report leak detected: {beta_reports}'
            )

            # 2. Beta must not see Alpha's webhook subscription
            beta_webhooks = rows(await beta.webhook('list'))
            assert not any(w.get('id') == webhook['id'] for w in beta_webhooks), (
                f'Cross-tenant webhook leak detected: {beta_webhooks}'
            )

            # 3. Beta must not see Alpha's admin user ID (both tenants share the default bootstrap email)
            alpha_actor_id = await alpha.actor_id()
            beta_users = await beta.users()
            assert not any(u.get('id') == alpha_actor_id for u in beta_users), (
                f'Cross-tenant user leak detected: {beta_users}'
            )

            # 4. Beta must not see Alpha's compliance ledger entries
            beta_ledger = rows(await beta.compliance('ledger'))
            assert not any(product['sku'] in str(e.get('payload', '')) for e in beta_ledger), (
                f'Cross-tenant compliance ledger leak detected for {product["sku"]}'
            )
    finally:
        await alpha.webhook('delete', webhook['id'])
