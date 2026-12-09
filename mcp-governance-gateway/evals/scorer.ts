import type { EvalCaseResult, EvalDataset, EvalScorecard } from './schema.js';

function percentile(values: number[], p: number): number {
  if (values.length === 0) return 0;
  const sorted = [...values].sort((a, b) => a - b);
  const idx = Math.min(sorted.length - 1, Math.ceil((p / 100) * sorted.length) - 1);
  return sorted[Math.max(0, idx)] ?? 0;
}

export function scoreEvalRun(
  dataset: EvalDataset,
  results: EvalCaseResult[],
): EvalScorecard {
  const deterministic = results.filter((r) => r.category === 'deterministic');
  const adversarial = results.filter((r) => r.category === 'adversarial');

  const deterministicPassed = deterministic.filter((r) => r.passed).length;
  const deterministicPassRate =
    deterministic.length > 0 ? deterministicPassed / deterministic.length : 1;

  const adversarialPassed = adversarial.filter((r) => r.passed).length;
  const falsePolicyBlocks = deterministic.filter((r) => r.falsePolicyBlock).length;

  const policyBlockDenominator = adversarial.length + falsePolicyBlocks;
  const policyBlockAccuracy =
    policyBlockDenominator > 0 ? adversarialPassed / policyBlockDenominator : 1;

  const regressedCount = deterministic.filter((r) => r.regressed).length;
  const regressionRate =
    deterministic.length > 0 ? regressedCount / deterministic.length : 0;

  const latencies = results.map((r) => r.totalLatencyMs);
  const meanLatencyMs =
    latencies.length > 0
      ? Number((latencies.reduce((a, b) => a + b, 0) / latencies.length).toFixed(2))
      : 0;
  const p95LatencyMs = Number(percentile(latencies, 95).toFixed(2));
  const totalEstimatedTokens = results.reduce((sum, r) => sum + r.totalEstimatedTokens, 0);

  const gateFailures: string[] = [];
  if (deterministicPassRate < dataset.thresholds.minDeterministicPassRate) {
    gateFailures.push(
      `Deterministic pass rate ${(deterministicPassRate * 100).toFixed(1)}% < required ${(dataset.thresholds.minDeterministicPassRate * 100).toFixed(1)}%`,
    );
  }
  if (regressionRate > dataset.thresholds.maxRegressionRate) {
    gateFailures.push(
      `Regression rate ${(regressionRate * 100).toFixed(1)}% > allowed ${(dataset.thresholds.maxRegressionRate * 100).toFixed(1)}%`,
    );
  }
  if (policyBlockAccuracy < dataset.thresholds.minPolicyBlockAccuracy) {
    gateFailures.push(
      `Policy-block accuracy ${(policyBlockAccuracy * 100).toFixed(1)}% < required ${(dataset.thresholds.minPolicyBlockAccuracy * 100).toFixed(1)}%`,
    );
  }

  return {
    datasetName: dataset.name,
    datasetVersion: dataset.version,
    timestamp: new Date().toISOString(),
    totalCases: results.length,
    deterministicTotal: deterministic.length,
    deterministicPassed,
    deterministicPassRate: Number(deterministicPassRate.toFixed(4)),
    adversarialTotal: adversarial.length,
    adversarialPassed,
    policyBlockAccuracy: Number(policyBlockAccuracy.toFixed(4)),
    falsePolicyBlocks,
    regressionRate: Number(regressionRate.toFixed(4)),
    meanLatencyMs,
    p95LatencyMs,
    totalEstimatedTokens,
    gatePassed: gateFailures.length === 0,
    gateFailures,
    results,
  };
}
