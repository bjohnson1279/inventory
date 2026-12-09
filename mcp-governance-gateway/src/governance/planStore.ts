import crypto from 'node:crypto';
import type { ProposePatchPlanInput } from '../schemas/tools.js';

export interface RegisteredPlan {
  planId: string;
  title: string;
  rationale: string;
  targetFiles: string[];
  unifiedDiff: string;
  diffHash: string;
  baseSha?: string;
  createdAt: string;
  expiresAt: string;
}

const DEFAULT_TTL_MS = 30 * 60 * 1000;

export class PlanStore {
  private readonly plans = new Map<string, RegisteredPlan>();
  private readonly ttlMs: number;

  constructor(ttlMs: number = DEFAULT_TTL_MS) {
    this.ttlMs = ttlMs;
  }

  register(input: ProposePatchPlanInput): RegisteredPlan {
    const now = Date.now();
    const planId = `plan_${crypto.randomUUID()}`;
    const diffHash = crypto.createHash('sha256').update(input.unifiedDiff).digest('hex');

    const record: RegisteredPlan = {
      planId,
      title: input.title,
      rationale: input.rationale,
      targetFiles: [...input.targetFiles],
      unifiedDiff: input.unifiedDiff,
      diffHash,
      createdAt: new Date(now).toISOString(),
      expiresAt: new Date(now + this.ttlMs).toISOString(),
      ...(input.baseSha !== undefined ? { baseSha: input.baseSha } : {}),
    };

    this.plans.set(planId, record);
    return record;
  }

  get(planId: string): RegisteredPlan | undefined {
    const record = this.plans.get(planId);
    if (!record) return undefined;

    if (Date.now() > Date.parse(record.expiresAt)) {
      this.plans.delete(planId);
      return undefined;
    }

    return record;
  }

  size(): number {
    return this.plans.size;
  }

  clear(): void {
    this.plans.clear();
  }
}
