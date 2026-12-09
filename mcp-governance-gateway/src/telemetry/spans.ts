import { SpanStatusCode, type Attributes, type Span } from '@opentelemetry/api';
import { getGatewayTracer } from './otel.js';

export async function withGatewaySpan<T>(
  spanName: 'mcp.tool.call' | 'mcp.policy.evaluate' | 'mcp.sandbox.run',
  attributes: Attributes,
  fn: (span: Span) => Promise<T>,
): Promise<T> {
  const tracer = getGatewayTracer();
  return tracer.startActiveSpan(spanName, { attributes }, async (span) => {
    try {
      const result = await fn(span);
      span.setStatus({ code: SpanStatusCode.OK });
      return result;
    } catch (err) {
      span.recordException(err instanceof Error ? err : new Error(String(err)));
      span.setStatus({
        code: SpanStatusCode.ERROR,
        message: err instanceof Error ? err.message : String(err),
      });
      throw err;
    } finally {
      span.end();
    }
  });
}

export function recordPolicySpan(params: {
  toolName: string;
  traceId: string;
  ring: string;
  allowed: boolean;
  ruleIds: string[];
}): void {
  const tracer = getGatewayTracer();
  const span = tracer.startSpan('mcp.policy.evaluate', {
    attributes: {
      'mcp.tool.name': params.toolName,
      'mcp.trace_id': params.traceId,
      'policy.ring': params.ring,
      'policy.allowed': params.allowed,
      'policy.rule_ids': params.ruleIds.join(','),
    },
  });
  span.setStatus({
    code: params.allowed ? SpanStatusCode.OK : SpanStatusCode.ERROR,
    ...(params.allowed ? {} : { message: `Blocked by ${params.ruleIds.join(', ')}` }),
  });
  span.end();
}
