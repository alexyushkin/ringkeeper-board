// The worker program's side of the board: a key tied to one seat, work handed out as often as it is asked for, and
// answers taken once. Fake worker only; the Python board has the same cases in tests/test_worker_seats.py.
import { DatabaseSync } from "node:sqlite";
import { beforeEach, describe, expect, it } from "vitest";
import { BoardCore } from "../src/core";
import type { DebateView, Sql } from "../src/core";
import { boardPages } from "../src/pages";
import type { BoardApi } from "../src/pages";
import { missingHandle, requestInfo } from "../src/request";
import { asResult, asResultAsync } from "../src/result";
import { makeSession } from "../src/session";
import { workerCall } from "../src/worker";
import type { WorkerBoard } from "../src/worker";

const BRIEF = {
  summary: "A made-up bakery, Harbor Bakery, wants a one-page spring menu with prices and allergy notes, written for its website.",
  goal: "A finished menu page the owner can paste into the website.",
  decisions_so_far: ["none yet"], open_questions: ["Which items and prices go on the spring menu?"], constraints: ["No claims that can't be checked"],
};
const TASK = "## Task\nWrite the spring menu page: six items with prices and allergy notes, in plain English.\n\n## Acceptance criteria\n- six items, each priced\n- allergy notes on each\n";
const RESULT = "## Result\nSix items with prices and allergy notes, ready to paste.\n\n## Needs approval\n- none\n";
const ACCEPT = "## Verdict\naccept\n\n## Notes\nMeets the criteria.\n";
const MIN = 60_000;

let t = 1_000_000;
let core: BoardCore;
let sql: Sql;
beforeEach(() => {
  t = 1_000_000;
  const db = new DatabaseSync(":memory:");
  sql = (q, ...args) => db.prepare(q).all(...(args as never[])) as Record<string, never>[];
  core = new BoardCore(sql, () => ++t);
  core.useBase("https://board.example.test");
});
const view = (id: string): DebateView => core.debateView(id)!;
const keyOf = (id: string, label: string) => view(id).seats.find((s) => s.label === label)!.key;
const subjects = () => core.dueOutbox().map((m) => { core.outboxSent(m); return m.subject; });

/** This Claude chat leads; the worker program holds "Site code". */
async function session() {
  const opened = core.openDebate("claude", { title: "Spring menu", brief: BRIEF, mode: "tasks", otherApp: "claude", otherLabel: "Site code" });
  const id = opened.match(/d[0-9a-f]{8}/)![0];
  const lead = opened.match(/h-[0-9a-f]+/)![0];
  const key = await core.makeWorkerKey(1, id, keyOf(id, "Site code"));
  return { id, lead, key };
}
async function withTask() {
  const s = await session();
  await core.waitForTurn("claude", s.id, 0, s.lead);
  core.postTurn("claude", s.id, TASK, s.lead);
  const work = (await core.workerNext(s.key, "pc-1"))!;
  return { ...s, work, step: work.step! };
}

describe("a worker key", () => {
  it("runs one Claude seat, never the lead's, and only the Owner makes one", async () => {
    const { id, key } = await session();
    expect(key).toMatch(/^rbw_[0-9a-f]{64}$/);
    await expect(core.makeWorkerKey(1, id, "claude")).rejects.toThrow("The lead stays your own chat");
    await expect(core.makeWorkerKey(2, id, keyOf(id, "Site code"))).rejects.toThrow("Only the Owner");
    expect(JSON.stringify(sql("SELECT * FROM worker_keys"))).not.toContain(key);
    expect(() => core.join("claude", id, "", "", "", "Site code")).toThrow("the worker program on the user's computer");
  });

  it("stops working when a new one is made or the seat is taken back", async () => {
    const { id, key } = await session();
    const second = await core.makeWorkerKey(1, id, keyOf(id, "Site code"));
    expect(await core.workerNext(key, "pc-1")).toBeNull();
    expect((await core.workerNext(second, "pc-1"))!.state).toBe("wait");
    core.pageRemoveWorker(1, id, keyOf(id, "Site code"));
    expect(await core.workerNext(second, "pc-1")).toBeNull();
    expect(core.join("claude", id, "", "", "", "Site code")).toContain("is the worker");
  });

  it("an agent key has to say which seat it holds, so it can't pass for the lead", () => {
    expect(requestInfo.run({ openaiSession: "", agent: true }, () => missingHandle(""))).toContain("which seat it holds");
    expect(requestInfo.run({ openaiSession: "", agent: true }, () => missingHandle("h-0123456789"))).toBe("");
    expect(requestInfo.run({ openaiSession: "" }, () => missingHandle(""))).toBe("");
  });
});

