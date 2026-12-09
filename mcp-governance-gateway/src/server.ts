import { pathToFileURL } from 'node:url';
import Fastify, { type FastifyInstance } from 'fastify';
import { ToolRegistry } from './mcp/registry.js';
import { GATEWAY_SERVER_INFO } from './mcp/server.js';
import { mcpExecuteRequestSchema } from './schemas/tools.js';
import { registerMcpSseRoutes } from './transports/sse.js';

export interface BuildServerOptions {
  registry?: ToolRegistry;
  logger?: boolean;
}

export function buildServer(options?: BuildServerOptions): {
  app: FastifyInstance;
  registry: ToolRegistry;
} {
  const registry = options?.registry ?? new ToolRegistry();
  const app = Fastify({
    logger: options?.logger ?? false,
  });

  const sseState = registerMcpSseRoutes(app, registry);

  app.get('/health', async () => {
    return {
      status: 'ok',
      service: GATEWAY_SERVER_INFO.name,
      version: GATEWAY_SERVER_INFO.version,
      registeredPlans: registry.planStore.size(),
      activeSseSessions: sseState.activeSessionCount(),
      transports: ['stdio', 'sse', 'http'],
      timestamp: new Date().toISOString(),
    };
  });

  app.get('/mcp/tools', async () => {
    return {
      tools: registry.listTools(),
    };
  });

  app.post('/mcp/execute', async (request, reply) => {
    const parsedEnvelope = mcpExecuteRequestSchema.safeParse(request.body);
    if (!parsedEnvelope.success) {
      return reply.status(400).send({
        ok: false,
        errorCode: 'INVALID_REQUEST',
        message: 'Request body must include a valid toolName and arguments object',
        issues: parsedEnvelope.error.issues,
      });
    }

    const { toolName, arguments: args, traceId } = parsedEnvelope.data;
    const result = await registry.execute(toolName, args, {
      ...(traceId !== undefined ? { traceId } : {}),
      transport: 'http',
    });

    return reply.status(result.statusCode).send(result);
  });

  return { app, registry };
}

async function main(): Promise<void> {
  const port = Number(process.env['PORT'] ?? 4040);
  const host = process.env['HOST'] ?? '127.0.0.1';
  const { app } = buildServer({ logger: true });

  await app.listen({ port, host });
}

const isMainModule =
  process.argv[1] !== undefined &&
  import.meta.url === pathToFileURL(process.argv[1]).href;

if (isMainModule) {
  main().catch((err) => {
    console.error('[mcp-governance-gateway] Fatal startup error:', err);
    process.exit(1);
  });
}
