import fs from 'node:fs';
import path from 'node:path';
import type { ToolContext } from '../mcp/registry.js';
import type { ReadRepoFileInput } from '../schemas/tools.js';
import { redactSecrets, wrapUntrustedData } from '../security/redactor.js';

export interface RepoFsAdapterOptions {
  repoRoot?: string;
  maxLines?: number;
  maxBytes?: number;
}

const DEFAULT_MAX_LINES = 400;
const DEFAULT_MAX_BYTES = 48 * 1024;

const SENSITIVE_FILE_PATTERNS: readonly RegExp[] = [
  /(?:^|\/)\.env(?:\..+)?$/i,
  /\.(?:pem|key|p12|pfx)$/i,
  /(?:^|\/)\.git\/config$/i,
  /(?:^|\/)\.npmrc$/i,
  /(?:^|\/)id_(?:rsa|ed25519)$/i,
];

export function resolveDefaultRepoRoot(): string {
  const envRoot = process.env['INVENTORY_REPO_ROOT'];
  if (envRoot && fs.existsSync(envRoot)) {
    return path.resolve(envRoot);
  }
  const cwd = process.cwd();
  if (fs.existsSync(path.join(cwd, '.gitmodules'))) {
    return cwd;
  }
  const parent = path.resolve(cwd, '..');
  if (fs.existsSync(path.join(parent, '.gitmodules'))) {
    return parent;
  }
  return cwd;
}

function isInsideRoot(realRoot: string, candidate: string): boolean {
  const rel = path.relative(realRoot, candidate);
  return rel !== '' && !rel.startsWith('..') && !path.isAbsolute(rel);
}

function isSensitiveRelativePath(relPath: string): boolean {
  const normalized = relPath.replace(/\\/g, '/');
  return SENSITIVE_FILE_PATTERNS.some((pattern) => pattern.test(normalized));
}

export class RepoFsAccessError extends Error {
  public readonly code: 'PATH_OUTSIDE_ROOT' | 'SENSITIVE_FILE' | 'NOT_FOUND' | 'IS_DIRECTORY' | 'BINARY_FILE';

  constructor(
    code: 'PATH_OUTSIDE_ROOT' | 'SENSITIVE_FILE' | 'NOT_FOUND' | 'IS_DIRECTORY' | 'BINARY_FILE',
    message: string,
  ) {
    super(message);
    this.name = 'RepoFsAccessError';
    this.code = code;
  }
}

export function createRepoFsAdapter(options?: RepoFsAdapterOptions) {
  const configuredRoot = options?.repoRoot ?? resolveDefaultRepoRoot();
  const maxLines = options?.maxLines ?? DEFAULT_MAX_LINES;
  const maxBytes = options?.maxBytes ?? DEFAULT_MAX_BYTES;

  return async (
    input: ReadRepoFileInput,
    _ctx: ToolContext,
  ): Promise<Record<string, unknown>> => {
    const realRoot = fs.realpathSync(configuredRoot);
    const unresolvedTarget = path.resolve(realRoot, input.path);

    if (!isInsideRoot(realRoot, unresolvedTarget)) {
      throw new RepoFsAccessError(
        'PATH_OUTSIDE_ROOT',
        `Path '${input.path}' resolves outside repository root`,
      );
    }

    if (!fs.existsSync(unresolvedTarget)) {
      throw new RepoFsAccessError('NOT_FOUND', `File '${input.path}' does not exist`);
    }

    const realTarget = fs.realpathSync(unresolvedTarget);
    if (!isInsideRoot(realRoot, realTarget)) {
      throw new RepoFsAccessError(
        'PATH_OUTSIDE_ROOT',
        `Symlink target for '${input.path}' escapes repository root`,
      );
    }

    const realRelPath = path.relative(realRoot, realTarget).replace(/\\/g, '/');
    if (isSensitiveRelativePath(input.path) || isSensitiveRelativePath(realRelPath)) {
      throw new RepoFsAccessError(
        'SENSITIVE_FILE',
        `Access to sensitive file '${realRelPath}' is denied`,
      );
    }

    const stat = fs.statSync(realTarget);
    if (stat.isDirectory()) {
      throw new RepoFsAccessError('IS_DIRECTORY', `'${realRelPath}' is a directory, not a file`);
    }

    const rawBuf = fs.readFileSync(realTarget);
    const probeLen = Math.min(rawBuf.byteLength, 4096);
    if (rawBuf.subarray(0, probeLen).includes(0)) {
      throw new RepoFsAccessError('BINARY_FILE', `'${realRelPath}' appears to be a binary file`);
    }

    const allLines = rawBuf.toString('utf8').split(/\r?\n/);
    const totalLines = allLines.length;
    const startLine = Math.min(Math.max(1, input.startLine ?? 1), Math.max(1, totalLines));
    const requestedEnd = input.endLine ?? startLine + maxLines - 1;
    const clampedEnd = Math.min(totalLines, startLine + maxLines - 1, requestedEnd);

    let sliceText = allLines.slice(startLine - 1, clampedEnd).join('\n');
    let truncated = clampedEnd < totalLines || (input.endLine !== undefined && clampedEnd < input.endLine);

    if (Buffer.byteLength(sliceText, 'utf8') > maxBytes) {
      sliceText = Buffer.from(sliceText, 'utf8').subarray(0, maxBytes).toString('utf8');
      truncated = true;
    }

    const { redacted, redactionCount, ruleIds } = redactSecrets(sliceText);

    return {
      path: realRelPath,
      totalLines,
      startLine,
      endLine: clampedEnd,
      truncated,
      redactionCount,
      redactionRules: ruleIds,
      content: wrapUntrustedData(`repo_file:${realRelPath}`, redacted),
    };
  };
}
