// Always-on agents on the cloud board: agent keys, the /agent/mcp address and the done webhook. Ported from the
// Python board's tests/test_headless.py. Made-up names only; nothing is sent anywhere.
import { DatabaseSync } from "node:sqlite";
import { beforeEach, describe, expect, it } from "vitest";
import { BoardCore } from "../src/core";
import type { OutboxItem, Sql } from "../src/core";
import { agentMcp } from "../src/agent";
import type { AgentBoard } from "../src/agent";
import { sendWebhook, webhookPayload, webhookSettings } from "../src/webhook";
import { agentsCard } from "../src/web";
import { boardPages } from "../src/pages";
import type { BoardApi } from "../src/pages";
import { makeSession, makeTeammateSession } from "../src/session";

const BRIEF = {
  summary: "A made-up bakery wants more weekday orders. It gets 30 orders a week, nearly all of them on Saturday mornings.",
  goal: "Pick one change to test first and say why.",
  decisions_so_far: ["none yet"],
  open_questions: ["Which change brings the most orders?"],
  constraints: ["Budget under $300"],
};
const ORIGIN = "https://board.example.test";
const TOKEN = "made-up-hook-token-1234567890";

function memory(): { sql: Sql; db: DatabaseSync } {
  const db = new DatabaseSync(":memory:");
  return { db, sql: (q, ...args) => db.prepare(q).all(...(args as never[])) as Record<string, never>[] };
}

let t = 1_000_000;
let core: BoardCore;
let db: DatabaseSync;
beforeEach(() => {
  t = 1_000_000;
  const m = memory();
  db = m.db;
  core = new BoardCore(m.sql, () => t);
  core.useBase(ORIGIN);
});

const idOf = (text: string) => text.match(/(?:Live debate|Task session) (d[0-9a-f]{8})/)![1];
const turn = (agree: boolean) => `## Position\nOffer a weekday bundle first.\n\n## Evidence\n- 30 orders a week.\n\n## Objections\n- It may only move orders.\n\n## Alternatives\n- A loyalty card.\n\n## Open issues\n\n## Agree\n${agree ? "yes" : "no"}\n`;
const CONCLUSION = "## Decision\nOffer a weekday bundle first.\n\n## Reasoning\nCheapest.\n\n## Tradeoffs\nThe card waits.\n\n## Unresolved disagreements\nnone\n\n## Next steps\n- Price it.\n";

async function finishDebate(): Promise<string> {
  const id = idOf(core.openDebate("claude", { title: "Weekday orders", brief: BRIEF, maxRounds: 1, otherChat: "Bakery project" }));
  core.join("gpt", id, "", "");
  await core.waitForTurn("claude", id, 0);
  core.postTurn("claude", id, turn(true));
  core.postTurn("gpt", id, turn(true));
  core.postTurn("claude", id, CONCLUSION);
  core.postTurn("gpt", id, "## Verdict\nsign-off\n\n## Notes\nok\n");
  return id;
}
const hooks = () => core.dueOutbox().filter((i) => i.channel === "webhook");

describe("agent keys", () => {
  it("makes a key shown once, keeps only its hash, and knows its side", async () => {
    const key = await core.makeAgentKey("  OpenClaw   on the office PC ", "claude");
    expect(key).toMatch(/^rbk_[0-9a-f]{64}$/);
    const stored = db.prepare("SELECT * FROM agent_keys").all() as Record<string, unknown>[];
    expect(JSON.stringify(stored)).not.toContain(key.slice(4));
    expect(core.agentKeys()).toEqual([{ id: 1, name: "OpenClaw on the office PC", side: "claude", createdAt: t, lastUsedAt: null }]);
    expect((await core.agentKeyFor(key))?.side).toBe("claude");
    expect(core.agentKeys()[0].lastUsedAt).toBe(t);
  });

  it("refuses a key without a name or side, and a wrong or revoked key", async () => {
    await expect(core.makeAgentKey("  ", "claude")).rejects.toThrow("Give the agent a name");
    await expect(core.makeAgentKey("Agent", "gemini")).rejects.toThrow("Pick the side");
    const key = await core.makeAgentKey("Agent", "gpt");
    expect(await core.agentKeyFor("rbk_" + "0".repeat(64))).toBeNull();
    expect(await core.agentKeyFor(key.replace(/^rbk_/, "rkb_"))).toBeNull();
    expect(core.revokeAgentKey(1)).toBe(true);
    expect(core.revokeAgentKey(1)).toBe(false);
    expect(await core.agentKeyFor(key)).toBeNull();
    expect(core.agentKeys()).toEqual([]);
  });

  it("writes the last-used time at most once a minute", async () => {
    const key = await core.makeAgentKey("Agent", "gpt");
    await core.agentKeyFor(key);
    t += 30_000;
    await core.agentKeyFor(key);
    expect(core.agentKeys()[0].lastUsedAt).toBe(1_000_000);
    t += 31_000;
    await core.agentKeyFor(key);
    expect(core.agentKeys()[0].lastUsedAt).toBe(1_061_000);
  });
});

