"""Keep required check names, coverage commands, and protected merge paths aligned."""
from pathlib import Path
import yaml
from scripts.manage_ci_protection import CHECKS, policy

ROOT = Path(__file__).resolve().parents[2]


def workflow(path):
    return yaml.load((ROOT / path).read_text(encoding='utf-8'), Loader=yaml.BaseLoader)


def job_names(data):
    names = set()
    for identifier, job in data['jobs'].items():
        name = job.get('name', identifier)
        matrix = job.get('strategy', {}).get('matrix', {})
        if 'backend' in matrix:
            names.update(f'{name} ({backend})' for backend in matrix['backend'])
        else:
            names.add(name)
    return names


def test_required_checks_exist_in_unfiltered_pull_request_workflows():
    for repo, required in CHECKS.items():
        directory = ROOT if repo == 'inventory' else ROOT / repo
        available = set()
        for path in (directory / '.github/workflows').glob('*.yml'):
            data = yaml.load(path.read_text(encoding='utf-8'), Loader=yaml.BaseLoader)
            pull_request = data['on'].get('pull_request')
            if isinstance(pull_request, dict) and not any(key in pull_request for key in ('paths', 'paths-ignore')):
                available.update(job_names(data))
        assert set(required) <= available, (repo, set(required) - available)


def test_policy_preserves_existing_approvals_and_does_not_allow_admin_bypass():
    existing = [{'enforcement': 'active', 'conditions': {'ref_name': {'include': ['~DEFAULT_BRANCH']}},
                 'rules': [{'type': 'pull_request', 'parameters': {'required_approving_review_count': 2}}]}]
    proposed = policy('python-ddd-inventory', existing, 'master')
    assert proposed['bypass_actors'] == []
    assert next(rule for rule in proposed['rules'] if rule['type'] == 'pull_request')['parameters']['required_approving_review_count'] == 2
    assert proposed['rules'][-1]['parameters']['strict_required_status_checks_policy']
    assert all(check['integration_id'] == 15368 for check in proposed['rules'][-1]['parameters']['required_status_checks'])


def test_database_contracts_run_with_real_service_urls_and_block_conformance():
    jobs = workflow('.github/workflows/conformance.yml')['jobs']
    database = jobs['database-contracts']
    assert database['services']['postgres']
    assert database['env']['CANONICAL_SCHEMA_TEST_DATABASE_URL']
    assert database['env']['CONFORMANCE_LEDGER_DATABASE_URL']
    commands = '\n'.join(step.get('run', '') for step in database['steps'])
    assert 'test_shared_ledger_compat.py' in commands
    assert 'test_canonical_schema.py' in commands and 'test_canonical_import.py' in commands
    assert 'database-contracts' in jobs['conformance-tests']['needs']


def test_schema_lint_checks_committed_specs_without_regenerating_them():
    jobs = workflow('.github/workflows/conformance.yml')['jobs']
    lint = jobs['lint-schemas']
    assert lint['name'] == 'Lint Schemas'
    assert 'lint-schemas' in jobs['conformance-tests']['needs']

    steps = lint['steps']
    assert steps[0]['uses'].startswith('actions/checkout@')
    # The lint reads every backend's committed spec, so all submodules are fetched.
    assert steps[1]['uses'] == './.github/actions/fetch-submodules'
    assert not steps[1].get('with', {}).get('paths')
    commands = [step['run'] for step in steps if 'run' in step]
    assert 'python scripts/lint_schema_drift.py' in commands
    assert all('generate_openapi.py' not in command for command in commands)


def test_bot_workflows_queue_merges_and_do_not_swallow_security_failures():
    for repo in CHECKS:
        path = ROOT if repo == 'inventory' else ROOT / repo
        text = (path / '.github/workflows/bot-guard.yml').read_text(encoding='utf-8')
        merge = next(line for line in text.splitlines() if line.strip().startswith('gh pr merge'))
        assert '--auto' in merge and '||' not in merge
        for line in text.splitlines():
            if any(command in line for command in ('npm audit --audit-level', 'composer audit', 'bundle-audit check --update')):
                assert '|| true' not in line


def test_submodule_updates_use_pull_requests_and_explicitly_start_ci():
    text = (ROOT / '.github/workflows/submodule-sync.yml').read_text(encoding='utf-8')
    assert 'create-pull-request@' in text and 'git push origin main' not in text
    assert 'gh workflow run conformance.yml' in text
    assert 'workflow_dispatch' in workflow('.github/workflows/conformance.yml')['on']
    assert 'gh workflow run canonical-schema.yml' in text
    assert 'workflow_dispatch' in workflow('.github/workflows/canonical-schema.yml')['on']


def test_submodule_updates_push_with_a_token_that_starts_ci_without_approval():
    """Runs started by github-actions[bot] on a PR wait for manual approval, so the
    PR is pushed with the automation token and only falls back to GITHUB_TOKEN."""
    job = workflow('.github/workflows/submodule-sync.yml')['jobs']['sync-submodules']
    proposal = next(step for step in job['steps'] if step.get('id') == 'proposal')
    assert proposal['with']['token'] == '${{ secrets.DEPENDABOT_AUTOMATION_TOKEN || github.token }}'
    # Dispatching as well as pushing with the token would run the same checks twice.
    dispatch = next(step for step in job['steps'] if 'gh workflow run' in step.get('run', ''))
    assert "env.HAS_AUTOMATION_TOKEN != 'true'" in dispatch['if']


def test_submodule_updates_queue_the_merge_behind_required_checks():
    steps = workflow('.github/workflows/submodule-sync.yml')['jobs']['sync-submodules']['steps']
    merge = next(step for step in steps if 'gh pr merge' in step.get('run', ''))
    assert '--auto' in merge['run'] and '--admin' not in merge['run'] and '||' not in merge['run']
    assert merge['if'] == "steps.proposal.outputs.pull-request-operation == 'created'"


def test_pull_request_workflows_fetch_submodules_with_retry():
    """actions/checkout fetches submodules once with no retry; one slow GitHub
    answer then fails the whole run. PR workflows use the retrying action."""
    for name in ('conformance.yml', 'canonical-schema.yml', 'mcp-governance-gateway.yml'):
        for job in workflow(f'.github/workflows/{name}')['jobs'].values():
            for step in job['steps']:
                if step.get('uses', '').startswith('actions/checkout@'):
                    assert 'submodules' not in step.get('with', {}), (name, job.get('name'))
    action = yaml.load((ROOT / '.github/actions/fetch-submodules/action.yml').read_text(encoding='utf-8'), Loader=yaml.BaseLoader)
    script = action['runs']['steps'][0]['run']
    assert 'FETCH_ATTEMPTS' in script and '--depth 1' in script
