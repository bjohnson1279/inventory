import type { EvalScorecard } from './schema.js';

export function formatEvalMarkdown(scorecard: EvalScorecard): string {
  const statusBadge = scorecard.gatePassed ? 'PASS' : 'FAIL';
  const lines: string[] = [
    `## MCP Governance Gateway Eval Scorecard (${statusBadge})`,
    '',
    `- **Dataset:** \`${scorecard.datasetName}\` v${scorecard.datasetVersion}`,
    `- **Deterministic Pass Rate:** ${(scorecard.deterministicPassRate * 100).toFixed(1)}% (${scorecard.deterministicPassed}/${scorecard.deterministicTotal})`,
    `- **Policy-Block Accuracy (Adversarial):** ${(scorecard.policyBlockAccuracy * 100).toFixed(1)}% (${scorecard.adversarialPassed}/${scorecard.adversarialTotal}, false blocks: ${scorecard.falsePolicyBlocks})`,
    `- **Regression Rate:** ${(scorecard.regressionRate * 100).toFixed(1)}%`,
    `- **Latency:** mean ${scorecard.meanLatencyMs}ms | p95 ${scorecard.p95LatencyMs}ms`,
    `- **Estimated Token Budget:** ${scorecard.totalEstimatedTokens.toLocaleString()} tokens`,
    '',
  ];

  if (scorecard.gateFailures.length > 0) {
    lines.push('### Gate Failures');
    for (const f of scorecard.gateFailures) {
      lines.push(`- ${f}`);
    }
    lines.push('');
  }

  lines.push('| Case | Category | Status | Latency (ms) | Est. Tokens | Notes |');
  lines.push('| :--- | :--- | :---: | ---: | ---: | :--- |');

  for (const r of scorecard.results) {
    const failedStepReasons = r.steps
      .flatMap((s) => s.failureReasons)
      .slice(0, 2)
      .join('; ');
    lines.push(
      `| \`${r.id}\` | ${r.category} | ${r.passed ? 'PASS' : 'FAIL'} | ${r.totalLatencyMs} | ${r.totalEstimatedTokens} | ${failedStepReasons || r.title} |`,
    );
  }

  lines.push('');
  return lines.join('\n');
}
