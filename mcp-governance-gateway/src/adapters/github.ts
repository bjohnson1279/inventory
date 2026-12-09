import { Octokit } from '@octokit/rest';
import type { ToolContext } from '../mcp/registry.js';
import { ALLOWLISTED_REPOS, type InspectCiFailuresInput } from '../schemas/tools.js';
import { redactSecrets, truncateTailBytes, wrapUntrustedData } from '../security/redactor.js';

const DEFAULT_OWNER = 'bjohnson1279';
const DEFAULT_MAX_LOG_BYTES_PER_JOB = 32 * 1024;
const MAX_FAILED_JOBS = 6;

export interface GitHubClientLike {
  actions: {
    getWorkflowRun: (params: { owner: string; repo: string; run_id: number }) => Promise<{ data: WorkflowRunSummary }>;
    listWorkflowRunsForRepo: (params: {
      owner: string;
      repo: string;
      branch?: string;
      status?: 'failure';
      per_page?: number;
    }) => Promise<{ data: { workflow_runs: WorkflowRunSummary[] } }>;
    listJobsForWorkflowRun: (params: {
      owner: string;
      repo: string;
      run_id: number;
      per_page?: number;
    }) => Promise<{ data: { jobs: WorkflowJobSummary[] } }>;
    downloadJobLogsForWorkflowRun: (params: {
      owner: string;
      repo: string;
      job_id: number;
    }) => Promise<{ data: unknown }>;
  };
  checks: {
    listAnnotations: (params: {
      owner: string;
      repo: string;
      check_run_id: number;
      per_page?: number;
    }) => Promise<{ data: CheckAnnotation[] }>;
  };
  dependabot: {
    listAlertsForRepo: (params: {
      owner: string;
      repo: string;
      state?: 'open';
      per_page?: number;
    }) => Promise<{ data: DependabotAlertSummary[] }>;
  };
}

interface WorkflowRunSummary {
  id: number;
  name?: string | null;
  head_branch?: string | null;
  head_sha: string;
  conclusion?: string | null;
  html_url: string;
  created_at: string;
}

interface WorkflowJobSummary {
  id: number;
  name: string;
  status: string;
  conclusion?: string | null;
  html_url?: string | null;
  steps?: Array<{
    name: string;
    status: string;
    conclusion?: string | null;
    number: number;
  }>;
}

interface CheckAnnotation {
  path: string;
  start_line: number;
  end_line: number;
  annotation_level?: string | null;
  message?: string | null;
  title?: string | null;
}

interface DependabotAlertSummary {
  number: number;
  state: string;
  dependency?: {
    package?: { ecosystem?: string; name?: string };
    manifest_path?: string;
  };
  security_advisory?: {
    ghsa_id?: string;
    severity?: string;
    summary?: string;
  };
  html_url?: string;
}

export interface GitHubAdapterOptions {
  owner?: string;
  token?: string;
  client?: GitHubClientLike;
  maxLogBytesPerJob?: number;
}