describe("handing out work", () => {
  it("gives the task with everything a new conversation needs, and no board tools to call", async () => {
    const { work, id, key, step } = await withTask();
    expect(work.state).toBe("work");
    expect(work.turn).toContain("six items with prices");
    expect(work.turn).toContain("Your last message is posted to the board");
    expect(work.turn).not.toContain("post_turn");
    expect(work.context).toContain("Harbor Bakery");
    expect(work.context).toContain("Site code");
    // Asked again while it works: the same step, without the text.
    expect(await core.workerNext(key, "pc-1", { state: "working", have: step })).toEqual({ state: "work", session: id, title: "Spring menu", seat: "Site code", step });
    expect((await core.workerNext(key, "pc-1"))!.step).toBe(step);
  });

  it("waits when it is someone else's turn, and gives shared text files with the next task", async () => {
    const { id, lead, key } = await session();
    expect((await core.workerNext(key, "pc-1"))!.state).toBe("wait");
    await core.waitForTurn("claude", id, 0, lead);
    core.shareFile("claude", { debateId: id, name: "prices.md", text: "Croissant $3.50", handle: lead }, { imageBytes: 1e6, totalBytes: 1e8 });
    core.postTurn("claude", id, TASK, lead);
    expect((await core.workerNext(key, "pc-1"))!.files).toEqual([{ name: "prices.md", version: 1, kind: "text", text: "Croissant $3.50" }]);
  });

  it("one computer holds the seat; another gets it only after the first has been gone 3 minutes", async () => {
    const { key, step } = await withTask();
    expect((await core.workerNext(key, "pc-2"))!.state).toBe("busy");
    expect((await core.workerPost(key, "pc-2", step, RESULT))!.status).toBe("busy");
    t += 4 * MIN;
    expect((await core.workerNext(key, "pc-2"))!.step).toBe(step);
    expect((await core.workerNext(key, "pc-1"))!.state).toBe("busy");
  });

  it("Stop and Pause reach it on the next ask", async () => {
    const { id, key, step } = await withTask();
    core.pause(id);
    expect((await core.workerNext(key, "pc-1", { have: step }))!.state).toBe("wait");
    expect((await core.workerPost(key, "pc-1", step, RESULT))!.status).toBe("moved");
    core.resume(id);
    expect((await core.workerNext(key, "pc-1", { have: step }))!.step).toBe(step);
    core.stop(id);
    expect((await core.workerNext(key, "pc-1"))!).toMatchObject({ state: "over", reason: "You stopped this session." });
  });

  it("notes the worker at most once a minute", async () => {
    const { key } = await session();
    const seen = () => Number(sql("SELECT seen_at FROM worker_keys")[0].seen_at);
    await core.workerNext(key, "pc-1");
    const first = seen();
    t += 15_000; await core.workerNext(key, "pc-1");
    expect(seen()).toBe(first);
    t += 50_000; await core.workerNext(key, "pc-1");
    expect(seen()).toBeGreaterThan(first);
  });
});

describe("posting an answer", () => {
  it("the same answer sent twice is posted once, and the lead gets it", async () => {
    const { id, lead, key, step } = await withTask();
    const first = (await core.workerPost(key, "pc-1", step, RESULT))!;
    expect(first.status).toBe("posted");
    expect(first.message).not.toContain("handle");
    const again = (await core.workerPost(key, "pc-1", step, "## Result\nSomething else.\n"))!;
    expect(again).toEqual({ status: "already", message: first.message });
    expect(view(id).turns.filter((x) => x.kind === "result").length).toBe(1);
    expect(await core.waitForTurn("claude", id, 0, lead)).toContain("Six items with prices");
    expect(core.postTurn("claude", id, ACCEPT, lead)).toContain("next you test the real product");
    expect((await core.workerNext(key, "pc-1"))!.state).toBe("wait");
    core.postTurn("claude", id, "## Tested\n- Opened it and tried every page.\n\n## Failed\nnone\n", lead);
    expect((await core.workerNext(key, "pc-1"))!.state).toBe("over");
  });

  it("an answer in the wrong format is sent back and can be fixed", async () => {
    const { id, key, step } = await withTask();
    const bad = (await core.workerPost(key, "pc-1", step, "All done!"))!;
    expect(bad.status).toBe("rejected");
    expect(bad.message).toContain("Result");
    expect((await core.workerPost(key, "pc-1", step, "x".repeat(60_001)))!.status).toBe("rejected");
    expect(view(id).turns.length).toBe(1);
    expect((await core.workerPost(key, "pc-1", step, RESULT))!.status).toBe("posted");
  });

  it("an answer for work the session has left behind isn't posted", async () => {
    const { key } = await withTask();
    expect((await core.workerPost(key, "pc-1", "result-999", RESULT))!.status).toBe("moved");
  });
});

