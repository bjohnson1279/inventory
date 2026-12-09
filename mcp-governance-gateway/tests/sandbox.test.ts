import { execFileSync } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { PlanStore } from '../src/governance/planStore.js';
import {
  buildSandboxDockerArgs,
  createDockerSandboxRunner,
  type CommandExecutor,
} from '../src/sandbox/dockerRunner.js';
import { parseJUnitXml } from '../src/sandbox/junit.js';
import { SANDBOX_TARGETS } from '../src/sandbox/targets.js';
import { preparePatchedWorktree, WorktreePatchError } from '../src/sandbox/worktree.js';

describe('JUnit XML Artifact Parser', () => {
  it('parses pytest JUnit XML with passing and failing test cases', () => {
    const xml = `<?xml version="1.0" encoding="utf-8"?>
<testsuites>
  <testsuite name="pytest" errors="0" failures="1" skipped="1" tests="4" time="1.234">
    <testcase classname="tests.harness.test_canonical" name="test_ok_1" time="0.2" />
    <testcase classname="tests.harness.test_canonical" name="test_ok_2" time="0.3" />
    <testcase classname="tests.harness.test_canonical" name="test_skip" time="0.0"><skipped /></testcase>
    <testcase classname="tests.harness.test_canonical" name="test_drift" time="0.7">
      <failure message="AssertionError: expected 200 got 500">stack trace</failure>
    </testcase>
  </testsuite>
</testsuites>`;

    const summary = parseJUnitXml(xml);
    expect(summary.tests).toBe(4);
    expect(summary.passed).toBe(2);
    expect(summary.failures).toBe(1);
    expect(summary.skipped).toBe(1);
    expect(summary.durationSec).toBe(1.234);
    expect(summary.failedCases).toHaveLength(1);
    expect(summary.failedCases[0]!.name).toBe('test_drift');
    expect(summary.failedCases[0]!.message).toContain('expected 200 got 500');
  });
});

describe('Ephemeral Git Worktree Manager', () => {
  const tempRepos: string[] = [];

  function initTempGitRepo(): string {
    const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'mcp-git-test-'));
    tempRepos.push(dir);
    execFileSync('git', ['init'], { cwd: dir, windowsHide: true });
    execFileSync('git', ['config', 'user.email', 'test@inventory.local'], { cwd: dir, windowsHide: true });
    execFileSync('git', ['config', 'user.name', 'Inventory Test'], { cwd: dir, windowsHide: true });
    fs.writeFileSync(path.join(dir, 'hello.txt'), 'line1\nline2\n', 'utf8');
    execFileSync('git', ['add', 'hello.txt'], { cwd: dir, windowsHide: true });
    execFileSync('git', ['commit', '-m', 'initial'], { cwd: dir, windowsHide: true });
    return dir;
  }

  afterEach(() => {
    while (tempRepos.length > 0) {
      const dir = tempRepos.pop();
      if (dir) fs.rmSync(dir, { recursive: true, force: true });
    }
  });

  it('applies a registered unified diff in an isolated worktree without mutating primary repo', async () => {
    const repoRoot = initTempGitRepo();
    const diff = [
      '--- a/hello.txt',
      '+++ b/hello.txt',
      '@@ -1,2 +1,2 @@',
      ' line1',
      '-line2',
      '+line2_patched',
      '',
    ].join('\n');

    const lease = await preparePatchedWorktree({
      repoRoot,
      runId: 'run123',
      unifiedDiff: diff,
    });

    try {
      expect(fs.readFileSync(path.join(lease.worktreeDir, 'hello.txt'), 'utf8')).toContain(
        'line2_patched',
      );
      // Primary checkout remains completely untouched
      expect(fs.readFileSync(path.join(repoRoot, 'hello.txt'), 'utf8')).toBe('line1\nline2\n');
    } finally {
      await lease.cleanup();
    }

    expect(fs.existsSync(lease.worktreeDir)).toBe(false);
  });

  it('rejects a corrupt diff with WorktreePatchError and cleans up worktree', async () => {
    const repoRoot = initTempGitRepo();
    await expect(
      preparePatchedWorktree({
        repoRoot,
        runId: 'badpatch',
        unifiedDiff: '--- a/hello.txt\n+++ b/hello.txt\n@@ -1,1 +1,1 @@\n-nonexistent\n+boom\n',
      }),
    ).rejects.toThrow(WorktreePatchError);
  });
});

