import { describe, expect, it } from 'vitest';
import { evaluatePolicy } from '../src/governance/policy.js';
import {
  inspectCiFailuresSchema,
  proposePatchPlanSchema,
  readRepoFileSchema,
  runConformanceSuiteSchema,
} from '../src/schemas/tools.js';

describe('Zod tool schemas', () => {
  it('accepts valid inspect_ci_failures input and applies defaults', () => {
    const parsed = inspectCiFailuresSchema.parse({});
    expect(parsed.repo).toBe('inventory');
    expect(parsed.includeDependabot).toBe(false);
  });

  it('rejects non-allowlisted repositories in inspect_ci_failures', () => {
    const res = inspectCiFailuresSchema.safeParse({ repo: 'arbitrary-external-repo' });
    expect(res.success).toBe(false);
  });

  it('rejects path traversal and absolute paths in read_repo_file', () => {
    expect(readRepoFileSchema.safeParse({ path: '../.env' }).success).toBe(false);
    expect(readRepoFileSchema.safeParse({ path: '/etc/passwd' }).success).toBe(false);
    expect(readRepoFileSchema.safeParse({ path: 'C:\\Windows\\win.ini' }).success).toBe(false);
    expect(readRepoFileSchema.safeParse({ path: 'scripts/lint_schema_drift.py', startLine: 10, endLine: 5 }).success).toBe(false);
    expect(readRepoFileSchema.safeParse({ path: 'scripts/lint_schema_drift.py', startLine: 1, endLine: 50 }).success).toBe(true);
  });

  it('enforces allowlisted conformance targets and planId format in run_conformance_suite', () => {
    expect(
      runConformanceSuiteSchema.safeParse({
        planId: 'plan_12345678-1234-1234-1234-1234567890ab',
        target: 'canonical-cross-backend',
      }).success,
    ).toBe(true);

    expect(
      runConformanceSuiteSchema.safeParse({
        planId: 'plan_12345678-1234-1234-1234-1234567890ab',
        target: 'rm -rf /',
      }).success,
    ).toBe(false);

    expect(
      runConformanceSuiteSchema.safeParse({
        planId: 'invalid-plan-id',
        target: 'lint-schemas',
      }).success,
    ).toBe(false);
  });

  it('validates propose_patch_plan fields', () => {
    const valid = proposePatchPlanSchema.safeParse({
      title: 'Fix schema drift in canonical OpenAPI spec',
      rationale: 'Aligns inventory REST response DTO with canonical PostgreSQL 16 schema.',
      targetFiles: ['scripts/lint_schema_drift.py'],
      unifiedDiff: '--- a/scripts/lint_schema_drift.py\n+++ b/scripts/lint_schema_drift.py\n@@ -1 +1 @@\n-old\n+new\n',
    });
    expect(valid.success).toBe(true);
  });
});

describe('Capability-ring policy engine', () => {
  it('assigns RING_0_READ_ONLY to safe read operations', () => {
    const decision = evaluatePolicy('read_repo_file', {
      path: 'tests/harness/test_canonical_shared_storage.py',
    });
    expect(decision.allowed).toBe(true);
    expect(decision.ring).toBe('RING_0_READ_ONLY');
    expect(decision.violations).toHaveLength(0);
  });

  it('assigns RING_1_SANDBOX_MUTATION to compliant patch plans', () => {
    const decision = evaluatePolicy('propose_patch_plan', {
      title: 'Fix ledger compatibility test',
      rationale: 'Updates query column mapping to match canonical PG16 schema.',
      targetFiles: ['tests/database/test_shared_ledger_compat.py'],
      unifiedDiff: '+const amount = Number(row.amount_cents);\n',
    });
    expect(decision.allowed).toBe(true);
    expect(decision.ring).toBe('RING_1_SANDBOX_MUTATION');
  });

  it('blocks @ts-ignore and eslint-disable in proposed patches (RING_2_BLOCKED)', () => {
    const tsIgnore = evaluatePolicy('propose_patch_plan', {
      title: 'Quick fix',
      rationale: 'Silences compiler error in resolver.',
      targetFiles: ['gql-ddd-inventory/src/index.ts'],
      unifiedDiff: '+// @ts-ignore\n+const x: any = broken;\n',
    });
    expect(tsIgnore.allowed).toBe(false);
    expect(tsIgnore.ring).toBe('RING_2_BLOCKED');
    expect(tsIgnore.violations.some((v) => v.ruleId === 'NO_TS_IGNORE')).toBe(true);

    const eslintDisable = evaluatePolicy('propose_patch_plan', {
      title: 'Disable lint',
      rationale: 'Bypasses lint check.',
      targetFiles: ['js-ddd-inventory/src/app.ts'],
      unifiedDiff: '+/* eslint-disable no-unused-vars */\n',
    });
    expect(eslintDisable.allowed).toBe(false);
    expect(eslintDisable.ring).toBe('RING_2_BLOCKED');
    expect(eslintDisable.violations.some((v) => v.ruleId === 'NO_ESLINT_DISABLE')).toBe(true);
  });

  it('blocks skipped tests, wildcard IAM policies, and destructive shell flags (RING_2_BLOCKED)', () => {
    const skipped = evaluatePolicy('propose_patch_plan', {
      title: 'Skip flaky test',
      rationale: 'Skips failing conformance test.',
      targetFiles: ['js-ddd-inventory/tests/order.test.ts'],
      unifiedDiff: '+it.skip("creates order", () => {});\n',
    });
    expect(skipped.allowed).toBe(false);
    expect(skipped.violations.some((v) => v.ruleId === 'NO_SKIPPED_TESTS')).toBe(true);

    const iam = evaluatePolicy('propose_patch_plan', {
      title: 'Add IAM policy',
      rationale: 'Grants broad access for deployment.',
      targetFiles: ['infra/policy.json'],
      unifiedDiff: '+{ "Effect": "Allow", "Action": "*", "Resource": "*" }\n',
    });
    expect(iam.allowed).toBe(false);
    expect(iam.violations.some((v) => v.ruleId === 'NO_WILDCARD_IAM')).toBe(true);

    const shell = evaluatePolicy('propose_patch_plan', {
      title: 'Cleanup script',
      rationale: 'Removes build artifacts and forces push.',
      targetFiles: ['scripts/clean.sh'],
      unifiedDiff: '+rm -rf /tmp/build && git push origin main --force --no-verify\n',
    });
    expect(shell.allowed).toBe(false);
    expect(shell.violations.some((v) => v.ruleId === 'NO_DESTRUCTIVE_SHELL')).toBe(true);
  });

  it('blocks sensitive credential file reads and mutations (RING_2_BLOCKED)', () => {
    const envRead = evaluatePolicy('read_repo_file', { path: '.env' });
    expect(envRead.allowed).toBe(false);
    expect(envRead.ring).toBe('RING_2_BLOCKED');
    expect(envRead.violations.some((v) => v.ruleId === 'NO_SENSITIVE_FILE_ACCESS')).toBe(true);
  });
});
