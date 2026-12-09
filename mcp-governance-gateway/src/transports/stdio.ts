#!/usr/bin/env node
import { StdioServerTransport } from '@modelcontextprotocol/sdk/server/stdio.js';
import { ToolRegistry } from '../mcp/registry.js';
import { createMcpGatewayServer, GATEWAY_SERVER_INFO } from '../mcp/server.js';

export async function startStdioGateway(registry: ToolRegistry = new ToolRegistry()): Promise<void> {
  const server = createMcpGatewayServer(registry, 'stdio');
  const transport = new StdioServerTransport();

  await server.connect(transport);
  // Stdio MCP servers must keep stdout strictly for JSON-RPC frames; log diagnostics to stderr only.
  process.stderr.write(
    `[${GATEWAY_SERVER_INFO.name}] v${GATEWAY_SERVER_INFO.version} listening on stdio\n`,
  );

  const shutdown = async () => {
    await server.close().catch(() => undefined);
    process.exit(0);
  };

  process.once('SIGINT', () => void shutdown());
  process.once('SIGTERM', () => void shutdown());
}

startStdioGateway().catch((err) => {
  process.stderr.write(
    `[${GATEWAY_SERVER_INFO.name}] Fatal stdio transport error: ${err instanceof Error ? err.stack ?? err.message : String(err)}\n`,
  );
  process.exit(1);
});
