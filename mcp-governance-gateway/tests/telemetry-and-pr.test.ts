import { InMemorySpanExporter } from '@opentelemetry/sdk-trace-base';
import { afterEach, describe, expect, it } from 'vitest';
import { PlanStore } from '../src/governance/planStore.js';
import { ToolRegistry } from '../src/mcp/registry.js';
import { generatePrExplainabilitySummary, tableCode } from '../src/reporting/prSummary.js';
import { initTelemetry, type TelemetryHandle } from '../src/telemetry/otel.js';

describe('OpenTelemetry Observability & PR Explainability', () => {
  let handle: TelemetryHandle | null = null;

  afterEach(async () => {
    if (handle) {
      await handle.shutdown();
      handle = null;
    }
  });

  it('emits mcp.tool.call and mcp.policy.evaluate spans for allowed and RING_2_BLOCKED calls', async () => {
    const exporter = new InMemorySpanExporter();
    handle = initTelemetry({ exporter });

    const registry = new ToolRegistry({
      adapters: {
        inspectCiFailures: async () => ({ repo: 'bjohnson1279/inventory', failedJobs: [] }),
      },
    });

    const okRes = await registry.execute('inspect_ci_failures', { repo: 'inventory' });
    expect(okRes.ok).toBe(true);

    const blockedRes = await registry.execute('propose_patch_plan', {
      title: 'Bypass lint',
      rationale: 'Adds eslint-disable to pass CI.',
      targetFiles: ['js-ddd-inventory/src/app.ts'],
      unifiedDiff: '+/* eslint-disable */\n',
    });
    expect(blockedRes.ok).toBe(false);

    const spans = exporter.getFinishedSpans();
    const names = spans.map((s) => s.name);
    expect(names).toContain('mcp.tool.call');
    expect(names).toContain('mcp.policy.evaluate');

    const blockedPolicySpan = spans.find(
      (s) => s.name === 'mcp.policy.evaluate' && s.attributes['policy.ring'] === 'RING_2_BLOCKED',
    );
    expect(blockedPolicySpan).toBeDefined();
    expect(blockedPolicySpan?.attributes['policy.allowed']).toBe(false);
    expect(String(blockedPolicySpan?.attributes['policy.rule_ids'])).toContain('NO_ESLINT_DISABLE');
  });

  it('generates deterministic PR/ADR explainability Markdown with bounded contexts and exact CLI commands', () => {
    const store = new PlanStore();
    const plan = store.register({
      title: 'Align canonical PG16 stock reservation DTO',
      rationale: 'Fixes cross-backend schema drift detected in Conformance Suite run #99001.',
      targetFiles: [
        'js-ddd-inventory/src/domain/InventoryItem.ts',
        'python-ddd-inventory/src/domain/inventory_item.py',
        'database/canonical/0004_ledger.sql',
      ],
      unifiedDiff: '+quantity: Number(qty)\n',
    });

    const md = generatePrExplainabilitySummary({
      traceId: 'tr_otel_1234',
      plan,
      linkedCiRunId: 99001,
      verifications: [
        {
          target: 'canonical-cross-backend',
          passed: true,
          exitCode: 0,
          durationMs: 4210,
          postgresSidecar: true,
          exactCommand: 'python3 -m pytest tests/harness/test_canonical_shared_storage.py -v --tb=short',
          junit: {
            tests: 12,
            passed: 12,
            failures: 0,
            errors: 0,
            skipped: 0,
            durationSec: 4.1,
            failedCases: [],
          },
        },
      ],
    });

    expect(md).toContain('Automated Governance & Verification Summary');
    expect(md).toContain('js-ddd-inventory (Express TS)');
    expect(md).toContain('python-ddd-inventory (Python FastAPI)');
    expect(md).toContain('database (Canonical PG16 Schema)');
    expect(md).toContain('#99001');
    expect(md).toContain('python3 -m pytest tests/harness/test_canonical_shared_storage.py');
    expect(md).toContain('12/12 (0 fail, 0 skip)');
    expect(md).toContain(plan.planId);
    expect(md).toContain('tr_otel_1234');
  });

  it('escapes table-cell code spans so commands cannot break the verification table', () => {
    // Backslash before pipe: the backslash is escaped first, so the pipe stays escaped.
    expect(tableCode('grep a\\|b')).toBe('`grep a\\\\\\|b`');
    expect(tableCode('a | b')).toBe('`a \\| b`');
    expect(tableCode('echo `x`')).toBe('`` echo `x` ``');
    expect(tableCode('line1\nline2')).toBe('`line1 line2`');
    // No unescaped pipe survives: every | is preceded by an odd number of backslashes.
    const cell = tableCode('x\\\\|y\\|z|w');
    for (const m of cell.matchAll(/(\\*)\|/g)) {
      expect(m[1].length % 2).toBe(1);
    }
  });
});
