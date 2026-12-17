import { z } from 'zod';

export const ALLOWLISTED_REPOS = [
  'inventory',
  'gql-ddd-inventory',
  'js-ddd-inventory',
  'react-ddd-inventory-client',
  'php-ddd-inventory',
  'python-ddd-inventory',
] as const;

export const CONFORMANCE_TARGETS = [
  'conformance-self-tests',
  'database-contracts',
  'lint-schemas',
  'unit-tests-js',
  'unit-tests-gql',
  'unit-tests-php',
  'unit-tests-python',
  'canonical-cross-backend',
] as const;

export type AllowlistedRepo = (typeof ALLOWLISTED_REPOS)[number];
export type ConformanceTarget = (typeof CONFORMANCE_TARGETS)[number];

export function isSafeRepoRelativePath(value: string): boolean {
  if (!value || value.includes('\0')) return false;
  if (value.startsWith('/') || value.startsWith('\\')) return false;
  if (/^[a-zA-Z]:[\\/]/.test(value)) return false;

  const normalized = value.replace(/\\/g, '/');
  const segments = normalized.split('/');
  return !segments.some((seg) => seg === '..');
}

export const safeRepoPathSchema = z
  .string()
  .min(1, 'Path must not be empty')
  .max(512, 'Path exceeds maximum length')
  .refine(isSafeRepoRelativePath, {
    message: 'Path must be repository-relative and must not contain path traversal segments',
  });

export const inspectCiFailuresSchema = z.object({
  repo: z.enum(ALLOWLISTED_REPOS).default('inventory'),
  runId: z.number().int().positive().optional(),
  branch: z.string().min(1).max(128).optional(),
  includeDependabot: z.boolean().default(false),
});

export const readRepoFileSchema = z
  .object({
    path: safeRepoPathSchema,
    startLine: z.number().int().positive().optional(),
    endLine: z.number().int().positive().optional(),
  })
  .refine(
    (data) =>
      data.startLine === undefined ||
      data.endLine === undefined ||
      data.endLine >= data.startLine,
    {
      message: 'endLine must be greater than or equal to startLine',
      path: ['endLine'],
    },
  );

export const proposePatchPlanSchema = z.object({
  title: z.string().min(5, 'Plan title must be at least 5 characters').max(200),
  rationale: z.string().min(10, 'Plan rationale must be at least 10 characters').max(2000),
  targetFiles: z.array(safeRepoPathSchema).min(1, 'At least one target file is required').max(50),
  unifiedDiff: z.string().min(1, 'Unified diff must not be empty').max(250_000),
  baseSha: z
    .string()
    .regex(/^[0-9a-f]{7,40}$/i, 'baseSha must be a valid git commit SHA')
    .optional(),
});

export const runConformanceSuiteSchema = z.object({
  planId: z
    .string()
    .regex(/^plan_[a-f0-9-]{8,64}$/i, 'planId must be a valid registered plan identifier'),
  target: z.enum(CONFORMANCE_TARGETS),
  includeBrowserE2E: z.boolean().default(false),
});

export const TOOL_NAMES = [
  'inspect_ci_failures',
  'read_repo_file',
  'propose_patch_plan',
  'run_conformance_suite',
] as const;

export type ToolName = (typeof TOOL_NAMES)[number];

export const mcpExecuteRequestSchema = z.object({
  toolName: z.enum(TOOL_NAMES),
  arguments: z.record(z.string(), z.unknown()).default({}),
  traceId: z.string().min(1).max(128).optional(),
});

export type InspectCiFailuresInput = z.infer<typeof inspectCiFailuresSchema>;
export type ReadRepoFileInput = z.infer<typeof readRepoFileSchema>;
export type ProposePatchPlanInput = z.infer<typeof proposePatchPlanSchema>;
export type RunConformanceSuiteInput = z.infer<typeof runConformanceSuiteSchema>;
export type McpExecuteRequest = z.infer<typeof mcpExecuteRequestSchema>;