describe("what the user sees", () => {
  it("the session says what the worker is doing, or that its computer may be off", async () => {
    const { id, key, step } = await withTask();
    await core.workerNext(key, "pc-1", { state: "working", have: step });
    expect(view(id).now).toBe("Site code: the worker is on it");
    await core.workerNext(key, "pc-1", { state: "limit", have: step, until: Date.UTC(2026, 11, 24, 15, 45) });
    expect(view(id).now).toContain("waits for the Claude usage limit, next try 2026-12-24 15:45 UTC");
    t += 10 * MIN;
    expect(core.getStatus(id)).toContain("the worker isn't connected");
  });

  it("the phone hears once when the worker is off with work waiting, and once when it keeps failing", async () => {
    const { id, key, step } = await withTask();
    subjects();
    t += 6 * MIN; core.check(); core.check();
    expect(subjects()).toEqual(["The worker isn't running: Spring menu"]);
    await core.workerNext(key, "pc-1", { state: "failed", have: step });
    await core.workerNext(key, "pc-1", { state: "failed", have: step });
    expect(subjects()).toEqual(["The worker needs you: Spring menu"]);
    expect(view(id).now).toContain("failed 3 times in a row");
  });
});

describe("the address and the page", () => {
  const ORIGIN = "https://board.example.test";
  const post = (path: string, key: string, body: unknown) => new Request(ORIGIN + path, { method: "POST", body: JSON.stringify(body), headers: { Authorization: `Bearer ${key}` } });
  const api: WorkerBoard = { workerNext: (k, i, r) => core.workerNext(k, i, r), workerPost: (k, i, s, c) => core.workerPost(k, i, s, c) };

  it("answers with JSON, and refuses a wrong key", async () => {
    const { key, step } = await withTask();
    const next = await workerCall(post("/worker/next", key, { instance: "pc-1" }), "/worker/next", api, ORIGIN);
    expect(((await next.json()) as { step: string }).step).toBe(step);
    const wrong = await workerCall(post("/worker/next", "rbw_wrong", { instance: "pc-1" }), "/worker/next", api, ORIGIN);
    expect(wrong.status).toBe(401);
    expect(await wrong.text()).toContain("wrong or was replaced");
    expect((await workerCall(new Request(ORIGIN + "/worker/next"), "/worker/next", api, ORIGIN)).status).toBe(405);
    expect((await workerCall(new Request(ORIGIN + "/worker/next", { method: "POST", body: "nope" }), "/worker/next", api, ORIGIN)).status).toBe(400);
  });

  it("the Owner makes the key on the session page, shown once; changing a seat saves without an error", async () => {
    const { id } = await session();
    const password = "board-test-password";
    const cookie = `__Host-board=${await makeSession(password)}`;
    const seat = keyOf(id, "Site code");
    const pages = {
      sessionOk: () => true, debateView: (d: string, u: number) => core.debateView(d, u),
      setSeatAs: (u: number, d: string, k: string, job: string, sw: object) => asResult(() => (core.pageSetSeat(u, d, k, job, sw), null)),
      checkAs: () => { throw new Error("changing a seat must not post a check"); },
      makeWorkerKeyAs: (u: number, d: string, k: string) => asResultAsync(() => core.makeWorkerKey(u, d, k)),
      removeWorkerAs: (u: number, d: string, k: string) => asResult(() => (core.pageRemoveWorker(u, d, k), null)),
    } as unknown as BoardApi;
    const send = (path: string, body = "") => boardPages(new Request(ORIGIN + path, { method: "POST", body, headers: { Cookie: cookie, Origin: ORIGIN, "Content-Type": "application/x-www-form-urlencoded" } }), pages, password, new URL(ORIGIN + path), false);
    const saved = await send(`/d/${id}/seat/${seat}`, "job=Only+the+menu+page");
    expect([saved.status, saved.headers.get("Location")]).toEqual([303, `/d/${id}`]);
    expect(view(id).seats.find((s) => s.key === seat)!.job).toBe("Only the menu page");
    const made = await (await send(`/d/${id}/seat/${seat}/worker`)).text();
    const key = made.match(/rbw_[0-9a-f]{64}/)![0];
    expect(made).toContain("uv run board worker add");
    expect((await core.workerNext(key, "pc-1"))!.state).toBe("wait");
    expect((await send(`/d/${id}/seat/${seat}/worker/remove`)).status).toBe(303);
    expect(await core.workerNext(key, "pc-1")).toBeNull();
    const refused = await send(`/d/${id}/seat/claude/worker`);
    expect(await refused.text()).toContain("The lead stays your own chat");
  });
});
