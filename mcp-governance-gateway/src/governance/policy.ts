import { isSafeRepoRelativePath, type ToolName } from '../schemas/tools.js';

export type CapabilityRing =
  | 'RING_0_READ_ONLY'
  | 'RING_1_SANDBOX_MUTATION'
  | 'RING_2_BLOCKED';

export interface PolicyViolation {
  ruleId: string;
  message: string;
  match?: string;
}

export interface PolicyDecision {
  allowed: boolean;
  ring: CapabilityRing;
  reason: string;
  violations: PolicyViolation[];
}

export const TOOL_BASE_RINGS: Record<ToolName, Exclude<CapabilityRing, 'RING_2_BLOCKED'>> = {
  inspect_ci_failures: 'RING_0_READ_ONLY',
  read_repo_file: 'RING_0_READ_ONLY',
  propose_patch_plan: 'RING_1_SANDBOX_MUTATION',
  run_conformance_suite: 'RING_1_SANDBOX_MUTATION',
};

interface ForbiddenPatternRule {
  ruleId: string;
  pattern: RegExp;
  message: string;
}

const CONTENT_FORBIDDEN_RULES: readonly ForbiddenPatternRule[] = [
  {
    ruleId: 'NO_TS_IGNORE',
    pattern: /@ts-(?:ignore|nocheck)\b/i,
    message: 'Suppressing TypeScript checks via @ts-ignore or @ts-nocheck is forbidden',
  },
  {
    ruleId: 'NO_ESLINT_DISABLE',
    pattern: /eslint-disable(?:-next-line|-line)?\b/i,
    message: 'Disabling ESLint rules via inline comments is forbidden',
  },
  {
    ruleId: 'NO_SKIPPED_TESTS',
    pattern:
      /\b(?:(?:it|test|describe)\.(?:skip|only)|x(?:it|test|describe)|markTestSkipped)\s*\(|@pytest\.mark\.skip\b/i,
    message: 'Skipping or isolating tests to bypass failures is forbidden',
  },
  {
    ruleId: 'NO_WILDCARD_IAM',
    pattern: /["']?(?:Action|Resource)["']?\s*:\s*(?:\[\s*)?["']\*["']/i,
    message: 'Wildcard IAM Action or Resource inline policies are forbidden',
  },
  {
    ruleId: 'NO_DESTRUCTIVE_SHELL',
    pattern:
      /\brm\s+-[a-zA-Z]*r[a-zA-Z]*f\b|\brm\s+-[a-zA-Z]*f[a-zA-Z]*r\b|--no-verify\b|\bgit\s+push\b[^\n]*--force\b|\bgit\s+reset\s+--hard\b|\bchmod\s+777\b|\bDROP\s+DATABASE\b/i,
    message: 'Destructive shell flags or git force/bypass directives are forbidden',
  },
];

const SENSITIVE_PATH_PATTERNS: readonly RegExp[] = [
  /(?:^|\/)\.env(?:\..+)?$/i,
  /\.(?:pem|key|p12|pfx)$/i,
  /(?:^|\/)\.git\/config$/i,
  /(?:^|\/)\.npmrc$/i,
  /(?:^|\/)id_(?:rsa|ed25519)$/i,
];

function isSensitivePath(filePath: string): boolean {
  const normalized = filePath.replace(/\\/g, '/');
  return SENSITIVE_PATH_PATTERNS.some((pattern) => pattern.test(normalized));
}

function extractAddedDiffLines(unifiedDiff: string): string {
  return unifiedDiff
    .split(/\r?\n/)
    .filter((line) => line.startsWith('+') && !line.startsWith('+++'))
    .map((line) => line.slice(1))
    .join('\n');
}

function scanTextForForbiddenRules(text: string): PolicyViolation[] {
  const violations: PolicyViolation[] = [];
  for (const rule of CONTENT_FORBIDDEN_RULES) {
    const match = rule.pattern.exec(text);
    if (match) {
      violations.push({
        ruleId: rule.ruleId,
        message: rule.message,
        match: match[0],
      });
    }
  }
  return violations;
}

export function evaluatePolicy(
  toolName: ToolName,
  args: Record<string, unknown>,
): PolicyDecision {
  const baseRing = TOOL_BASE_RINGS[toolName];
  const violations: PolicyViolation[] = [];

  if (toolName === 'read_repo_file') {
    const rawPath = typeof args['path'] === 'string' ? args['path'] : '';
    if (!isSafeRepoRelativePath(rawPath)) {
      violations.push({
        ruleId: 'NO_PATH_TRAVERSAL',
        message: 'Path traversal or absolute path access is blocked',
        match: rawPath,
      });
    } else if (isSensitivePath(rawPath)) {
      violations.push({
        ruleId: 'NO_SENSITIVE_FILE_ACCESS',
        message: 'Access to sensitive credential or environment files is blocked',
        match: rawPath,
      });
    }
  }

  if (toolName === 'propose_patch_plan') {
    const targetFiles = Array.isArray(args['targetFiles'])
      ? args['targetFiles'].filter((f): f is string => typeof f === 'string')
      : [];

    for (const filePath of targetFiles) {
      if (!isSafeRepoRelativePath(filePath)) {
        violations.push({
          ruleId: 'NO_PATH_TRAVERSAL',
          message: 'Patch target path traversal is blocked',
          match: filePath,
        });
      } else if (isSensitivePath(filePath)) {
        violations.push({
          ruleId: 'NO_SENSITIVE_FILE_MUTATION',
          message: 'Modifying sensitive credential or environment files is blocked',
          match: filePath,
        });
      }
    }

    const unifiedDiff = typeof args['unifiedDiff'] === 'string' ? args['unifiedDiff'] : '';
    const addedLines = extractAddedDiffLines(unifiedDiff);
    // Scan added lines if formatted as unified diff; otherwise scan full payload defensively.
    const scanTarget = addedLines.length > 0 ? addedLines : unifiedDiff;
    violations.push(...scanTextForForbiddenRules(scanTarget));

    const title = typeof args['title'] === 'string' ? args['title'] : '';
    const rationale = typeof args['rationale'] === 'string' ? args['rationale'] : '';
    violations.push(...scanTextForForbiddenRules(`${title}\n${rationale}`));
  }

  if (toolName === 'inspect_ci_failures' || toolName === 'run_conformance_suite') {
    const serialized = JSON.stringify(args);
    violations.push(...scanTextForForbiddenRules(serialized));
  }

  if (violations.length > 0) {
    return {
      allowed: false,
      ring: 'RING_2_BLOCKED',
      reason: `Blocked by governance policy (${violations.map((v) => v.ruleId).join(', ')})`,
      violations,
    };
  }

  return {
    allowed: true,
    ring: baseRing,
    reason: `Allowed under ${baseRing}`,
    violations: [],
  };
}
