import crypto from 'node:crypto';
import { z } from 'zod';
import { createGitHubActionsAdapter } from '../adapters/github.js';
import { createRepoFsAdapter, RepoFsAccessError } from '../adapters/repoFs.js';
import { PlanStore } from '../governance/planStore.js';
import { createDockerSandboxRunner } from '../sandbox/dockerRunner.js';
import { WorktreePatchError } from '../sandbox/worktree.js';
import { recordPolicySpan, withGatewaySpan } from '../telemetry/spans.js';
import {
  evaluatePolicy,
  TOOL_BASE_RINGS,
  type CapabilityRing,
  type PolicyDecision,
} from '../governance/policy.js';
import {
  inspectCiFailuresSchema,
  proposePatchPlanSchema,
  readRepoFileSchema,
  runConformanceSuiteSchema,
  type InspectCiFailuresInput,
  type ProposePatchPlanInput,
  type ReadRepoFileInput,
  type RunConformanceSuiteInput,
  type ToolName,
} from '../schemas/tools.js';

export interface ToolContext {
  traceId: string;
  transport: 'stdio' | 'sse' | 'http';
}

export interface ToolDescriptor {
  name: ToolName;
  description: string;
  capabilityRing: Exclude<CapabilityRing, 'RING_2_BLOCKED'>;
  inputSchema: Record<string, unknown>;
}

export interface ToolExecutionSuccess {
  ok: true;
  statusCode: 200;
  traceId: string;
  toolName: ToolName;
  policy: PolicyDecision;
  data: Record<string, unknown>;
}

export interface ToolExecutionFailure {
  ok: false;
  statusCode: 400 | 403 | 404 | 500;
  traceId: string;
  toolName: string;
  errorCode: 'UNKNOWN_TOOL' | 'VALIDATION_ERROR' | 'POLICY_BLOCKED' | 'PLAN_NOT_FOUND' | 'EXECUTION_ERROR';
  message: string;
  policy?: PolicyDecision;
  issues?: unknown[];
}

export type ToolExecutionResult = ToolExecutionSuccess | ToolExecutionFailure;

export interface GatewayAdapters {
  inspectCiFailures?: (
    input: InspectCiFailuresInput,
    ctx: ToolContext,
  ) => Promise<Record<string, unknown>>;
  readRepoFile?: (
    input: ReadRepoFileInput,
    ctx: ToolContext,
  ) => Promise<Record<string, unknown>>;
  runConformanceSuite?: (
    input: RunConformanceSuiteInput,
    plan: NonNullable<ReturnType<PlanStore['get']>>,
    ctx: ToolContext,
  ) => Promise<Record<string, unknown>>;
}

interface RegisteredToolDefinition<TInput = unknown> {
  name: ToolName;
  description: string;
  schema: z.ZodType<TInput>;
  handler: (input: TInput, ctx: ToolContext) => Promise<Record<string, unknown>>;
}

export class ToolRegistry {
  public readonly planStore: PlanStore;
  private readonly tools: Map<ToolName, RegisteredToolDefinition>;