describe("the agent address", () => {
  const board = (calls: Request[]): AgentBoard => ({
    agentKeyFor: async (key) => (key === "rbk_good" ? { id: 7, name: "OpenClaw", side: "gpt" } : null),
    fetch: async (r) => { calls.push(r); return new Response("{}", { headers: { "Content-Type": "application/json" } }); },
  });
  const call = (auth?: string, extra: Record<string, string> = {}) => new Request(`${ORIGIN}/agent/mcp`, {
    method: "POST", body: '{"jsonrpc":"2.0","id":1,"method":"tools/list"}',
    headers: { "Content-Type": "application/json", Accept: "application/json, text/event-stream", ...(auth ? { Authorization: auth } : {}), ...extra },
  });

  it("refuses a missing or wrong key with a plain 401, and doesn't reach the tools", async () => {
    const calls: Request[] = [];
    for (const auth of [undefined, "Bearer rbk_wrong", "Basic rbk_good"]) {
      const res = await agentMcp(call(auth), true, board(calls), ORIGIN);
      expect(res.status).toBe(401);
      expect(res.headers.get("WWW-Authenticate")).toContain("Bearer");
      expect((await res.json() as { error: string }).error).toContain("Settings page");
    }
    expect(calls).toEqual([]);
    expect((await agentMcp(call("Bearer rbk_good"), false, board(calls), ORIGIN)).status).toBe(503);
  });

  it("passes the call to the tools as the key's side, without the key or anything the caller made up", async () => {
    const calls: Request[] = [];
    const res = await agentMcp(call("Bearer rbk_good", { "x-board-props": '{"app":"Claude"}', Cookie: "__Host-board=x" }), true, board(calls), ORIGIN);
    expect(res.status).toBe(200);
    const r = calls[0];
    expect(new URL(r.url).pathname).toBe("/mcp");
    expect(r.headers.get("Authorization")).toBeNull();
    expect(r.headers.get("Cookie")).toBeNull();
    const props = JSON.parse(r.headers.get("x-board-props")!);
    expect(props).toEqual({ app: "ChatGPT", clientId: "agent-key:7", key: "gpt", agent: "OpenClaw" });
    expect(await r.text()).toContain("tools/list");
  });
});

