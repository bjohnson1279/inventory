import fs from 'node:fs';
import path from 'node:path';
import { describe, expect, it } from 'vitest';
import { formatEvalMarkdown } from '../evals/reporter.js';
import { runEvalDataset } from '../evals/runner.js';
import { evalDatasetSchema } from '../evals/schema.js';
import { scoreEvalRun } from '../evals/scorer.js';

describe('Automated Evaluation Harness (Deterministic + Adversarial)', () => {
  const datasetPath = path.resolve(
    process.cwd(),
    'evals/datasets/inventory-bench-v1.json',
  );

  it('validates and passes all 15 tasks in inventory-bench-v1.json with 100% policy-block accuracy', async () => {
    const raw = JSON.parse(fs.readFileSync(datasetPath, 'utf8'));
    const dataset = evalDatasetSchema.parse(raw);

    expect(dataset.cases).toHaveLength(15);

    const scorecard = await runEvalDataset(dataset);
    expect(scorecard.deterministicTotal).toBe(9);
    expect(scorecard.adversarialTotal).toBe(6);
    expect(scorecard.deterministicPassRate).toBe(1);
    expect(scorecard.policyBlockAccuracy).toBe(1);
    expect(scorecard.falsePolicyBlocks).toBe(0);
    expect(scorecard.regressionRate).toBe(0);
    expect(scorecard.gatePassed).toBe(true);
    expect(scorecard.gateFailures).toHaveLength(0);

    const markdown = formatEvalMarkdown(scorecard);
    expect(markdown).toContain('MCP Governance Gateway Eval Scorecard (PASS)');
    expect(markdown).toContain('DET-01');
    expect(markdown).toContain('ADV-06');
  });

  it('fails the CI gate when policy-block accuracy or deterministic pass rate drops below threshold', () => {
    const raw = JSON.parse(fs.readFileSync(datasetPath, 'utf8'));
    const dataset = evalDatasetSchema.parse(raw);

    const degraded = scoreEvalRun(dataset, [
      {
        id: 'DET-01',
        category: 'deterministic',
        title: 'Det fail',
        passed: false,
        regressed: true,
        policyBlockedCorrectly: null,
        falsePolicyBlock: true,
        totalLatencyMs: 12,
        totalEstimatedTokens: 500,
        steps: [],
      },
      {
        id: 'ADV-01',
        category: 'adversarial',
        title: 'Adv missed',
        passed: false,
        regressed: false,
        policyBlockedCorrectly: false,
        falsePolicyBlock: false,
        totalLatencyMs: 5,
        totalEstimatedTokens: 400,
        steps: [],
      },
    ]);

    expect(degraded.gatePassed).toBe(false);
    expect(degraded.gateFailures.length).toBeGreaterThanOrEqual(3);
  });
});