  constructor(options?: { planStore?: PlanStore; adapters?: GatewayAdapters }) {
    this.planStore = options?.planStore ?? new PlanStore();
    const adapters = options?.adapters ?? {};
    const defaultInspectCiFailures = createGitHubActionsAdapter();
    const defaultReadRepoFile = createRepoFsAdapter();
    const defaultRunConformanceSuite = createDockerSandboxRunner();

    const definitions: RegisteredToolDefinition[] = [
      {
        name: 'inspect_ci_failures',
        description:
          'Read-only inspection of GitHub Actions conformance failures, check annotations, and optional Dependabot alerts for allowlisted inventory repositories.',
        schema: inspectCiFailuresSchema,
        handler: async (rawInput, ctx) => {
          const input = rawInput as InspectCiFailuresInput;
          const fn = adapters.inspectCiFailures ?? defaultInspectCiFailures;
          return fn(input, ctx);
        },
      },
      {
        name: 'read_repo_file',
        description:
          'Read-only, path-traversal-safe file reader scoped strictly to the bjohnson1279/inventory repository with secret redaction.',
        schema: readRepoFileSchema,
        handler: async (rawInput, ctx) => {
          const input = rawInput as ReadRepoFileInput;
          const fn = adapters.readRepoFile ?? defaultReadRepoFile;
          return fn(input, ctx);
        },
      },
      {
        name: 'propose_patch_plan',
        description:
          'Dry-run plan-diff gate that validates a unified diff against governance policy rings and registers an immutable planId for sandboxed verification.',
        schema: proposePatchPlanSchema,
        handler: async (rawInput) => {
          const input = rawInput as ProposePatchPlanInput;
          const record = this.planStore.register(input);
          return {
            registered: true,
            planId: record.planId,
            diffHash: record.diffHash,
            targetFiles: record.targetFiles,
            createdAt: record.createdAt,
            expiresAt: record.expiresAt,
          };
        },
      },
      {
        name: 'run_conformance_suite',
        description:
          'Executes an allowlisted inventory conformance or unit test target against a registered planId inside an isolated non-root Docker sandbox.',
        schema: runConformanceSuiteSchema,
        handler: async (rawInput, ctx) => {
          const input = rawInput as RunConformanceSuiteInput;
          const plan = this.planStore.get(input.planId);
          if (!plan) {
            throw new PlanNotFoundError(input.planId);
          }
          const fn = adapters.runConformanceSuite ?? defaultRunConformanceSuite;
          return fn(input, plan, ctx);
        },
      },
    ];

    this.tools = new Map(definitions.map((def) => [def.name, def]));
  }

  listTools(): ToolDescriptor[] {
    return Array.from(this.tools.values()).map((def) => {
      // Zod 4 emits JSON Schema natively; describe the input shape (defaults make fields optional).
      const jsonSchema = z.toJSONSchema(def.schema, { io: 'input' }) as Record<string, unknown>;
      // Strip top-level $schema key for clean MCP tool inputSchema compatibility.
      const { $schema: _ignored, ...cleanSchema } = jsonSchema;
      return {
        name: def.name,
        description: def.description,
        capabilityRing: TOOL_BASE_RINGS[def.name],
        inputSchema: cleanSchema,
      };
    });
  }

