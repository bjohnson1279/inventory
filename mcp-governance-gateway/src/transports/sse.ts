import type { FastifyInstance } from 'fastify';
import { SSEServerTransport } from '@modelcontextprotocol/sdk/server/sse.js';
import type { Server } from '@modelcontextprotocol/sdk/server/index.js';
import type { ToolRegistry } from '../mcp/registry.js';
import { createMcpGatewayServer } from '../mcp/server.js';

interface ActiveSseSession {
  transport: SSEServerTransport;
  server: Server;
}

export function registerMcpSseRoutes(
  app: FastifyInstance,
  registry: ToolRegistry,
): { activeSessionCount: () => number } {
  const sessions = new Map<string, ActiveSseSession>();

  app.get('/mcp/sse', async (request, reply) => {
    // Take over raw Node HTTP response so SSEServerTransport manages streaming headers.
    reply.hijack();

    const transport = new SSEServerTransport('/mcp/messages', reply.raw);
    const mcpServer = createMcpGatewayServer(registry, 'sse');
    const sessionId = transport.sessionId;

    sessions.set(sessionId, { transport, server: mcpServer });

    let closed = false;
    const closeSession = () => {
      if (closed) return;
      closed = true;
      sessions.delete(sessionId);
      void mcpServer.close().catch(() => undefined);
    };

    request.raw.once('close', closeSession);
    transport.onclose = () => {
      closed = true;
      sessions.delete(sessionId);
    };

    await mcpServer.connect(transport);
  });

  app.post('/mcp/messages', async (request, reply) => {
    const query = request.query as { sessionId?: string };
    const sessionId = query.sessionId;

    if (!sessionId) {
      return reply.status(400).send({
        error: 'MISSING_SESSION_ID',
        message: 'Query parameter sessionId is required for MCP SSE messages',
      });
    }

    const session = sessions.get(sessionId);
    if (!session) {
      return reply.status(404).send({
        error: 'UNKNOWN_SESSION_ID',
        message: `No active MCP SSE session found for sessionId '${sessionId}'`,
      });
    }

    reply.hijack();
    await session.transport.handlePostMessage(request.raw, reply.raw, request.body);
  });

  app.addHook('onClose', async () => {
    for (const { server } of sessions.values()) {
      await server.close().catch(() => undefined);
    }
    sessions.clear();
  });

  return {
    activeSessionCount: () => sessions.size,
  };
}
