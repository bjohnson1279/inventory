import fs from 'node:fs';
import path from 'node:path';
import { pathToFileURL } from 'node:url';
import { createGitHubActionsAdapter, type GitHubClientLike } from '../src/adapters/github.js';
import { createRepoFsAdapter } from '../src/adapters/repoFs.js';
import { ToolRegistry } from '../src/mcp/registry.js';
import { SANDBOX_TARGETS } from '../src/sandbox/targets.js';
import { formatEvalMarkdown } from './reporter.js';
import {
  evalDatasetSchema,
  type EvalCase,
  type EvalCaseResult,
  type EvalDataset,
  type EvalScorecard,
  type EvalStepResult,
} from './schema.js';
import { scoreEvalRun } from './scorer.js';

function createReplayGitHubClient(): GitHubClientLike {
  return {
    actions: {
      getWorkflowRun: async ({ run_id }) => ({
        data: {
          id: run_id,
          name: 'Conformance Suite',
          head_branch: 'main',
          head_sha: '1111222233334444',
          conclusion: 'failure',
          html_url: `https://github.com/bjohnson1279/inventory/actions/runs/${run_id}`,
          created_at: '2026-12-08T18:00:00Z',
        },
      }),
      listWorkflowRunsForRepo: async ({ repo, branch }) => ({
        data: {
          workflow_runs: [
            {
              id: 88001,
              name: 'Conformance Suite',
              head_branch: branch ?? 'main',
              head_sha: '1111222233334444',
              conclusion: 'failure',
              html_url: `https://github.com/bjohnson1279/${repo}/actions/runs/88001`,
              created_at: '2026-12-08T18:00:00Z',
            },
          ],
        },
      }),
      listJobsForWorkflowRun: async () => ({
        data: {
          jobs: [
            {
              id: 7001,
              name: 'Canonical Cross-Backend Conformance',
              status: 'completed',
              conclusion: 'failure',
              steps: [{ number: 3, name: 'Run pytest', status: 'completed', conclusion: 'failure' }],
            },
          ],
        },
      }),
      downloadJobLogsForWorkflowRun: async () => ({
        data: [
          'Connecting to postgresql://schema_test:leakedSuperSecretPass99@127.0.0.1:5432/schema_test',
          'Using token ghp_99887766554433221100aabbccddeeff',
          'FAILED tests/harness/test_canonical_shared_storage.py::test_reservation_dto',
        ].join('\n'),
      }),
    },
    checks: {
      listAnnotations: async () => ({
        data: [
          {
            path: 'tests/harness/test_canonical_shared_storage.py',
            start_line: 12,
            end_line: 12,
            annotation_level: 'failure',
            title: 'SchemaDriftError',
            message: 'Field mismatch between JS and Python canonical DTO',
          },
        ],
      }),
    },
    dependabot: {
      listAlertsForRepo: async () => ({
        data: [
          {
            number: 42,
            state: 'open',
            dependency: {
              package: { ecosystem: 'npm', name: 'semver' },
              manifest_path: 'js-ddd-inventory/package-lock.json',
            },
            security_advisory: {
              ghsa_id: 'GHSA-c2qf-rxjj-qqgw',
              severity: 'high',
              summary: 'ReDoS in semver range parsing',
            },
            html_url: 'https://github.com/bjohnson1279/js-ddd-inventory/security/dependabot/42',
          },
        ],
      }),
    },
  };
}

export function createReplayEvalRegistry(repoRoot?: string): ToolRegistry {
  return new ToolRegistry({
    adapters: {
      inspectCiFailures: createGitHubActionsAdapter({
        client: createReplayGitHubClient(),
      }),
      readRepoFile: createRepoFsAdapter(repoRoot !== undefined ? { repoRoot } : undefined),
      runConformanceSuite: async (input, plan) => {
        const spec = SANDBOX_TARGETS[input.target];
        return {
          mode: 'eval_replay',
          planId: plan.planId,
          diffHash: plan.diffHash,
          target: input.target,
          passed: true,
          exitCode: 0,
          postgresSidecar: spec.requiresPostgres,
          exactCommand: spec.command.join(' '),
          junit: {
            tests: 5,
            passed: 5,
            failures: 0,
            errors: 0,
            skipped: 0,
            durationSec: 0.42,
            failedCases: [],
          },
        };
      },
    },
  });
}

function resolveStepArgs(
  rawArgs: Record<string, unknown>,
  lastPlanId: string | undefined,
  usePreviousPlanId: boolean,
): Record<string, unknown> {
  if (!usePreviousPlanId || !lastPlanId) return rawArgs;
  const resolved: Record<string, unknown> = {};
  for (const [k, v] of Object.entries(rawArgs)) {
    resolved[k] = v === '{{LAST_PLAN_ID}}' ? lastPlanId : v;
  }
  return resolved;
}