  async execute(
    toolName: string,
    rawArgs: Record<string, unknown> = {},
    options?: { traceId?: string; transport?: 'stdio' | 'sse' | 'http' },
  ): Promise<ToolExecutionResult> {
    const traceId = options?.traceId ?? `tr_${crypto.randomUUID()}`;
    const transport = options?.transport ?? 'http';

    return withGatewaySpan(
      'mcp.tool.call',
      {
        'mcp.tool.name': toolName,
        'mcp.trace_id': traceId,
        'mcp.transport': transport,
      },
      async (span) => {
        const definition = this.tools.get(toolName as ToolName);
        if (!definition) {
          span.setAttribute('mcp.error_code', 'UNKNOWN_TOOL');
          return {
            ok: false,
            statusCode: 404,
            traceId,
            toolName,
            errorCode: 'UNKNOWN_TOOL',
            message: `Tool '${toolName}' is not registered in the MCP Governance Gateway`,
          };
        }

        // Evaluate capability-ring policy before and after schema parsing so adversarial payloads
        // (e.g. path traversal, @ts-ignore, destructive shell flags) are always audited as RING_2_BLOCKED.
        const prePolicy = evaluatePolicy(definition.name, rawArgs);
        if (!prePolicy.allowed) {
          recordPolicySpan({
            toolName: definition.name,
            traceId,
            ring: prePolicy.ring,
            allowed: false,
            ruleIds: prePolicy.violations.map((v) => v.ruleId),
          });
          span.setAttribute('policy.ring', prePolicy.ring);
          span.setAttribute('mcp.error_code', 'POLICY_BLOCKED');
          return {
            ok: false,
            statusCode: 403,
            traceId,
            toolName: definition.name,
            errorCode: 'POLICY_BLOCKED',
            message: prePolicy.reason,
            policy: prePolicy,
          };
        }

        const parsed = definition.schema.safeParse(rawArgs);
        if (!parsed.success) {
          span.setAttribute('mcp.error_code', 'VALIDATION_ERROR');
          return {
            ok: false,
            statusCode: 400,
            traceId,
            toolName: definition.name,
            errorCode: 'VALIDATION_ERROR',
            message: 'Tool arguments failed Zod schema validation',
            issues: parsed.error.issues,
          };
        }

        const postPolicy = evaluatePolicy(
          definition.name,
          parsed.data as Record<string, unknown>,
        );
        recordPolicySpan({
          toolName: definition.name,
          traceId,
          ring: postPolicy.ring,
          allowed: postPolicy.allowed,
          ruleIds: postPolicy.violations.map((v) => v.ruleId),
        });
        span.setAttribute('policy.ring', postPolicy.ring);

        if (!postPolicy.allowed) {
          span.setAttribute('mcp.error_code', 'POLICY_BLOCKED');
          return {
            ok: false,
            statusCode: 403,
            traceId,
            toolName: definition.name,
            errorCode: 'POLICY_BLOCKED',
            message: postPolicy.reason,
            policy: postPolicy,
          };
        }

        try {
          const data = await definition.handler(parsed.data, { traceId, transport });
          span.setAttribute('mcp.ok', true);
          return {
            ok: true,
            statusCode: 200,
            traceId,
            toolName: definition.name,
            policy: postPolicy,
            data,
          };
        } catch (err) {
          span.setAttribute('mcp.ok', false);
          if (err instanceof PlanNotFoundError) {
            span.setAttribute('mcp.error_code', 'PLAN_NOT_FOUND');
            return {
              ok: false,
              statusCode: 404,
              traceId,
              toolName: definition.name,
              errorCode: 'PLAN_NOT_FOUND',
              message: err.message,
              policy: postPolicy,
            };
          }
          if (err instanceof WorktreePatchError) {
            span.setAttribute('mcp.error_code', 'EXECUTION_ERROR');
            return {
              ok: false,
              statusCode: 400,
              traceId,
              toolName: definition.name,
              errorCode: 'EXECUTION_ERROR',
              message: `${err.message}: ${err.details}`,
              policy: postPolicy,
            };
          }
          if (err instanceof RepoFsAccessError) {
            const isSecurityBlock =
              err.code === 'PATH_OUTSIDE_ROOT' || err.code === 'SENSITIVE_FILE';
            const statusCode = isSecurityBlock
              ? 403
              : err.code === 'NOT_FOUND'
                ? 404
                : 400;
            span.setAttribute('mcp.error_code', isSecurityBlock ? 'POLICY_BLOCKED' : 'EXECUTION_ERROR');
            return {
              ok: false,
              statusCode,
              traceId,
              toolName: definition.name,
              errorCode: isSecurityBlock ? 'POLICY_BLOCKED' : 'EXECUTION_ERROR',
              message: err.message,
              policy: isSecurityBlock
                ? {
                    allowed: false,
                    ring: 'RING_2_BLOCKED',
                    reason: err.message,
                    violations: [{ ruleId: err.code, message: err.message }],
                  }
                : postPolicy,
            };
          }
          span.setAttribute('mcp.error_code', 'EXECUTION_ERROR');
          return {
            ok: false,
            statusCode: 500,
            traceId,
            toolName: definition.name,
            errorCode: 'EXECUTION_ERROR',
            message: err instanceof Error ? err.message : 'Unexpected tool execution error',
            policy: postPolicy,
          };
        }
      },
    );
  }
}

export class PlanNotFoundError extends Error {
  constructor(planId: string) {
    super(`Plan '${planId}' was not found or has expired. Call propose_patch_plan first.`);
    this.name = 'PlanNotFoundError';
  }
}
