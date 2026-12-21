// /agent/mcp: the same tools for always-on agents (OpenClaw and other MCP clients without a chat window), signed in
// with an agent key from the Settings page instead of the chat apps' sign-in. Every call stands on its own, as on
// /mcp. The key decides the side the agent plays; it never reaches the tools.

export const AGENT_PATH = "/agent/mcp";
const SIDE_NAME = { claude: "Claude", gpt: "ChatGPT" } as const;
const NO_AGENT_KEY = "This agent key is wrong or was revoked. Make a new one on the board's Settings page (Agent keys) and give it to your agent.";

/** The board methods the agent address uses (the Durable Object stub has them). */
export type AgentBoard = {
  agentKeyFor(key: string): Promise<{ id: number; name: string; side: "claude" | "gpt" } | null>;
  fetch(request: Request): Promise<Response>;
};

const refuse = (status: number, error: string) => new Response(JSON.stringify({ error }), {
  status, headers: { "Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store", ...(status === 401 ? { "WWW-Authenticate": 'Bearer realm="ringkeeper-board"' } : {}) },
});

export async function agentMcp(request: Request, passwordSet: boolean, board: AgentBoard, origin: string): Promise<Response> {
  if (!passwordSet) return refuse(503, "This board has no password yet, so it takes no agents. Set BOARD_PASSWORD in Cloudflare first.");
  const key = (request.headers.get("Authorization") ?? "").replace(/^Bearer\s+/i, "").trim();
  const agent = key ? await board.agentKeyFor(key) : null;
  if (!agent) return refuse(401, NO_AGENT_KEY);
  const headers = new Headers(request.headers);
  for (const h of ["Authorization", "Cookie", "x-openai-session", "x-board-props", "x-board-origin"]) headers.delete(h);
  headers.set("x-board-props", JSON.stringify({ app: SIDE_NAME[agent.side], clientId: `agent-key:${agent.id}`, key: agent.side, agent: agent.name }));
  headers.set("x-board-origin", origin);
  const url = new URL(request.url);
  url.pathname = "/mcp";
  return board.fetch(new Request(url, new Request(request, { headers })));
}
