// Rough timing of the MCP library's work per request, to find what costs computing time.
import { McpServer, createMcpHandler, fromJsonSchema } from "@modelcontextprotocol/server";
import { z } from "zod";

function zodServer() {
  const s = new McpServer({ name: "b", version: "1" }, { instructions: "x".repeat(1500) });
  for (let i = 0; i < 9; i++) {
    s.registerTool(`tool_${i}`, {
      description: "d".repeat(400),
      inputSchema: {
        title: z.string().min(1).max(200).describe("A short title."),
        brief: z.object({ summary: z.string().default("").describe("s"), goal: z.string().default("").describe("g"),
          decisions_so_far: z.array(z.string()).default([]).describe("d"), open_questions: z.array(z.string()).default([]).describe("o"),
          constraints: z.array(z.string()).default([]).describe("c") }).describe("b"),
        documents: z.array(z.object({ name: z.string(), content: z.string() })).optional(),
        focus: z.string().default(""), max_rounds: z.number().int().min(1).max(4).optional(),
      },
    }, async () => ({ content: [{ type: "text", text: "ok" }] }));
  }
  return s;
}
const req = (body) => new Request("http://localhost/mcp", { method: "POST", headers: { "Content-Type": "application/json", Accept: "application/json, text/event-stream", "MCP-Protocol-Version": "2025-06-18" }, body: JSON.stringify(body) });
async function time(label, factory, body, n = 200) {
  const h = createMcpHandler(factory);
  for (let i = 0; i < 20; i++) await (await h.fetch(req(body))).text();
  const t = performance.now();
  for (let i = 0; i < n; i++) await (await h.fetch(req(body))).text();
  console.log(label, ((performance.now() - t) / n).toFixed(2), "ms per request");
}
const list = { jsonrpc: "2.0", id: 1, method: "tools/list", params: {} };
const callT = { jsonrpc: "2.0", id: 2, method: "tools/call", params: { name: "tool_0", arguments: { title: "t", brief: { summary: "s" } } } };
await time("zod, tools/list:", zodServer, list);
await time("zod, tools/call:", zodServer, callT);
let cached;
await time("zod, factory only (new server each time, no request):", () => zodServer(), { jsonrpc: "2.0", id: 3, method: "ping" });

// Variant A: zod schemas built once, reused by every server.
const shared = {
  title: z.string().min(1).max(200).describe("A short title."),
  brief: z.object({ summary: z.string().default("").describe("s"), goal: z.string().default("").describe("g"),
    decisions_so_far: z.array(z.string()).default([]).describe("d"), open_questions: z.array(z.string()).default([]).describe("o"),
    constraints: z.array(z.string()).default([]).describe("c") }).describe("b"),
  documents: z.array(z.object({ name: z.string(), content: z.string() })).optional(),
  focus: z.string().default(""), max_rounds: z.number().int().min(1).max(4).optional(),
};
function sharedServer() {
  const s = new McpServer({ name: "b", version: "1" }, { instructions: "x".repeat(1500) });
  for (let i = 0; i < 9; i++) s.registerTool(`tool_${i}`, { description: "d".repeat(400), inputSchema: shared }, async () => ({ content: [{ type: "text", text: "ok" }] }));
  return s;
}
await time("shared zod, tools/list:", sharedServer, list);
await time("shared zod, tools/call:", sharedServer, callT);
await time("shared zod, ping:", sharedServer, { jsonrpc: "2.0", id: 3, method: "ping" });

// Variant B: plain JSON schema, built once.
const json = fromJsonSchema({ type: "object", properties: {
  title: { type: "string", minLength: 1, maxLength: 200, description: "A short title." },
  brief: { type: "object", description: "b", properties: { summary: { type: "string", default: "" }, goal: { type: "string", default: "" },
    decisions_so_far: { type: "array", items: { type: "string" } }, open_questions: { type: "array", items: { type: "string" } }, constraints: { type: "array", items: { type: "string" } } } },
  documents: { type: "array", items: { type: "object", properties: { name: { type: "string" }, content: { type: "string" } }, required: ["name", "content"] } },
  focus: { type: "string" }, max_rounds: { type: "integer", minimum: 1, maximum: 4 } }, required: ["title", "brief"] });
function jsonServer() {
  const s = new McpServer({ name: "b", version: "1" }, { instructions: "x".repeat(1500) });
  for (let i = 0; i < 9; i++) s.registerTool(`tool_${i}`, { description: "d".repeat(400), inputSchema: json }, async () => ({ content: [{ type: "text", text: "ok" }] }));
  return s;
}
await time("json schema, tools/list:", jsonServer, list);
await time("json schema, tools/call:", jsonServer, callT);
await time("json schema, ping:", jsonServer, { jsonrpc: "2.0", id: 3, method: "ping" });
