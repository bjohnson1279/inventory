import type { ConformanceTarget } from '../schemas/tools.js';

export interface SandboxTargetSpec {
  target: ConformanceTarget;
  description: string;
  requiresPostgres: boolean;
  postgresDb: 'inventory_db' | 'schema_test';
  postgresUser: 'inventory_user' | 'schema_test';
  postgresPassword: 'inventory_password' | 'schema_test';
  timeoutMs: number;
  memoryLimit: string;
  cpuLimit: string;
  pidsLimit: number;
  junitArtifactPath?: string;
  /** Exact command executed inside the sandbox container (no user interpolation). */
  command: readonly string[];
  /** Optional extra command appended when includeBrowserE2E is true. */
  browserE2eCommand?: readonly string[];
}

export const SANDBOX_TARGETS: Record<ConformanceTarget, SandboxTargetSpec> = {
  'lint-schemas': {
    target: 'lint-schemas',
    description: 'Scan for merge conflict markers and run scripts/lint_schema_drift.py',
    requiresPostgres: false,
    postgresDb: 'schema_test',
    postgresUser: 'schema_test',
    postgresPassword: 'schema_test',
    timeoutMs: 120_000,
    memoryLimit: '1g',
    cpuLimit: '1',
    pidsLimit: 128,
    command: [
      'bash',
      '-euo',
      'pipefail',
      '-c',
      "if git grep -n -I -E '^(<{7}|={7}|>{7}|\\|{7})([[:space:]]|$)'; then echo 'Merge conflict markers detected'; exit 1; fi && python3 scripts/lint_schema_drift.py",
    ],
  },
  'conformance-self-tests': {
    target: 'conformance-self-tests',
    description: 'Run conformance harness self-tests (pytest tests/harness)',
    requiresPostgres: false,
    postgresDb: 'schema_test',
    postgresUser: 'schema_test',
    postgresPassword: 'schema_test',
    timeoutMs: 180_000,
    memoryLimit: '1g',
    cpuLimit: '2',
    pidsLimit: 256,
    junitArtifactPath: '/artifacts/junit.xml',
    command: [
      'python3',
      '-m',
      'pytest',
      'tests/harness',
      '--ignore=tests/harness/test_canonical_schema.py',
      '--ignore=tests/harness/test_canonical_import.py',
      '-q',
      '--tb=short',
      '--junitxml=/artifacts/junit.xml',
    ],
  },
  'database-contracts': {
    target: 'database-contracts',
    description: 'Verify canonical PG16 schema, import, and shared ledger compatibility',
    requiresPostgres: true,
    postgresDb: 'schema_test',
    postgresUser: 'schema_test',
    postgresPassword: 'schema_test',
    timeoutMs: 300_000,
    memoryLimit: '2g',
    cpuLimit: '2',
    pidsLimit: 256,
    junitArtifactPath: '/artifacts/junit.xml',
    command: [
      'python3',
      '-m',
      'pytest',
      'tests/harness/test_canonical_schema.py',
      'tests/harness/test_canonical_import.py',
      'tests/database/test_shared_ledger_compat.py',
      '-q',
      '--tb=short',
      '--junitxml=/artifacts/junit.xml',
    ],
  },
  'unit-tests-js': {
    target: 'unit-tests-js',
    description: 'Run js-ddd-inventory Prisma push + Jest unit tests',
    requiresPostgres: true,
    postgresDb: 'inventory_db',
    postgresUser: 'inventory_user',
    postgresPassword: 'inventory_password',
    timeoutMs: 300_000,
    memoryLimit: '2g',
    cpuLimit: '2',
    pidsLimit: 256,
    command: [
      'bash',
      '-euo',
      'pipefail',
      '-c',
      'cd js-ddd-inventory && npx prisma generate && npx prisma db push --accept-data-loss && npm test',
    ],
  },
  'unit-tests-gql': {
    target: 'unit-tests-gql',
    description: 'Run gql-ddd-inventory Prisma push + Jest unit tests',
    requiresPostgres: true,
    postgresDb: 'inventory_db',
    postgresUser: 'inventory_user',
    postgresPassword: 'inventory_password',
    timeoutMs: 300_000,
    memoryLimit: '2g',
    cpuLimit: '2',
    pidsLimit: 256,
    command: [
      'bash',
      '-euo',
      'pipefail',
      '-c',
      'cd gql-ddd-inventory && npx prisma generate && npx prisma db push --accept-data-loss && npm test',
    ],
  },
  'unit-tests-php': {
    target: 'unit-tests-php',
    description: 'Run php-ddd-inventory PHPUnit test suite',
    requiresPostgres: false,
    postgresDb: 'inventory_db',
    postgresUser: 'inventory_user',
    postgresPassword: 'inventory_password',
    timeoutMs: 240_000,
    memoryLimit: '2g',
    cpuLimit: '2',
    pidsLimit: 256,
    junitArtifactPath: '/artifacts/junit.xml',
    command: [
      'bash',
      '-euo',
      'pipefail',
      '-c',
      'cd php-ddd-inventory && vendor/bin/phpunit --log-junit /artifacts/junit.xml',
    ],
  },
  'unit-tests-python': {
    target: 'unit-tests-python',
    description: 'Run python-ddd-inventory pytest unit suite',
    requiresPostgres: true,
    postgresDb: 'inventory_db',
    postgresUser: 'inventory_user',
    postgresPassword: 'inventory_password',
    timeoutMs: 240_000,
    memoryLimit: '2g',
    cpuLimit: '2',
    pidsLimit: 256,
    junitArtifactPath: '/artifacts/junit.xml',
    command: [
      'bash',
      '-euo',
      'pipefail',
      '-c',
      'cd python-ddd-inventory && python3 -m pytest tests --junitxml=/artifacts/junit.xml',
    ],
  },
  'canonical-cross-backend': {
    target: 'canonical-cross-backend',
    description: 'Run 4-backend canonical PG16 shared-storage & HTTP conformance (plus optional Playwright E2E)',
    requiresPostgres: true,
    postgresDb: 'schema_test',
    postgresUser: 'schema_test',
    postgresPassword: 'schema_test',
    timeoutMs: 600_000,
    memoryLimit: '4g',
    cpuLimit: '2',
    pidsLimit: 512,
    junitArtifactPath: '/artifacts/junit.xml',
    command: [
      'python3',
      '-m',
      'pytest',
      'tests/harness/test_canonical_shared_storage.py',
      '-v',
      '--tb=short',
      '--junitxml=/artifacts/junit.xml',
    ],
    browserE2eCommand: ['python3', 'scripts/run_canonical_browser_e2e.py'],
  },
};