describe("the done webhook", () => {
  it("is queued only when a URL is set, with the title, status, id and link but never the conclusion", async () => {
    await finishDebate();
    expect(hooks()).toEqual([]);

    core.webhookOn = true;
    const id = await finishDebate();
    const [hook] = hooks();
    expect(hook.subject).toBe("Debate done: Weekday orders");
    expect(hook.key).toMatch(/^webhook:done:/);
    expect(hook.body).toContain(`get_conclusion (debate_id "${id}")`);
    expect(hook.body).toContain(`${ORIGIN}/d/${id}`);
    expect(hook.body).not.toContain("weekday bundle");
    const payload = webhookPayload(hook, { channel: "telegram", to: "12345", message: "overwritten" });
    expect(payload).toMatchObject({ channel: "telegram", to: "12345", name: "Ringkeeper Board", event: "debate_done", debate_id: id, link: `${ORIGIN}/d/${id}` });
    expect(payload.message).toBe(hook.body);
    expect(String(payload.idempotencyKey)).toBe(hook.key);
  });

  it("is queued when a task session is done, as tasks_done", async () => {
    core.webhookOn = true;
    const id = idOf(core.openDebate("gpt", { title: "Bakery queue", brief: BRIEF, mode: "tasks", maxRounds: 1, otherChat: "Bakery project" }));
    core.join("claude", id, "", "");
    await core.waitForTurn("gpt", id, 0);
    expect(core.postTurn("gpt", id, "## Task\nList the made-up bakery's weekday orders from the order book, one row each.\n\n## Context\nUse the order book.\n\n## Acceptance criteria\n- One row per order\n- The day it was placed\n\n## Limits\n- No outreach\n")).toContain("Posted");
    await core.waitForTurn("claude", id, 0);
    expect(core.postTurn("claude", id, "## Result\nListed the 30 weekday orders from the order book in a table, one row per order with its day.\n\n## Evidence\n- Read the order book\n\n## Artifacts\n- orders.csv\n\n## Blockers\n- none\n\n## Needs approval\n- none\n")).toContain("Posted");
    expect(core.postTurn("gpt", id, "## Verdict\naccept\n\n## Notes\nMeets the criteria: one row per order.\n")).toContain("next you test the real product");
    expect(hooks()).toEqual([]);
    expect(core.postTurn("gpt", id, "## Tested\n- Opened it and tried every page.\n\n## Failed\nnone\n\n## Not tested\nnone\n")).toContain("collaboration is finished");
    const [hook] = hooks();
    expect(hook.subject).toBe("Tasks done: Bakery queue");
    expect(webhookPayload(hook, {}).event).toBe("tasks_done");
  });

  it("reads its settings from the Worker's variables, with a plain problem when they're wrong", () => {
    expect(webhookSettings({})).toBeNull();
    expect(webhookSettings({ BOARD_WEBHOOK_URL: "https://agent.example.test/hooks/agent", BOARD_WEBHOOK_TOKEN: ` ${TOKEN} `, BOARD_WEBHOOK_FIELDS: '{"channel": "telegram"}' }))
      .toEqual({ url: "https://agent.example.test/hooks/agent", token: TOKEN, fields: { channel: "telegram" } });
    expect(webhookSettings({ BOARD_WEBHOOK_URL: "http://127.0.0.1:18789/hooks/agent" })).toMatchObject({ problem: expect.stringContaining("https://") });
    for (const bad of ["[1]", "not json", '"text"']) {
      const s = webhookSettings({ BOARD_WEBHOOK_URL: "https://agent.example.test/hooks/agent", BOARD_WEBHOOK_FIELDS: bad });
      expect(s).toMatchObject({ problem: expect.stringContaining("JSON object") });
    }
  });

  it("sends the token as a bearer header and never puts it in a problem", async () => {
    const s = { url: "https://agent.example.test/hooks/agent", token: TOKEN, fields: {} };
    const item = { id: 1, debateId: "d00000001", key: "webhook:done:d00000001:5", resultId: "", subject: "Debate done: X", body: "b", link: "l", urgent: false, attempts: 0, channel: "webhook", to: "" } as OutboxItem;
    const seen: RequestInit[] = [];
    const answer = (status: number) => (async (_: unknown, init?: RequestInit) => { seen.push(init!); return new Response("", { status }); }) as typeof fetch;
    expect(await sendWebhook(s, item, answer(200))).toBe("");
    expect((seen[0].headers as Record<string, string>).Authorization).toBe(`Bearer ${TOKEN}`);
    const wrong = await sendWebhook(s, item, answer(401));
    expect(wrong).toContain("Check BOARD_WEBHOOK_TOKEN");
    const down = await sendWebhook(s, item, (async () => { throw new TypeError(`fetch failed ${TOKEN}`); }) as typeof fetch);
    for (const p of [wrong, down]) expect(p).not.toContain(TOKEN);
    expect(down).toContain("Could not reach the webhook");
  });

  it("shows how it stands on the Settings page, never the token", () => {
    const v = { keys: [], webhook: { on: true, host: "agent.example.test", problem: "" }, last: { subject: "Debate done: X", queuedAt: t, sentAt: null, error: "The webhook answered 401. Check BOARD_WEBHOOK_TOKEN." } };
    const card = agentsCard(v, ORIGIN);
    expect(card).toContain("agent.example.test");
    expect(card).toContain("is being tried again: The webhook answered 401");
    expect(agentsCard({ ...v, webhook: { on: false, host: "", problem: "" }, last: null }, ORIGIN)).toContain("The done webhook is off");
    const made = agentsCard({ ...v, keys: [] }, ORIGIN, "rbk_" + "a".repeat(64), "gpt");
    expect(made).toContain(`${ORIGIN}/agent/mcp`);
    expect(made).toContain("ChatGPT</strong> side");
  });
});

