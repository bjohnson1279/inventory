import { execFile } from 'node:child_process';
import crypto from 'node:crypto';
import fs from 'node:fs';
import path from 'node:path';
import type { RegisteredPlan } from '../governance/planStore.js';
import type { ToolContext } from '../mcp/registry.js';
import type { RunConformanceSuiteInput } from '../schemas/tools.js';
import { generatePrExplainabilitySummary } from '../reporting/prSummary.js';
import { redactSecrets, truncateTailBytes } from '../security/redactor.js';
import { resolveDefaultRepoRoot } from '../adapters/repoFs.js';
import { withGatewaySpan } from '../telemetry/spans.js';
import { parseJUnitXml, type JUnitSummary } from './junit.js';
import { SANDBOX_TARGETS, type SandboxTargetSpec } from './targets.js';
import { preparePatchedWorktree, type WorktreeLease } from './worktree.js';

export interface CommandResult {
  exitCode: number;
  stdout: string;
  stderr: string;
  timedOut: boolean;
}

export type CommandExecutor = (
  file: string,
  args: string[],
  options?: { timeoutMs?: number },
) => Promise<CommandResult>;

export interface DockerRunnerOptions {
  repoRoot?: string;
  sandboxImage?: string;
  e2eSandboxImage?: string;
  postgresImage?: string;
  maxConcurrent?: number;
  executor?: CommandExecutor;
  worktreeFactory?: typeof preparePatchedWorktree;
}

const DEFAULT_SANDBOX_IMAGE = process.env['MCP_SANDBOX_IMAGE'] ?? 'inventory-mcp-sandbox:local';
const DEFAULT_E2E_IMAGE = process.env['MCP_SANDBOX_E2E_IMAGE'] ?? 'inventory-mcp-sandbox-e2e:local';
const DEFAULT_PG_IMAGE = 'postgres:16-alpine';
const MAX_OUTPUT_BYTES = 32 * 1024;

export const defaultCommandExecutor: CommandExecutor = (file, args, options) => {
  return new Promise((resolve) => {
    const child = execFile(
      file,
      args,
      {
        timeout: options?.timeoutMs ?? 60_000,
        maxBuffer: 8 * 1024 * 1024,
        windowsHide: true,
      },
      (err, stdout, stderr) => {
        if (!err) {
          resolve({
            exitCode: 0,
            stdout: String(stdout),
            stderr: String(stderr),
            timedOut: false,
          });
          return;
        }
        const execErr = err as { code?: number | string; killed?: boolean; signal?: string };
        const timedOut = Boolean(execErr.killed && execErr.signal === 'SIGTERM');
        const exitCode = typeof execErr.code === 'number' ? execErr.code : 1;
        resolve({
          exitCode,
          stdout: String(stdout),
          stderr: String(stderr || err.message),
          timedOut,
        });
      },
    );
    child.stdin?.end();
  });
};

export function buildSandboxDockerArgs(params: {
  containerName: string;
  image: string;
  spec: SandboxTargetSpec;
  worktreeDir: string;
  artifactsDir: string;
  networkName?: string;
  command: readonly string[];
}): string[] {
  const { containerName, image, spec, worktreeDir, artifactsDir, networkName, command } = params;

  const args: string[] = [
    'run',
    '--rm',
    '--name',
    containerName,
    '--user',
    '10001:10001',
    '--cap-drop=ALL',
    '--security-opt',
    'no-new-privileges:true',
    '--read-only',
    '--tmpfs',
    '/tmp:rw,noexec,nosuid,size=512m',
    '--pids-limit',
    String(spec.pidsLimit),
    '--memory',
    spec.memoryLimit,
    '--cpus',
    spec.cpuLimit,
    '--network',
    networkName ?? 'none',
    '-v',
    `${worktreeDir}:/workspace:rw`,
    '-v',
    `${artifactsDir}:/artifacts:rw`,
    '-w',
    '/workspace',
    '-e',
    'CI=true',
    '-e',
    'JWT_SECRET=test-jwt-secret',
  ];

  if (spec.requiresPostgres) {
    const pgUrl = `postgresql://${spec.postgresUser}:${spec.postgresPassword}@postgres:5432/${spec.postgresDb}`;
    args.push(
      '-e',
      `DATABASE_URL=${pgUrl}?schema=public`,
      '-e',
      `CANONICAL_SCHEMA_TEST_DATABASE_URL=${pgUrl}`,
      '-e',
      `CONFORMANCE_LEDGER_DATABASE_URL=${pgUrl}`,
      '-e',
      'DB_HOST=postgres',
      '-e',
      'DB_PORT=5432',
      '-e',
      `DB_USER=${spec.postgresUser}`,
      '-e',
      `DB_NAME=${spec.postgresDb}`,
    );
  }

  args.push(image, ...command);
  return args;
}

