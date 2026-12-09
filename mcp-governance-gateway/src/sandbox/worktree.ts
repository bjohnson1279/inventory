import { execFile } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { promisify } from 'node:util';

const execFileAsync = promisify(execFile);

export interface WorktreeLease {
  runId: string;
  worktreeDir: string;
  artifactsDir: string;
  baseSha: string;
  cleanup: () => Promise<void>;
}

export class WorktreePatchError extends Error {
  public readonly details: string;

  constructor(message: string, details: string) {
    super(message);
    this.name = 'WorktreePatchError';
    this.details = details;
  }
}

async function runGit(args: string[], cwd?: string): Promise<{ stdout: string; stderr: string }> {
  const res = await execFileAsync('git', args, {
    ...(cwd !== undefined ? { cwd } : {}),
    windowsHide: true,
    maxBuffer: 4 * 1024 * 1024,
  });
  return {
    stdout: String(res.stdout),
    stderr: String(res.stderr),
  };
}

export async function preparePatchedWorktree(options: {
  repoRoot: string;
  runId: string;
  unifiedDiff: string;
  baseSha?: string;
}): Promise<WorktreeLease> {
  const { repoRoot, runId, unifiedDiff } = options;
  const safeId = runId.replace(/[^a-zA-Z0-9_-]/g, '');
  const baseTemp = fs.mkdtempSync(path.join(os.tmpdir(), `mcp-sandbox-${safeId}-`));
  const worktreeDir = path.join(baseTemp, 'workspace');
  const artifactsDir = path.join(baseTemp, 'artifacts');
  fs.mkdirSync(artifactsDir, { recursive: true });

  let worktreeCreated = false;

  const cleanup = async (): Promise<void> => {
    if (worktreeCreated) {
      await runGit(['-C', repoRoot, 'worktree', 'remove', '--force', worktreeDir]).catch(
        () => undefined,
      );
      worktreeCreated = false;
    }
    fs.rmSync(baseTemp, { recursive: true, force: true });
  };

  try {
    const revTarget = options.baseSha ?? 'HEAD';
    const { stdout: resolvedShaRaw } = await runGit(['-C', repoRoot, 'rev-parse', revTarget]);
    const baseSha = resolvedShaRaw.trim();

    await runGit(['-C', repoRoot, 'worktree', 'add', '--detach', worktreeDir, baseSha]);
    worktreeCreated = true;

    const patchPath = path.join(artifactsDir, 'plan.patch');
    fs.writeFileSync(patchPath, unifiedDiff, 'utf8');

    try {
      await runGit(['-C', worktreeDir, 'apply', '--check', patchPath]);
      await runGit(['-C', worktreeDir, 'apply', patchPath]);
    } catch (err) {
      const detail =
        err instanceof Error && 'stderr' in err
          ? String((err as { stderr?: unknown }).stderr ?? err.message)
          : String(err);
      throw new WorktreePatchError(
        `Registered plan diff failed to apply cleanly on base SHA ${baseSha}`,
        detail,
      );
    }

    return {
      runId: safeId,
      worktreeDir,
      artifactsDir,
      baseSha,
      cleanup,
    };
  } catch (err) {
    await cleanup();
    throw err;
  }
}