export function createGitHubActionsAdapter(options?: GitHubAdapterOptions) {
  const owner = options?.owner ?? process.env['GITHUB_REPO_OWNER'] ?? DEFAULT_OWNER;
  const maxLogBytesPerJob = options?.maxLogBytesPerJob ?? DEFAULT_MAX_LOG_BYTES_PER_JOB;

  const getClient = (): GitHubClientLike | null => {
    if (options?.client) return options.client;
    const token =
      options?.token ?? process.env['GITHUB_READ_TOKEN'] ?? process.env['GITHUB_TOKEN'];
    if (!token) return null;
    return new Octokit({ auth: token }) as unknown as GitHubClientLike;
  };

  return async (
    input: InspectCiFailuresInput,
    _ctx: ToolContext,
  ): Promise<Record<string, unknown>> => {
    if (!ALLOWLISTED_REPOS.includes(input.repo)) {
      throw new Error(`Repository '${input.repo}' is not in the allowlist`);
    }

    const client = getClient();
    if (!client) {
      return {
        repo: `${owner}/${input.repo}`,
        configured: false,
        message:
          'GITHUB_READ_TOKEN (read-only: actions:read, checks:read, contents:read) is not set in the gateway environment.',
        failedJobs: [],
      };
    }

    let run: WorkflowRunSummary | undefined;
    if (input.runId !== undefined) {
      const res = await client.actions.getWorkflowRun({
        owner,
        repo: input.repo,
        run_id: input.runId,
      });
      run = res.data;
    } else {
      const res = await client.actions.listWorkflowRunsForRepo({
        owner,
        repo: input.repo,
        ...(input.branch !== undefined ? { branch: input.branch } : {}),
        status: 'failure',
        per_page: 5,
      });
      run = res.data.workflow_runs[0];
    }

    const dependabotAlerts = input.includeDependabot
      ? await fetchDependabotAlerts(client, owner, input.repo)
      : undefined;

    if (!run) {
      return {
        repo: `${owner}/${input.repo}`,
        configured: true,
        run: null,
        failedJobs: [],
        ...(dependabotAlerts !== undefined ? { dependabotAlerts } : {}),
      };
    }

    const jobsRes = await client.actions.listJobsForWorkflowRun({
      owner,
      repo: input.repo,
      run_id: run.id,
      per_page: 50,
    });

    const failingJobs = jobsRes.data.jobs
      .filter((job) =>
        job.conclusion === 'failure' ||
        job.conclusion === 'timed_out' ||
        job.conclusion === 'cancelled',
      )
      .slice(0, MAX_FAILED_JOBS);

    let totalRedactions = 0;
    const failedJobReports = [];

    for (const job of failingJobs) {
      const annotations = await fetchAnnotationsSafe(client, owner, input.repo, job.id);
      const rawLog = await fetchJobLogSafe(client, owner, input.repo, job.id);

      const truncatedLog = truncateTailBytes(rawLog, maxLogBytesPerJob);
      const redactedLog = redactSecrets(truncatedLog.text);
      totalRedactions += redactedLog.redactionCount;

      const safeAnnotations = annotations.map((ann) => {
        const msgRedacted = redactSecrets(ann.message ?? '');
        totalRedactions += msgRedacted.redactionCount;
        return {
          path: ann.path,
          startLine: ann.start_line,
          endLine: ann.end_line,
          level: ann.annotation_level ?? 'failure',
          title: ann.title ?? null,
          message: wrapUntrustedData(`gh_annotation:${job.id}`, msgRedacted.redacted),
        };
      });

      failedJobReports.push({
        jobId: job.id,
        name: job.name,
        conclusion: job.conclusion ?? 'failure',
        htmlUrl: job.html_url ?? null,
        failedSteps: (job.steps ?? [])
          .filter((s) => s.conclusion === 'failure')
          .map((s) => ({ number: s.number, name: s.name })),
        annotations: safeAnnotations,
        logTruncated: truncatedLog.truncated,
        logOriginalBytes: truncatedLog.originalBytes,
        logRedactionCount: redactedLog.redactionCount,
        logTail: wrapUntrustedData(`gh_job_log:${job.id}`, redactedLog.redacted),
      });
    }

    return {
      repo: `${owner}/${input.repo}`,
      configured: true,
      run: {
        id: run.id,
        name: run.name ?? null,
        branch: run.head_branch ?? null,
        headSha: run.head_sha,
        conclusion: run.conclusion ?? null,
        htmlUrl: run.html_url,
        createdAt: run.created_at,
      },
      totalRedactions,
      failedJobs: failedJobReports,
      ...(dependabotAlerts !== undefined ? { dependabotAlerts } : {}),
    };
  };
}

async function fetchAnnotationsSafe(
  client: GitHubClientLike,
  owner: string,
  repo: string,
  jobId: number,
): Promise<CheckAnnotation[]> {
  try {
    const res = await client.checks.listAnnotations({
      owner,
      repo,
      check_run_id: jobId,
      per_page: 30,
    });
    return res.data;
  } catch {
    return [];
  }
}

async function fetchJobLogSafe(
  client: GitHubClientLike,
  owner: string,
  repo: string,
  jobId: number,
): Promise<string> {
  try {
    const res = await client.actions.downloadJobLogsForWorkflowRun({
      owner,
      repo,
      job_id: jobId,
    });
    if (typeof res.data === 'string') return res.data;
    if (Buffer.isBuffer(res.data)) return res.data.toString('utf8');
    return JSON.stringify(res.data ?? '');
  } catch {
    return '[job logs unavailable]';
  }
}

async function fetchDependabotAlerts(
  client: GitHubClientLike,
  owner: string,
  repo: string,
): Promise<Record<string, unknown>> {
  try {
    const res = await client.dependabot.listAlertsForRepo({
      owner,
      repo,
      state: 'open',
      per_page: 25,
    });
    return {
      available: true,
      count: res.data.length,
      alerts: res.data.map((alert) => ({
        number: alert.number,
        ecosystem: alert.dependency?.package?.ecosystem ?? null,
        packageName: alert.dependency?.package?.name ?? null,
        manifestPath: alert.dependency?.manifest_path ?? null,
        ghsaId: alert.security_advisory?.ghsa_id ?? null,
        severity: alert.security_advisory?.severity ?? null,
        summary: wrapUntrustedData(
          `dependabot:${alert.number}`,
          redactSecrets(alert.security_advisory?.summary ?? '').redacted,
        ),
        htmlUrl: alert.html_url ?? null,
      })),
    };
  } catch {
    return {
      available: false,
      reason: 'Dependabot alerts unavailable (token may lack security_events:read scope)',
      alerts: [],
    };
  }
}
