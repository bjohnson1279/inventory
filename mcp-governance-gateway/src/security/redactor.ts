export interface RedactionResult {
  redacted: string;
  redactionCount: number;
  ruleIds: string[];
}

interface SecretRule {
  ruleId: string;
  pattern: RegExp;
  replace: string | ((substring: string, ...args: string[]) => string);
}

const SECRET_RULES: readonly SecretRule[] = [
  {
    ruleId: 'PEM_PRIVATE_KEY',
    pattern: /-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----/g,
    replace: '[REDACTED_PRIVATE_KEY]',
  },
  {
    ruleId: 'GITHUB_TOKEN',
    pattern: /\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b|\bgithub_pat_[A-Za-z0-9_]{20,}\b/g,
    replace: '[REDACTED_GITHUB_TOKEN]',
  },
  {
    ruleId: 'AWS_ACCESS_KEY',
    pattern: /\b(?:AKIA|ASIA)[0-9A-Z]{16}\b/g,
    replace: '[REDACTED_AWS_KEY]',
  },
  {
    ruleId: 'DATABASE_URL_CREDENTIAL',
    pattern: /((?:postgres(?:ql)?|mysql|mariadb|mongodb(?:\+srv)?|redis|amqp):\/\/[^:\s/@]+:)([^@\s]+)(@)/gi,
    replace: '$1[REDACTED_DB_PASSWORD]$3',
  },
  {
    ruleId: 'BEARER_TOKEN',
    pattern: /(Authorization\s*:\s*Bearer\s+)[A-Za-z0-9._~+/=-]{12,}/gi,
    replace: '$1[REDACTED_BEARER_TOKEN]',
  },
  {
    ruleId: 'JWT_TOKEN',
    pattern: /\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b/g,
    replace: '[REDACTED_JWT]',
  },
  {
    ruleId: 'GENERIC_SECRET_ASSIGNMENT',
    pattern:
      /(\b(?:API_KEY|SECRET_KEY|JWT_SECRET|ACCESS_TOKEN|REFRESH_TOKEN|PRIVATE_KEY|GITHUB_TOKEN|GITHUB_READ_TOKEN|DB_PASSWORD|POSTGRES_PASSWORD)\s*[:=]\s*["']?)([^\s"'`]{6,})(["']?)/gi,
    replace: '$1[REDACTED_SECRET]$3',
  },
];

export function redactSecrets(input: string): RedactionResult {
  let redacted = input;
  let redactionCount = 0;
  const triggered = new Set<string>();

  for (const rule of SECRET_RULES) {
    const matches = redacted.match(rule.pattern);
    if (matches && matches.length > 0) {
      redactionCount += matches.length;
      triggered.add(rule.ruleId);
      redacted =
        typeof rule.replace === 'string'
          ? redacted.replace(rule.pattern, rule.replace)
          : redacted.replace(rule.pattern, rule.replace);
    }
  }

  return {
    redacted,
    redactionCount,
    ruleIds: Array.from(triggered),
  };
}

export function wrapUntrustedData(source: string, content: string): string {
  const safeSource = source.replace(/[\r\n"[\]]/g, '_');
  return `[UNTRUSTED_DATA_START source="${safeSource}"]\n${content}\n[UNTRUSTED_DATA_END]`;
}

export function truncateTailBytes(
  input: string,
  maxBytes: number,
): { text: string; truncated: boolean; originalBytes: number } {
  const buf = Buffer.from(input, 'utf8');
  if (buf.byteLength <= maxBytes) {
    return { text: input, truncated: false, originalBytes: buf.byteLength };
  }
  const sliced = buf.subarray(buf.byteLength - maxBytes).toString('utf8');
  return {
    text: `...[truncated ${buf.byteLength - maxBytes} leading bytes]...\n${sliced}`,
    truncated: true,
    originalBytes: buf.byteLength,
  };
}