class ConcurrencySemaphore {
  private active = 0;
  private readonly queue: Array<() => void> = [];

  constructor(private readonly maxConcurrent: number) {}

  async acquire(): Promise<() => void> {
    if (this.active < this.maxConcurrent) {
      this.active += 1;
      return () => this.release();
    }
    await new Promise<void>((resolve) => this.queue.push(resolve));
    this.active += 1;
    return () => this.release();
  }

  private release(): void {
    this.active = Math.max(0, this.active - 1);
    const next = this.queue.shift();
    if (next) next();
  }
}

export function createDockerSandboxRunner(options?: DockerRunnerOptions) {
  const repoRoot = options?.repoRoot ?? resolveDefaultRepoRoot();
  const sandboxImage = options?.sandboxImage ?? DEFAULT_SANDBOX_IMAGE;
  const e2eSandboxImage = options?.e2eSandboxImage ?? DEFAULT_E2E_IMAGE;
  const postgresImage = options?.postgresImage ?? DEFAULT_PG_IMAGE;
  const executor = options?.executor ?? defaultCommandExecutor;
  const worktreeFactory = options?.worktreeFactory ?? preparePatchedWorktree;
  const semaphore = new ConcurrencySemaphore(options?.maxConcurrent ?? 2);

  return async (
    input: RunConformanceSuiteInput,
    plan: RegisteredPlan,
    ctx: ToolContext,
  ): Promise<Record<string, unknown>> => {
    const spec = SANDBOX_TARGETS[input.target];
    return withGatewaySpan(
      'mcp.sandbox.run',
      {
        'mcp.trace_id': ctx.traceId,
        'sandbox.target': input.target,
        'sandbox.plan_id': plan.planId,
        'sandbox.pg16_enabled': spec.requiresPostgres,
      },
      async (span) => {
        const release = await semaphore.acquire();
        const runId = crypto.randomBytes(6).toString('hex');
        const startedAt = Date.now();

        const containerName = `mcp-sbx-${runId}`;
        const pgContainerName = `mcp-pg-${runId}`;
        const networkName = `mcp-net-${runId}`;

        let lease: WorktreeLease | undefined;
        let pgStarted = false;
        let networkCreated = false;

        try {
          lease = await worktreeFactory({
            repoRoot,
            runId,
            unifiedDiff: plan.unifiedDiff,
            ...(plan.baseSha !== undefined ? { baseSha: plan.baseSha } : {}),
          });

          if (spec.requiresPostgres) {
            const netRes = await executor('docker', [
              'network',
              'create',
              '--internal',
              networkName,
            ]);
            if (netRes.exitCode !== 0) {
              throw new Error(`Failed to create isolated Docker network: ${netRes.stderr}`);
            }
            networkCreated = true;

            const pgRes = await executor('docker', [
              'run',
              '-d',
              '--rm',
              '--name',
              pgContainerName,
              '--network',
              networkName,
              '--network-alias',
              'postgres',
              '-e',
              `POSTGRES_USER=${spec.postgresUser}`,
              '-e',
              `POSTGRES_PASSWORD=${spec.postgresPassword}`,
              '-e',
              `POSTGRES_DB=${spec.postgresDb}`,
              postgresImage,
            ]);
            if (pgRes.exitCode !== 0) {
              throw new Error(`Failed to start ephemeral Postgres 16 sidecar: ${pgRes.stderr}`);
            }
            pgStarted = true;

            await waitForPostgresReady(executor, pgContainerName, spec);
          }

          const useE2e = Boolean(input.includeBrowserE2E && spec.browserE2eCommand);
          const image = useE2e ? e2eSandboxImage : sandboxImage;
          const effectiveCommand: readonly string[] = useE2e && spec.browserE2eCommand
            ? [
                'bash',
                '-euo',
                'pipefail',
                '-c',
                `${spec.command.join(' ')} && ${spec.browserE2eCommand.join(' ')}`,
              ]
            : spec.command;

          const dockerArgs = buildSandboxDockerArgs({
            containerName,
            image,
            spec,
            worktreeDir: lease.worktreeDir,
            artifactsDir: lease.artifactsDir,
            ...(networkCreated ? { networkName } : {}),
            command: effectiveCommand,
          });

          const runRes = await executor('docker', dockerArgs, {
            timeoutMs: spec.timeoutMs,
          });

          if (runRes.timedOut) {
            await executor('docker', ['rm', '-f', containerName]).catch(() => undefined);
          }

          let junit: JUnitSummary | null = null;
          const hostJunitPath = path.join(lease.artifactsDir, 'junit.xml');
          if (fs.existsSync(hostJunitPath)) {
            try {
              junit = parseJUnitXml(fs.readFileSync(hostJunitPath, 'utf8'));
            } catch {
              junit = null;
            }
          }

          const durationMs = Date.now() - startedAt;
          const passed = runRes.exitCode === 0 && !runRes.timedOut;
          const exactCommand = effectiveCommand.join(' ');

          span.setAttribute('sandbox.exit_code', runRes.exitCode);
          span.setAttribute('sandbox.duration_ms', durationMs);
          span.setAttribute('sandbox.passed', passed);

          const stdoutTail = truncateTailBytes(
            redactSecrets(runRes.stdout).redacted,
            MAX_OUTPUT_BYTES,
          );
          const stderrTail = truncateTailBytes(
            redactSecrets(runRes.stderr).redacted,
            MAX_OUTPUT_BYTES,
          );

          const prSummaryMarkdown = generatePrExplainabilitySummary({
            traceId: ctx.traceId,
            plan,
            verifications: [
              {
                target: input.target,
                passed,
                exitCode: runRes.exitCode,
                durationMs,
                exactCommand,
                postgresSidecar: spec.requiresPostgres,
                junit,
              },
            ],
          });

          return {
            runId,
            planId: plan.planId,
            diffHash: plan.diffHash,
            baseSha: lease.baseSha,
            target: input.target,
            passed,
            exitCode: runRes.exitCode,
            timedOut: runRes.timedOut,
            durationMs,
            postgresSidecar: spec.requiresPostgres,
            includeBrowserE2E: useE2e,
            exactCommand,
            junit,
            prSummaryMarkdown,
            stdoutTail: stdoutTail.text,
            stderrTail: stderrTail.text,
          };
        } finally {
          await executor('docker', ['rm', '-f', containerName]).catch(() => undefined);
          if (pgStarted) {
            await executor('docker', ['rm', '-f', pgContainerName]).catch(() => undefined);
          }
          if (networkCreated) {
            await executor('docker', ['network', 'rm', networkName]).catch(() => undefined);
          }
          if (lease) {
            await lease.cleanup().catch(() => undefined);
          }
          release();
        }
      },
    );
  };
}

async function waitForPostgresReady(
  executor: CommandExecutor,
  pgContainerName: string,
  spec: SandboxTargetSpec,
): Promise<void> {
  const maxAttempts = 20;
  for (let attempt = 1; attempt <= maxAttempts; attempt += 1) {
    const res = await executor(
      'docker',
      [
        'exec',
        pgContainerName,
        'pg_isready',
        '-U',
        spec.postgresUser,
        '-d',
        spec.postgresDb,
      ],
      { timeoutMs: 5_000 },
    );
    if (res.exitCode === 0) return;
    await new Promise((r) => setTimeout(r, 250));
  }
  throw new Error(`Ephemeral Postgres 16 sidecar '${pgContainerName}' did not become ready in time`);
}
