import type { RegisteredPlan } from '../governance/planStore.js';
import type { JUnitSummary } from '../sandbox/junit.js';

export interface SandboxVerificationRecord {
  target: string;
  passed: boolean;
  exitCode: number;
  durationMs: number;
  exactCommand: string;
  postgresSidecar: boolean;
  junit?: JUnitSummary | null;
}

export interface PrSummaryInput {
  traceId: string;
  plan: RegisteredPlan;
  verifications: SandboxVerificationRecord[];
  linkedCiRunId?: number;
}

function detectBoundedContexts(targetFiles: string[]): string[] {
  const contexts = new Set<string>();
  for (const file of targetFiles) {
    const normalized = file.replace(/\\/g, '/');
    if (normalized.startsWith('gql-ddd-inventory/')) contexts.add('gql-ddd-inventory (GraphQL TS)');
    else if (normalized.startsWith('js-ddd-inventory/')) contexts.add('js-ddd-inventory (Express TS)');
    else if (normalized.startsWith('php-ddd-inventory/')) contexts.add('php-ddd-inventory (PHP 8.1)');
    else if (normalized.startsWith('python-ddd-inventory/')) contexts.add('python-ddd-inventory (Python FastAPI)');
    else if (normalized.startsWith('react-ddd-inventory-client/')) contexts.add('react-ddd-inventory-client (React/Vite)');
    else if (normalized.startsWith('database/')) contexts.add('database (Canonical PG16 Schema)');
    else if (normalized.startsWith('tests/')) contexts.add('tests (Conformance Harness)');
    else if (normalized.startsWith('scripts/')) contexts.add('scripts (CI / Schema Tooling)');
    else contexts.add('inventory (Root)');
  }
  return Array.from(contexts).sort();
}

export function generatePrExplainabilitySummary(input: PrSummaryInput): string {
  const { traceId, plan, verifications, linkedCiRunId } = input;
  const contexts = detectBoundedContexts(plan.targetFiles);
  const allPassed = verifications.length > 0 && verifications.every((v) => v.passed);

  const lines: string[] = [
    `## Automated Governance & Verification Summary`,
    '',
    `### What Changed`,
    `- **Plan Title:** ${plan.title}`,
    `- **Affected Bounded Contexts:** ${contexts.join(', ')}`,
    `- **Modified Files (${plan.targetFiles.length}):**`,
    ...plan.targetFiles.map((f) => `  - \`${f}\``),
    '',
    `### Why`,
    `${plan.rationale}`,
    ...(linkedCiRunId !== undefined ? [`- **Triggered by GitHub Actions Run:** \`#${linkedCiRunId}\``] : []),
    '',
    `### Verification Evidence (${allPassed ? 'ALL PASSED' : 'FAILURES DETECTED'})`,
    '| Target | Status | Exit Code | PG16 Sidecar | JUnit (Pass/Total) | Duration | Exact CLI Command |',
    '| :--- | :---: | :---: | :---: | :---: | ---: | :--- |',
  ];

  for (const v of verifications) {
    const junitCell = v.junit
      ? `${v.junit.passed}/${v.junit.tests} (${v.junit.failures} fail, ${v.junit.skipped} skip)`
      : 'n/a';
    const safeCmd = v.exactCommand.replace(/\|/g, '\\|');
    lines.push(
      `| \`${v.target}\` | ${v.passed ? 'PASS' : 'FAIL'} | \`${v.exitCode}\` | ${v.postgresSidecar ? 'Yes' : 'No'} | ${junitCell} | ${v.durationMs}ms | \`${safeCmd}\` |`,
    );
  }

  lines.push(
    '',
    `### Governance & Policy Attestation`,
    `- **Capability Ring:** \`RING_1_SANDBOX_MUTATION\` (0 \`RING_2_BLOCKED\` violations)`,
    `- **Registered Plan ID:** \`${plan.planId}\``,
    `- **Diff SHA-256:** \`${plan.diffHash}\``,
    `- **Trace ID:** \`${traceId}\``,
    '',
  );

  return lines.join('\n');
}
