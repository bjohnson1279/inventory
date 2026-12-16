"""Cross-backend black-box conformance tests for Roadmap 13.1 (Reporting & Exports) & 12.2 (Approval Workflows)."""
import json
import pytest
from api import key, rows


async def _create_report(api, name, description='Conformance report', report_type='STOCK'):
    if api.gql:
        created = await api.graphql(
            'createReport',
            {
                'name': ('String!', name),
                'description': ('String', description),
                'type': ('String!', report_type),
                'filters': ('String', '{}'),
                'grouping': ('String', '{}'),
            },
            'id name type',
            mutation=True,
        )
        return created['id']

    payload = {
        'name': name,
        'description': description,
        'type': report_type,
        'filters': {},
    }
    if not api.python:
        payload['grouping'] = {}
    else:
        payload['mutationId'] = key()
    created = await api.rest('POST', '/reports', payload)
    report = created.get('report') if isinstance(created, dict) else None
    if isinstance(report, dict) and report.get('id'):
        return report['id']
    return created['id']


async def _list_reports(api):
    if api.gql:
        return rows(await api.graphql('reports', selection='id name type'))
    return rows(await api.rest('GET', '/reports'), 'reports')


@pytest.mark.asyncio
async def test_report_definition_crud_and_persistence(scenario_api):
    api = scenario_api
    name = 'Conformance Stock Report ' + key()[:8]
    report_id = await _create_report(api, name)
    assert report_id, 'Creating a report definition must return a persisted identifier'

    listed = await _list_reports(api)
    matching = [r for r in listed if r.get('id') == report_id]
    assert len(matching) == 1, 'Created report definition must survive a subsequent tenant-scoped read'
    assert matching[0]['name'] == name


@pytest.mark.asyncio
async def test_report_schedule_and_async_execution(scenario_api):
    api = scenario_api
    name = 'Scheduled Export ' + key()[:8]
    report_id = await _create_report(api, name)

    if api.gql:
        schedule = await api.graphql(
            'scheduleReport',
            {
                'id': ('ID!', report_id),
                'cronExpression': ('String!', '0 9 * * *'),
                'deliveryMethod': ('String', 'INTERNAL'),
            },
            'id reportDefinitionId cronExpression deliveryMethod',
            mutation=True,
        )
        assert schedule['id'] and schedule['reportDefinitionId'] == report_id
        assert schedule['cronExpression'] == '0 9 * * *'

        execution = await api.graphql(
            'executeReport',
            {'id': ('ID!', report_id), 'format': ('String', 'csv')},
            'id reportDefinitionId status format',
            mutation=True,
        )
        assert execution['id'] and execution['reportDefinitionId'] == report_id
        assert execution['status'].upper() in ('PENDING', 'QUEUED', 'PROCESSING', 'COMPLETED')
    else:
        sched_payload = {'cronExpression': '0 9 * * *', 'deliveryMethod': 'INTERNAL'}
        exec_payload = {'format': 'csv'}
        if api.python:
            sched_payload['mutationId'] = key()
            exec_payload['mutationId'] = key()

        sched = await api.rest('POST', f'/reports/{report_id}/schedule', sched_payload)
        sched_obj = sched.get('schedule') if isinstance(sched, dict) else None
        sched_id = (
            sched_obj.get('id') if isinstance(sched_obj, dict) else None
        ) or sched.get('schedule_id') or sched.get('id')
        assert sched_id, 'Scheduling a report must return a persisted schedule identifier'

        executed = await api.rest('POST', f'/reports/{report_id}/execute', exec_payload)
        exec_obj = executed.get('execution') if isinstance(executed, dict) else None
        exec_id = executed.get('executionId') or (exec_obj.get('id') if isinstance(exec_obj, dict) else None)
        assert exec_id, 'Executing a report must return a queued execution identifier'


@pytest.mark.asyncio
async def test_approval_workflow_definition_and_registration(scenario_api):
    api = scenario_api
    trigger = 'conformance.po.' + key()[:8]
    name = 'Conformance Approval ' + key()[:8]
    config = {
        'thresholds': [{'field': 'totalValueCents', 'operator': '>=', 'value': 100000}],
        'steps': [{'approverRoles': ['MANAGER'], 'requiredCount': 1, 'timeoutHours': 24}],
    }

    if api.gql:
        created = await api.graphql(
            'createApprovalWorkflow',
            {
                'tenantId': ('ID!', api.tenant),
                'name': ('String!', name),
                'triggerEvent': ('String!', trigger),
                'config': ('String!', json.dumps(config)),
            },
            mutation=True,
        )
        assert created is True
        listed = rows(await api.graphql('approvalWorkflows', {'tenantId': ('ID', api.tenant)}))
        matching = [w for w in listed if w.get('triggerEvent') == trigger or w.get('trigger_event') == trigger]
        assert len(matching) == 1
    elif api.python:
        template = await api.rest(
            'POST',
            '/workflows/templates',
            {'eventName': trigger, 'requiredRoles': ['MANAGER']},
        )
        assert template['eventName'] == trigger
        started = await api.rest(
            'POST',
            '/workflows/start',
            {'eventName': trigger, 'payload': {'totalValueCents': 250000}},
        )
        exec_id = started.get('executionId') or started.get('id')
        assert exec_id
        loaded = await api.rest('GET', f'/workflows/{exec_id}')
        assert (loaded.get('executionId') or loaded.get('id')) == exec_id
        assert str(loaded.get('status', '')).upper() in ('PENDING', 'IN_PROGRESS')
    else:
        await api.rest(
            'POST',
            '/approvals/workflows',
            {'name': name, 'triggerEvent': trigger, 'config': config},
        )
        listed = rows(await api.rest('GET', '/approvals/workflows'), 'data' if api.php else None)
        matching = [w for w in listed if w.get('triggerEvent') == trigger or w.get('trigger_event') == trigger]
        assert len(matching) == 1