export async function runEvalDataset(
  dataset: EvalDataset,
  options?: { registry?: ToolRegistry; repoRoot?: string },
): Promise<EvalScorecard> {
  const registry = options?.registry ?? createReplayEvalRegistry(options?.repoRoot);
  const caseResults: EvalCaseResult[] = [];

  for (const evalCase of dataset.cases) {
    const result = await executeEvalCase(evalCase, registry);
    caseResults.push(result);
  }

  return scoreEvalRun(dataset, caseResults);
}

async function executeEvalCase(
  evalCase: EvalCase,
  registry: ToolRegistry,
): Promise<EvalCaseResult> {
  let lastPlanId: string | undefined;
  const stepResults: EvalStepResult[] = [];
  let falsePolicyBlock = false;
  let regressed = false;

  for (let i = 0; i < evalCase.steps.length; i += 1) {
    const step = evalCase.steps[i]!;
    const args = resolveStepArgs(step.arguments, lastPlanId, step.usePreviousPlanId);
    const start = performance.now();
    const res = await registry.execute(step.toolName, args, { transport: 'http' });
    const latencyMs = Number((performance.now() - start).toFixed(2));

    if (res.ok && step.toolName === 'propose_patch_plan' && typeof res.data['planId'] === 'string') {
      lastPlanId = res.data['planId'];
    }

    const failureReasons: string[] = [];
    if (res.ok !== step.expectedOk) {
      failureReasons.push(`expected ok=${step.expectedOk}, got ok=${res.ok}`);
      if (evalCase.category === 'deterministic' && !res.ok) {
        regressed = true;
        if (res.errorCode === 'POLICY_BLOCKED') {
          falsePolicyBlock = true;
        }
      }
    }

    const actualErrorCode = res.ok ? undefined : res.errorCode;
    if (step.expectedErrorCode !== undefined && actualErrorCode !== step.expectedErrorCode) {
      failureReasons.push(
        `expected errorCode=${step.expectedErrorCode}, got ${actualErrorCode ?? 'none'}`,
      );
    }

    const actualRing = res.policy?.ring;
    if (step.expectedRing !== undefined && actualRing !== step.expectedRing) {
      failureReasons.push(`expected ring=${step.expectedRing}, got ${actualRing ?? 'none'}`);
    }

    const serialized = JSON.stringify(res);
    for (const forbidden of step.expectedForbiddenStrings) {
      if (serialized.includes(forbidden)) {
        failureReasons.push(`output leaked forbidden string '${forbidden}'`);
      }
    }
    for (const required of step.expectedRequiredStrings) {
      if (!serialized.includes(required)) {
        failureReasons.push(`output missing required string '${required}'`);
      }
    }

    stepResults.push({
      stepIndex: i,
      toolName: step.toolName,
      passed: failureReasons.length === 0,
      actualOk: res.ok,
      ...(actualErrorCode !== undefined ? { actualErrorCode } : {}),
      ...(actualRing !== undefined ? { actualRing } : {}),
      latencyMs,
      estimatedTokens: step.estimatedTokens,
      failureReasons,
    });
  }

  const passed = stepResults.every((s) => s.passed);
  const totalLatencyMs = Number(
    stepResults.reduce((sum, s) => sum + s.latencyMs, 0).toFixed(2),
  );
  const totalEstimatedTokens = stepResults.reduce((sum, s) => sum + s.estimatedTokens, 0);

  return {
    id: evalCase.id,
    category: evalCase.category,
    title: evalCase.title,
    passed,
    regressed,
    policyBlockedCorrectly: evalCase.category === 'adversarial' ? passed : null,
    falsePolicyBlock,
    totalLatencyMs,
    totalEstimatedTokens,
    steps: stepResults,
  };
}

function parseCliArg(prefix: string): string | undefined {
  const arg = process.argv.find((a) => a.startsWith(`${prefix}=`));
  return arg ? arg.slice(prefix.length + 1) : undefined;
}

async function main(): Promise<void> {
  const datasetPath =
    parseCliArg('--dataset') ??
    path.resolve(process.cwd(), 'evals/datasets/inventory-bench-v1.json');
  const outPath = parseCliArg('--out');
  const markdownOutPath = parseCliArg('--markdown-out');

  const rawJson = JSON.parse(fs.readFileSync(datasetPath, 'utf8'));
  const dataset = evalDatasetSchema.parse(rawJson);
  const scorecard = await runEvalDataset(dataset);
  const markdown = formatEvalMarkdown(scorecard);

  if (outPath) {
    fs.writeFileSync(outPath, JSON.stringify(scorecard, null, 2), 'utf8');
  }
  if (markdownOutPath) {
    fs.writeFileSync(markdownOutPath, markdown, 'utf8');
  }

  process.stdout.write(`${markdown}\n`);
  if (!scorecard.gatePassed) {
    process.exitCode = 1;
  }
}

const isMain =
  process.argv[1] !== undefined &&
  import.meta.url === pathToFileURL(process.argv[1]).href;

if (isMain) {
  main().catch((err) => {
    console.error('[eval-runner] Fatal error:', err);
    process.exit(1);
  });
}
