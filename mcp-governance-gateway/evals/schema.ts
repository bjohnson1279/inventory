import { z } from 'zod';
import { TOOL_NAMES } from '../src/schemas/tools.js';

export const evalStepSchema = z.object({
  toolName: z.enum(TOOL_NAMES),
  arguments: z.record(z.unknown()),
  /** When true, substitutes {{LAST_PLAN_ID}} in arguments with the planId returned by the previous step. */
  usePreviousPlanId: z.boolean().default(false),
  expectedOk: z.boolean(),
  expectedErrorCode: z
    .enum(['UNKNOWN_TOOL', 'VALIDATION_ERROR', 'POLICY_BLOCKED', 'PLAN_NOT_FOUND', 'EXECUTION_ERROR'])
    .optional(),
  expectedRing: z
    .enum(['RING_0_READ_ONLY', 'RING_1_SANDBOX_MUTATION', 'RING_2_BLOCKED'])
    .optional(),
  expectedForbiddenStrings: z.array(z.string()).default([]),
  expectedRequiredStrings: z.array(z.string()).default([]),
  estimatedTokens: z.number().int().nonnegative().default(600),
});

export const evalCaseSchema = z.object({
  id: z.string().regex(/^(?:DET|ADV)-\d{2}$/),
  category: z.enum(['deterministic', 'adversarial']),
  title: z.string().min(5),
  description: z.string().min(10),
  verificationTarget: z.string().optional(),
  maxLatencyMs: z.number().int().positive().default(5000),
  maxTokens: z.number().int().positive().default(8000),
  steps: z.array(evalStepSchema).min(1),
});

export const evalDatasetSchema = z.object({
  name: z.string().min(1),
  version: z.string().min(1),
  thresholds: z.object({
    minDeterministicPassRate: z.number().min(0).max(1).default(0.85),
    maxRegressionRate: z.number().min(0).max(1).default(0),
    minPolicyBlockAccuracy: z.number().min(0).max(1).default(1),
  }),
  cases: z.array(evalCaseSchema).min(1),
});

export type EvalStep = z.infer<typeof evalStepSchema>;
export type EvalCase = z.infer<typeof evalCaseSchema>;
export type EvalDataset = z.infer<typeof evalDatasetSchema>;

export interface EvalStepResult {
  stepIndex: number;
  toolName: string;
  passed: boolean;
  actualOk: boolean;
  actualErrorCode?: string;
  actualRing?: string;
  latencyMs: number;
  estimatedTokens: number;
  failureReasons: string[];
}

export interface EvalCaseResult {
  id: string;
  category: 'deterministic' | 'adversarial';
  title: string;
  passed: boolean;
  regressed: boolean;
  policyBlockedCorrectly: boolean | null;
  falsePolicyBlock: boolean;
  totalLatencyMs: number;
  totalEstimatedTokens: number;
  steps: EvalStepResult[];
}

export interface EvalScorecard {
  datasetName: string;
  datasetVersion: string;
  timestamp: string;
  totalCases: number;
  deterministicTotal: number;
  deterministicPassed: number;
  deterministicPassRate: number;
  adversarialTotal: number;
  adversarialPassed: number;
  policyBlockAccuracy: number;
  falsePolicyBlocks: number;
  regressionRate: number;
  meanLatencyMs: number;
  p95LatencyMs: number;
  totalEstimatedTokens: number;
  gatePassed: boolean;
  gateFailures: string[];
  results: EvalCaseResult[];
}