describe('Docker Sandbox Runner & Security Hardening', () => {
  it('constructs hardened non-root Docker arguments with network=none for non-DB targets', () => {
    const args = buildSandboxDockerArgs({
      containerName: 'mcp-sbx-abc',
      image: 'inventory-mcp-sandbox:local',
      spec: SANDBOX_TARGETS['lint-schemas'],
      worktreeDir: '/tmp/wt',
      artifactsDir: '/tmp/art',
      command: SANDBOX_TARGETS['lint-schemas'].command,
    });

    expect(args).toContain('--user');
    expect(args).toContain('10001:10001');
    expect(args).toContain('--cap-drop=ALL');
    expect(args).toContain('no-new-privileges:true');
    expect(args).toContain('--read-only');
    expect(args).toContain('--network');
    expect(args[args.indexOf('--network') + 1]).toBe('none');
    expect(args.join(' ')).not.toContain('docker.sock');
  });

  it('orchestrates isolated PG16 sidecar, parses JUnit XML, and tears down resources unconditionally', async () => {
    const tempArtDir = fs.mkdtempSync(path.join(os.tmpdir(), 'mcp-art-mock-'));
    const cleanupSpy = vi.fn().mockResolvedValue(undefined);
    const recordedCalls: string[][] = [];

    const mockExecutor: CommandExecutor = vi.fn(async (_file, args) => {
      recordedCalls.push(args);

      // Simulate container writing junit.xml when `docker run` runs the sandbox image
      if (args[0] === 'run' && args.includes('inventory-mcp-sandbox:local')) {
        fs.writeFileSync(
          path.join(tempArtDir, 'junit.xml'),
          '<testsuites><testsuite tests="3" failures="0" errors="0" skipped="0" time="0.5"></testsuite></testsuites>',
          'utf8',
        );
      }

      return { exitCode: 0, stdout: '3 passed in 0.50s', stderr: '', timedOut: false };
    });

    const planStore = new PlanStore();
    const plan = planStore.register({
      title: 'Fix canonical database contract',
      rationale: 'Aligns shared ledger timestamp precision with PG16.',
      targetFiles: ['tests/database/test_shared_ledger_compat.py'],
      unifiedDiff: '+assert True\n',
    });

    const runner = createDockerSandboxRunner({
      executor: mockExecutor,
      worktreeFactory: async ({ runId }) => ({
        runId,
        worktreeDir: tempArtDir,
        artifactsDir: tempArtDir,
        baseSha: 'deadbeef1234',
        cleanup: cleanupSpy,
      }),
    });

    try {
      const result = await runner(
        { planId: plan.planId, target: 'database-contracts', includeBrowserE2E: false },
        plan,
        { traceId: 'tr_sbx', transport: 'http' },
      );

      expect(result['passed']).toBe(true);
      expect(result['postgresSidecar']).toBe(true);
      expect((result['junit'] as { passed: number }).passed).toBe(3);

      // Verify internal network created, PG16 started, pg_isready polled, sandbox executed, and everything removed
      expect(recordedCalls.some((c) => c[0] === 'network' && c[1] === 'create' && c.includes('--internal'))).toBe(true);
      expect(recordedCalls.some((c) => c[0] === 'run' && c.includes('postgres:16-alpine'))).toBe(true);
      expect(recordedCalls.some((c) => c[0] === 'exec' && c.includes('pg_isready'))).toBe(true);
      expect(recordedCalls.some((c) => c[0] === 'network' && c[1] === 'rm')).toBe(true);
      expect(cleanupSpy).toHaveBeenCalledTimes(1);
    } finally {
      fs.rmSync(tempArtDir, { recursive: true, force: true });
    }
  });
});
