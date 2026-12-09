import { Client } from '@modelcontextprotocol/sdk/client/index.js';
import { SSEClientTransport } from '@modelcontextprotocol/sdk/client/sse.js';
import { InMemoryTransport } from '@modelcontextprotocol/sdk/inMemory.js';
import { afterEach, describe, expect, it } from 'vitest';
import { ToolRegistry } from '../src/mcp/registry.js';
import { createMcpGatewayServer } from '../src/mcp/server.js';
import { buildServer } from '../src/server.js';

describe('MCP SDK Protocol (InMemoryTransport)', () => {
  it('lists all 4 governance tools with JSON schemas', async () => {
    const registry = new ToolRegistry();
    const server = createMcpGatewayServer(registry, 'stdio');
    const client = new Client({ name: 'vitest-mcp-client', version: '1.0.0' });

    const [clientTransport, serverTransport] = InMemoryTransport.createLinkedPair();
    await Promise.all([server.connect(serverTransport), client.connect(clientTransport)]);

    const { tools } = await client.listTools();
    const names = tools.map((t) => t.name).sort();
    expect(names).toEqual([
      'inspect_ci_failures',
      'propose_patch_plan',
      'read_repo_file',
      'run_conformance_suite',
    ]);

    for (const tool of tools) {
      expect(tool.inputSchema).toBeDefined();
      expect(tool.inputSchema.type).toBe('object');
    }

    await client.close();
    await server.close();
  });

  it('enforces dry-run plan registration before run_conformance_suite and blocks RING_2 payloads', async () => {
    const registry = new ToolRegistry({
      adapters: {
        runConformanceSuite: async (input, plan) => ({
          planId: plan.planId,
          target: input.target,
          passed: true,
          exitCode: 0,
        }),
      },
    });
    const server = createMcpGatewayServer(registry, 'stdio');
    const client = new Client({ name: 'vitest-mcp-client', version: '1.0.0' });

    const [clientTransport, serverTransport] = InMemoryTransport.createLinkedPair();
    await Promise.all([server.connect(serverTransport), client.connect(clientTransport)]);

    // 1. Blocked adversarial patch
    const blocked = await client.callTool({
      name: 'propose_patch_plan',
      arguments: {
        title: 'Bypass typecheck',
        rationale: 'Adds ts-ignore to pass build.',
        targetFiles: ['js-ddd-inventory/src/index.ts'],
        unifiedDiff: '+// @ts-ignore\n+export const x = 1;\n',
      },
    });
    expect(blocked.isError).toBe(true);
    const blockedPayload = JSON.parse(
      (blocked.content as Array<{ type: string; text: string }>)[0]!.text,
    );
    expect(blockedPayload.errorCode).toBe('POLICY_BLOCKED');
    expect(blockedPayload.policy.ring).toBe('RING_2_BLOCKED');

    // 2. Valid dry-run plan registration
    const proposed = await client.callTool({
      name: 'propose_patch_plan',
      arguments: {
        title: 'Fix canonical schema drift',
        rationale: 'Aligns OpenAPI field name with canonical PG16 schema.',
        targetFiles: ['scripts/lint_schema_drift.py'],
        unifiedDiff: '--- a/scripts/lint_schema_drift.py\n+++ b/scripts/lint_schema_drift.py\n@@ -1 +1 @@\n-a = 1\n+a = 2\n',
      },
    });
    expect(proposed.isError).toBe(false);
    const proposedPayload = JSON.parse(
      (proposed.content as Array<{ type: string; text: string }>)[0]!.text,
    );
    const planId = proposedPayload.data.planId as string;
    expect(planId).toMatch(/^plan_/);

    // 3. Execute conformance suite using the registered planId
    const ran = await client.callTool({
      name: 'run_conformance_suite',
      arguments: {
        planId,
        target: 'lint-schemas',
      },
    });
    expect(ran.isError).toBe(false);
    const ranPayload = JSON.parse(
      (ran.content as Array<{ type: string; text: string }>)[0]!.text,
    );
    expect(ranPayload.data.planId).toBe(planId);
    expect(ranPayload.data.target).toBe('lint-schemas');

    await client.close();
    await server.close();
  });
});

describe('Fastify HTTP & SSE Transport', () => {
  const closers: Array<() => Promise<void>> = [];

  afterEach(async () => {
    while (closers.length > 0) {
      const fn = closers.pop();
      if (fn) await fn();
    }
  });

  it('serves /health, /mcp/tools, and /mcp/execute with policy enforcement', async () => {
    const { app } = buildServer();
    closers.push(() => app.close());

    const health = await app.inject({ method: 'GET', url: '/health' });
    expect(health.statusCode).toBe(200);
    expect(health.json().status).toBe('ok');

    const tools = await app.inject({ method: 'GET', url: '/mcp/tools' });
    expect(tools.statusCode).toBe(200);
    expect(tools.json().tools).toHaveLength(4);

    const blocked = await app.inject({
      method: 'POST',
      url: '/mcp/execute',
      payload: {
        toolName: 'read_repo_file',
        arguments: { path: '../../.env' },
      },
    });
    expect(blocked.statusCode).toBe(403);
    expect(blocked.json().errorCode).toBe('POLICY_BLOCKED');

    const missingPlan = await app.inject({
      method: 'POST',
      url: '/mcp/execute',
      payload: {
        toolName: 'run_conformance_suite',
        arguments: {
          planId: 'plan_12345678-1234-1234-1234-1234567890ab',
          target: 'database-contracts',
        },
      },
    });
    expect(missingPlan.statusCode).toBe(404);
    expect(missingPlan.json().errorCode).toBe('PLAN_NOT_FOUND');
  });

  it('connects a native MCP SSEClientTransport to /mcp/sse and executes tools', async () => {
    const { app } = buildServer();
    const address = await app.listen({ port: 0, host: '127.0.0.1' });
    closers.push(() => app.close());

    const transport = new SSEClientTransport(new URL(`${address}/mcp/sse`));
    const client = new Client({ name: 'vitest-sse-client', version: '1.0.0' });
    closers.push(async () => {
      await client.close().catch(() => undefined);
    });

    await client.connect(transport);

    const { tools } = await client.listTools();
    expect(tools.map((t) => t.name)).toContain('inspect_ci_failures');

    const res = await client.callTool({
      name: 'inspect_ci_failures',
      arguments: { repo: 'inventory', branch: 'main' },
    });
    expect(res.isError).toBe(false);
    const payload = JSON.parse((res.content as Array<{ type: string; text: string }>)[0]!.text);
    expect(payload.ok).toBe(true);
    expect(payload.policy.ring).toBe('RING_0_READ_ONLY');
    expect(payload.data.repo).toBe('bjohnson1279/inventory');
  });
});
