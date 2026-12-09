import { trace, type Tracer } from '@opentelemetry/api';
import {
  BasicTracerProvider,
  ConsoleSpanExporter,
  InMemorySpanExporter,
  SimpleSpanProcessor,
  type SpanExporter,
} from '@opentelemetry/sdk-trace-base';

export const TELEMETRY_SCOPE = 'inventory-mcp-governance-gateway';
export const TELEMETRY_VERSION = '0.1.0';

let activeProvider: BasicTracerProvider | null = null;

export interface TelemetryHandle {
  provider: BasicTracerProvider;
  tracer: Tracer;
  exporter: SpanExporter;
  shutdown: () => Promise<void>;
}

export function initTelemetry(options?: {
  exporter?: SpanExporter;
  enableConsole?: boolean;
}): TelemetryHandle {
  const exporter =
    options?.exporter ??
    (options?.enableConsole ? new ConsoleSpanExporter() : new InMemorySpanExporter());

  const provider = new BasicTracerProvider({
    spanProcessors: [new SimpleSpanProcessor(exporter)],
  });
  trace.setGlobalTracerProvider(provider);
  activeProvider = provider;

  return {
    provider,
    tracer: provider.getTracer(TELEMETRY_SCOPE, TELEMETRY_VERSION),
    exporter,
    shutdown: async () => {
      await provider.shutdown();
      if (activeProvider === provider) {
        activeProvider = null;
      }
    },
  };
}

export function getGatewayTracer(): Tracer {
  if (activeProvider) {
    return activeProvider.getTracer(TELEMETRY_SCOPE, TELEMETRY_VERSION);
  }
  return trace.getTracer(TELEMETRY_SCOPE, TELEMETRY_VERSION);
}
