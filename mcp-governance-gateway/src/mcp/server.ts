import { Server } from '@modelcontextprotocol/sdk/server/index.js';
import {
  CallToolRequestSchema,
  ListToolsRequestSchema,
} from '@modelcontextprotocol/sdk/types.js';
import type { ToolRegistry } from './registry.js';

export const GATEWAY_SERVER_INFO = {
  name: 'inventory-mcp-governance-gateway',
  version: '0.1.0',
} as const;

export function createMcpGatewayServer(
  registry: ToolRegistry,
  transportKind: 'stdio' | 'sse' = 'stdio',
): Server {
  const server = new Server(GATEWAY_SERVER_INFO, {
    capabilities: {
      tools: {},
    },
  });

  server.setRequestHandler(ListToolsRequestSchema, async () => {
    const tools = registry.listTools().map((tool) => ({
      name: tool.name,
      description: `[${tool.capabilityRing}] ${tool.description}`,
      inputSchema: tool.inputSchema,
    }));
    return { tools };
  });

  server.setRequestHandler(CallToolRequestSchema, async (request) => {
    const toolName = request.params.name;
    const rawArgs = (request.params.arguments ?? {}) as Record<string, unknown>;

    const result = await registry.execute(toolName, rawArgs, {
      transport: transportKind,
    });

    if (!result.ok) {
      return {
        isError: true,
        content: [
          {
            type: 'text' as const,
            text: JSON.stringify(result, null, 2),
          },
        ],
      };
    }

    return {
      isError: false,
      content: [
        {
          type: 'text' as const,
          text: JSON.stringify(result, null, 2),
        },
      ],
    };
  });

  return server;
}