describe("the Settings page", () => {
  const PASSWORD = "board-test-password";
  function fakeBoard(calls: string[]): BoardApi {
    return new Proxy({} as BoardApi, {
      get: (_, name: string) => (...args: unknown[]) => {
        calls.push(`${name}:${JSON.stringify(args)}`);
        if (name === "sessionOk") return true;
        if (name === "checkKeyMade") return null;
        if (name === "newCheckKey") return "rkb_" + "a".repeat(48);
        if (name === "agentsView") return { keys: [], webhook: { on: false, host: "", problem: "" }, last: null };
        if (name === "makeAgentKey") return { ok: true, value: "rbk_" + "b".repeat(64) };
        if (name === "revokeAgentKey") return args[0] === 3;
        if (name === "person") return { email: "", notify: "all", name: "" };
        return undefined;
      },
    });
  }
  const post = (path: string, cookie: string, body = "") => new Request(`${ORIGIN}${path}`, {
    method: "POST", body, headers: { Cookie: `__Host-board=${cookie}`, Origin: ORIGIN, "Content-Type": "application/x-www-form-urlencoded" },
  });

  it("lets the Owner make and revoke a key", async () => {
    const calls: string[] = [];
    const owner = await makeSession(PASSWORD);
    const made = await boardPages(post("/me/agent-keys", owner, "name=OpenClaw&side=gpt"), fakeBoard(calls), PASSWORD, new URL(`${ORIGIN}/me/agent-keys`), false);
    expect(made.status).toBe(200);
    expect(await made.text()).toContain("rbk_" + "b".repeat(64));
    expect(calls).toContain('makeAgentKey:["OpenClaw","gpt"]');
    const gone = await boardPages(post("/me/agent-keys/3/revoke", owner), fakeBoard(calls), PASSWORD, new URL(`${ORIGIN}/me/agent-keys/3/revoke`), false);
    expect(gone.status).toBe(303);
    expect((await boardPages(post("/me/agent-keys/4/revoke", owner), fakeBoard(calls), PASSWORD, new URL(`${ORIGIN}/me/agent-keys/4/revoke`), false)).status).toBe(404);
  });

  it("has Ringkeeper Connect's check key, shown once when it is made, for the Owner only", async () => {
    const calls: string[] = [];
    const url = new URL(`${ORIGIN}/me/check-key`);
    const made = await (await boardPages(post("/me/check-key", await makeSession(PASSWORD)), fakeBoard(calls), PASSWORD, url, false)).text();
    expect(made).toContain("Ringkeeper Connect's check key");
    expect(made).toContain("rkb_" + "a".repeat(48));
    const page = await (await boardPages(new Request(`${ORIGIN}/me`, { headers: { Cookie: `__Host-board=${await makeSession(PASSWORD)}` } }), fakeBoard(calls), PASSWORD, new URL(`${ORIGIN}/me`), false)).text();
    expect(page).toContain("No check key yet.");
    const before = calls.filter((c) => c.startsWith("newCheckKey")).length;
    const mate = await makeTeammateSession(PASSWORD, 2);
    expect((await boardPages(post("/me/check-key", mate), fakeBoard(calls), PASSWORD, url, false)).status).toBe(404);
    const mates = await (await boardPages(new Request(`${ORIGIN}/me`, { headers: { Cookie: `__Host-board=${mate}` } }), fakeBoard(calls), PASSWORD, new URL(`${ORIGIN}/me`), false)).text();
    expect(mates).not.toContain("check key");
    expect(calls.filter((c) => c.startsWith("newCheckKey")).length).toBe(before);
  });

  it("gives a teammate no agent keys", async () => {
    const calls: string[] = [];
    const mate = await makeTeammateSession(PASSWORD, 2);
    const res = await boardPages(post("/me/agent-keys", mate, "name=X&side=gpt"), fakeBoard(calls), PASSWORD, new URL(`${ORIGIN}/me/agent-keys`), false);
    expect(res.status).toBe(404);
    const page = await boardPages(new Request(`${ORIGIN}/me`, { headers: { Cookie: `__Host-board=${mate}` } }), fakeBoard(calls), PASSWORD, new URL(`${ORIGIN}/me`), false);
    expect(await page.text()).not.toContain("Agent keys");
    expect(calls.some((c) => c.startsWith("makeAgentKey") || c.startsWith("agentsView"))).toBe(false);
  });
});
