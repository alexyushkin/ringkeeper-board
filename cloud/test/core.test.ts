// The board's logic (live debates, task sessions, saved contexts, reminders) on Node's built-in SQLite, the
// same engine Cloudflare uses. Ported from the Python board's tests.
import { DatabaseSync } from "node:sqlite";
import { beforeEach, describe, expect, it } from "vitest";
import { BoardCore, NUDGE_MS, SCHEMA_VERSION } from "../src/core";
import { beforeTasks } from "./older";
import type { Message, Sql } from "../src/core";

const BRIEF = {
  summary: "A made-up garage door company wants more calls from its website. It gets 40 visits a day and 2 calls a week.",
  goal: "Pick one change to test first and say why.",
  decisions_so_far: ["none yet"],
  open_questions: ["Which change brings the most calls for the least work?"],
  constraints: ["Budget under $500"],
};

function memory(): Sql {
  const db = new DatabaseSync(":memory:");
  return (q, ...args) => db.prepare(q).all(...(args as never[])) as Record<string, never>[];
}

let t = 1_000_000;
let core: BoardCore;
beforeEach(() => {
  t = 1_000_000;
  outbox = [];
  core = new BoardCore(memory(), () => t);
  core.useBase("https://board.example.test");
});

const idOf = (text: string) => text.match(/(?:Live debate|Task session) (d[0-9a-f]{8})/)![1];
const wait = (app: "claude" | "gpt", id: string) => core.waitForTurn(app, id, 0);
let outbox: Message[] = [];
/** What the board has sent to the phone so far (the Durable Object does this after every call). */
function drain(): Message[] {
  for (const item of core.dueOutbox()) {
    outbox.push(item);
    core.outboxSent(item);
  }
  return outbox;
}
const sent = () => drain().map((m) => m.subject);

const turn = (agree: boolean, issues: string[] = []) => `## Position
Test the click-to-call button first: it is one day of work and shows results within two weeks.

## Evidence
- 40 visits a day (from the brief).

## Objections
- The button alone may not change much if the page loads slowly.
- Two weeks of data is thin for a decision.

## Alternatives
- Speed up the page first.

## Open issues
${issues.map((i) => `- ${i}`).join("\n")}

## Agree
${agree ? "yes" : "no"}
`;
const CONCLUSION = "## Decision\nTest the click-to-call button first.\n\n## Reasoning\nCheapest.\n\n## Tradeoffs\nSpeed waits.\n\n## Unresolved disagreements\nnone\n\n## Next steps\n- Add it.\n";

describe("live debates", () => {
  it("runs from open to sign-off and tells the phone at the start and the end", async () => {
    const id = idOf(core.openDebate("claude", { title: "First change", brief: BRIEF, maxRounds: 1, otherChat: "Business project" }));
    expect(sent()).toEqual(["Bring in ChatGPT: First change"]);
    expect(drain()[0].body).toContain("(Business project) and say: join the board debate " + id);
    expect(core.join("gpt", "", "", "")).toContain(`live debate ${id}`);
    expect(await wait("claude", id)).toContain("It is your turn: round 1");
    expect(core.postTurn("claude", id, turn(true))).toContain("posted and agrees");
    expect(core.postTurn("gpt", id, turn(true))).toContain("Debate over: both sides agreed");
    expect(await wait("claude", id)).toContain("Write the conclusion");
    core.postTurn("claude", id, CONCLUSION);
    expect(core.postTurn("gpt", id, "## Verdict\nsign-off\n\n## Notes\nok\n")).toContain("OUTCOME: AGREED");
    expect(sent().at(-1)).toBe("Debate done: First change");
    // Title, status and the board link only: the decision itself stays on the board page.
    expect(drain().at(-1)!.body).toBe("Status: done, both sides agreed. The conclusion is on the board page.");
    expect(core.hasActive()).toBe(false);
  });

  it("a waiting chat wakes the moment the other side posts, and when the debate is stopped", async () => {
    const id = idOf(core.openDebate("claude", { title: "Wake", brief: BRIEF }));
    core.join("gpt", id, "", "");
    const waiting = core.waitForTurn("gpt", id, 5);
    core.postTurn("claude", id, turn(false, ["Page speed"]));
    expect(await waiting).toContain("New from the Claude side");
    const waitingClaude = core.waitForTurn("claude", id, 5);
    core.stop(id);
    expect(await waitingClaude).toContain("Stop calling wait_for_turn");
  });

  it("reminds the user once when the chat whose turn it is stops checking", () => {
    const id = idOf(core.openDebate("claude", { title: "Quiet", brief: BRIEF }));
    core.join("gpt", id, "", "");
    core.postTurn("claude", id, turn(false, ["x"]));
    drain();
    outbox = [];
    t += NUDGE_MS - 1000;
    core.check();
    expect(drain()).toEqual([]);
    t += 2000;
    core.check();
    expect(sent()).toEqual(["Your ChatGPT chat stopped: Quiet"]);
    expect(drain()[0].body).toContain(`continue the board debate ${id}`);
    t += NUDGE_MS * 3;
    core.check();
    expect(drain().length).toBe(1); // once per turn
  });

  it("a chat that hasn't joined gets no 'stopped' reminder, only the join reminder from the start", () => {
    const id = idOf(core.openDebate("claude", { title: "Not joined", brief: BRIEF }));
    core.postTurn("claude", id, turn(false, ["x"])); // now it's ChatGPT's turn, and no ChatGPT chat has joined
    drain();
    outbox = [];
    t += NUDGE_MS * 2;
    core.check();
    expect(drain()).toEqual([]);
  });
});

const TASK = "## Task\nBuild the review queue of made-up firms with a verified email and a permit signal.\n\n## Context\nUse the lists.\n\n## Acceptance criteria\n- One row per firm\n- A CLEAR/HOLD reason\n\n## Limits\n- No outreach\n";
const result = (approval = "none") => `## Result\nBuilt the queue: 34 firms, 12 CLEAR and 22 HOLD, saved as a CSV in the project.\n\n## Evidence\n- Joined the tables\n\n## Artifacts\n- queue.csv\n\n## Blockers\n- none\n\n## Needs approval\n- ${approval}\n`;
const review = (verdict = "accept", notes = "Meets the criteria: one row per firm, reasons given.", next = "") => `## Verdict\n${verdict}\n\n## Notes\n${notes}\n\n${next}`;
const NEXT = "## Task\nDraft first-touch emails for the 12 CLEAR firms, staged for review only.\n\n## Acceptance criteria\n- One draft per firm\n";

/** Every task is finished: the lead tests the real product and nothing failed. */
const WORKS = "## Tested\n- Opened it and tried every page.\n\n## Failed\nnone\n\n## Not tested\nnone\n";

function startTasks(max?: number): string {
  const id = idOf(core.openDebate("gpt", { title: "Garage queue", brief: BRIEF, mode: "tasks", maxRounds: max, otherChat: "Business project" }));
  core.join("claude", id, "", "");
  return id;
}

describe("task sessions", () => {
  it("the lead assigns, the worker reports, the lead reviews and assigns the next task", async () => {
    const id = startTasks();
    expect(await wait("gpt", id)).toContain("You lead this collaboration. Write task 1 of at most 5");
    expect(core.postTurn("gpt", id, TASK)).toContain("Posted");
    const work = await wait("claude", id);
    expect(work).toContain("Task 1 from the ChatGPT chat");
    expect(work).toContain("Needs approval");
    core.postTurn("claude", id, result());
    const check = await wait("gpt", id);
    expect(check).toContain("result for task 1");
    expect(check).toContain("4 more task(s) allowed");
    core.postTurn("gpt", id, review("accept", "Meets the criteria: one row per firm, reasons given.", NEXT));
    expect(await wait("claude", id)).toContain("first-touch emails");
    core.postTurn("claude", id, result());
    expect(core.postTurn("gpt", id, review())).toContain("next you test the real product");
    const done = core.postTurn("gpt", id, WORKS);
    expect(done).toContain("collaboration is finished");
    expect(done).toContain("2 task(s) assigned, 2 accepted");
    expect(sent().at(-1)).toBe("Tasks done: Garage queue");
    expect(await wait("claude", id)).toContain("collaboration is over");
    expect(core.getConclusion(id)).toContain("2 task(s) assigned");
  });

  it("the lead reviews first, then only accepted risky steps go to the user, who approves on the page", async () => {
    const id = startTasks();
    core.postTurn("gpt", id, TASK);
    expect(core.postTurn("claude", id, result("Send the 12 drafts through the mailer"))).toContain("The lead reviews it first");
    expect(await wait("gpt", id)).toContain("If you accept, the board asks the user");
    expect(core.postTurn("gpt", id, review("accept", "Drafts meet the criteria; sending is the user's call."))).toContain("the board asked the user");
    const view = core.debateView(id)!;
    expect(view.debate.status).toBe("waiting_approval");
    expect(view.approval?.asks).toEqual(["Send the 12 drafts through the mailer"]);
    expect(view.approval?.leadNotes).toContain("sending is the user's call");
    expect(view.approval?.result).toContain("34 firms, 12 CLEAR and 22 HOLD"); // the page shows the whole report
    expect(view.approval?.result).toContain("queue.csv");
    expect(sent().at(-1)).toBe("Approval needed: Garage queue");
    expect(drain().at(-1)!.urgent).toBe(true);
    expect(await wait("gpt", id)).toContain("approves or declines on the board page"); // keeps waiting, doesn't stop
    expect(core.postTurn("claude", id, result())).toContain("Nothing was posted");
    const waiting = core.waitForTurn("claude", id, 5);
    core.decide(id, true, "Only the first 5.");
    const go = await waiting;
    expect(go).toContain("the user APPROVED these actions");
    expect(go).toContain("Only the first 5.");
    core.postTurn("claude", id, result());
    expect(await wait("gpt", id)).toContain("result for task 1");
    expect(() => core.decide(id, true)).toThrow("Nothing in this session");
  });

  it("a send-back never reaches the user", async () => {
    const id = startTasks();
    core.postTurn("gpt", id, TASK);
    core.postTurn("claude", id, result("Spend $3 on validation"));
    core.postTurn("gpt", id, review("revise", "Don't plan any spend yet; drop that step."));
    expect(core.debateView(id)!.debate.status).toBe("running");
    expect(sent()).not.toContain("Approval needed: Garage queue");
    expect(await wait("claude", id)).toContain("Change exactly this");
  });

  it("a declined step goes back to the lead, who decides what's next", async () => {
    const id = startTasks();
    core.postTurn("gpt", id, TASK);
    core.postTurn("claude", id, result("Spend $3 on validation"));
    core.postTurn("gpt", id, review());
    core.decide(id, false);
    const next = await wait("gpt", id);
    expect(next).toContain("The user DECLINED the actions you accepted");
    expect(next).toContain("Spend $3");
    core.postTurn("gpt", id, review("accept", "Fine without it.", NEXT));
    expect(await wait("claude", id)).toContain("Task 2 from the ChatGPT chat");
  });

  it("a task can be sent back twice, then must be accepted or stopped", async () => {
    const id = startTasks();
    core.postTurn("gpt", id, TASK);
    for (let i = 0; i < 2; i++) {
      core.postTurn("claude", id, result());
      expect(core.postTurn("gpt", id, review("revise", "Add the permit count column to every row."))).toContain("Posted");
      expect(await wait("claude", id)).toContain("Change exactly this");
    }
    core.postTurn("claude", id, result());
    expect(core.postTurn("gpt", id, review("revise", "Still not right, change it."))).toContain("already sent back 2 times");
    expect(core.postTurn("gpt", id, review("stop", "Good enough for now."))).toContain("collaboration is finished");
  });

  it("a round holds only so many tasks; formats are checked; 'none (…)' asks for nothing", () => {
    let id = startTasks(1);
    core.postTurn("gpt", id, TASK);
    core.postTurn("claude", id, result());
    expect(core.postTurn("gpt", id, review("accept", "Meets the criteria.", NEXT))).toContain("this round already has all the tasks it can have");

    id = startTasks();
    expect(core.postTurn("gpt", id, "## Task\nDo stuff\n")).toMatch(/^Not posted/);
    core.postTurn("gpt", id, TASK);
    expect(core.postTurn("claude", id, "## Result\nDid the whole thing as asked.\n")).toContain("'Needs approval' section is missing");
    core.postTurn("claude", id, result("none (drafts only; sending is left for later, as you asked)"));
    core.postTurn("gpt", id, review());
    expect(core.postTurn("gpt", id, WORKS)).toContain("collaboration is finished");
  });
});

describe("saved contexts", () => {
  const ctx = { name: "Spring pricing", summary: "The made-up spring plan: $149 a month for the base tier, a free month for annual sign-ups, launch in March." };

  it("saves, replaces under the same name, and keeps each app's own", () => {
    expect(core.saveContext("claude", ctx)).toMatch(/^Saved "Spring pricing" \(from Claude\)/);
    expect(core.saveContext("claude", { ...ctx, summary: ctx.summary + " Updated." })).toMatch(/^Updated/);
    expect(core.saveContext("gpt", ctx)).toMatch(/^Saved .*from ChatGPT/);
    expect(core.contextsView().length).toBe(2);
    expect(core.listContexts("pricing", "claude")).toContain("1 saved context(s)");
    expect(core.readContext("Spring pricing", "claude")).toContain("Updated.");
    expect(core.readContext("Spring pricing")).toContain("Several saved contexts match");
  });

  it("a thin context is refused with fixes", () => {
    expect(() => core.saveContext("claude", { name: "x", summary: "short" })).toThrow(/name is missing[\s\S]*summary is too short/);
  });

  it("a debate snapshots the named contexts as background for the joining chat", () => {
    core.saveContext("claude", ctx);
    expect(() => core.openDebate("claude", { title: "With context", brief: BRIEF, savedContexts: ["Nope"] })).toThrow('No saved context is named "Nope"');
    const id = idOf(core.openDebate("claude", { title: "With context", brief: BRIEF, savedContexts: ["spring pricing"] }));
    core.deleteContext(core.contextsView()[0].id);
    const joined = core.join("gpt", id, "", "");
    expect(joined).toContain("Spring pricing (Claude)");
    expect(joined).toContain("$149 a month");
  });
});

describe("sign-in lock", () => {
  it("pauses sign-in after 10 wrong passwords for 15 minutes", () => {
    for (let i = 0; i < 9; i++) core.wrongPassword();
    expect(core.signInLocked()).toBe(false);
    core.wrongPassword();
    expect(core.signInLocked()).toBe(true);
    t += 15 * 60_000 + 1;
    expect(core.signInLocked()).toBe(false);
  });
});

describe("updating an older cloud board", () => {
  it("keeps a copy of every table first, then moves old rows to the new statuses", () => {
    const db = new DatabaseSync(":memory:");
    const sql: Sql = (q, ...args) => db.prepare(q).all(...(args as never[])) as Record<string, never>[];
    // A board as the first cloud version left it: no schema version, "failed" for Stop, "paused" for approval.
    db.exec(`
      CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
      CREATE TABLE debates (id TEXT PRIMARY KEY, title TEXT NOT NULL, status TEXT NOT NULL, origin TEXT NOT NULL,
        brief_json TEXT NOT NULL, focus TEXT NOT NULL DEFAULT '', settings_json TEXT NOT NULL, wait_reason TEXT NOT NULL DEFAULT '',
        created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL, mode TEXT NOT NULL DEFAULT 'live');
      INSERT INTO debates VALUES
        ('d00000001', 'Stopped', 'failed', 'claude', '{}', '', '{"maxRounds":1,"timeLimitHours":6,"restartAtTurn":0,"restartedAt":null}', 'Stopped by you.', 1, 1, 'live'),
        ('d00000002', 'Approval', 'paused', 'gpt', '{}', '', '{"maxRounds":2,"timeLimitHours":null,"restartAtTurn":0,"restartedAt":null}', 'Waiting for your approval: pay $200', 1, 1, 'tasks'),
        ('d00000003', 'Done', 'done', 'claude', '{}', '', '{"maxRounds":2,"timeLimitHours":6,"restartAtTurn":2,"restartedAt":5}', '', 1, 1, 'live');
      CREATE TABLE turns (id INTEGER PRIMARY KEY AUTOINCREMENT, debate_id TEXT NOT NULL, round INTEGER NOT NULL, author TEXT NOT NULL,
        role TEXT NOT NULL, kind TEXT NOT NULL, content TEXT NOT NULL, agree INTEGER, open_issues_json TEXT NOT NULL,
        sections_json TEXT NOT NULL, started_at INTEGER NOT NULL, finished_at INTEGER NOT NULL);
      INSERT INTO turns (debate_id, round, author, role, kind, content, open_issues_json, sections_json, started_at, finished_at) VALUES
        ('d00000003', 1, 'gpt', 'writer', 'conclusion', 'old', '[]', '{}', 1, 1),
        ('d00000003', 1, 'claude', 'reviewer', 'signoff', 'old', '[]', '{}', 1, 1),
        ('d00000003', 2, 'gpt', 'writer', 'conclusion', 'new', '[]', '{}', 1, 1);
    `);
    const board = new BoardCore(sql, () => t);
    const status = (id: string) => board.debateView(id)!.debate.status;
    expect([status("d00000001"), status("d00000002"), status("d00000003")]).toEqual(["stopped", "waiting_approval", "done"]);
    expect(board.debateView("d00000003")!.turns.map((x) => x.superseded)).toEqual([true, true, false]);
    const backup = sql("SELECT id, status FROM backup_v1_debates ORDER BY id").map((r) => [r.id, r.status]);
    expect(backup).toEqual([["d00000001", "failed"], ["d00000002", "paused"], ["d00000003", "done"]]);
    new BoardCore(sql, () => t); // opening again changes nothing and keeps the one copy
    expect(sql("SELECT COUNT(*) AS n FROM backup_v1_debates")[0].n).toBe(3);
  });
});

describe("approvals move to grants (board version 3)", () => {
  it("turns a decided approval into grant rows, gives a waiting session pending rows, and drops the old fields", async () => {
    const db = new DatabaseSync(":memory:");
    const sql: Sql = (q, ...args) => db.prepare(q).all(...(args as never[])) as Record<string, never>[];
    let board = new BoardCore(sql, () => t);
    board.useBase("https://board.example.test");
    // Two sessions as version 2 left them: one the user approved, one still waiting.
    const ids: string[] = [];
    for (const asks of ["Send the 12 drafts through the mailer", "Pay $200 for the faster page"]) {
      const id = idOf(board.openDebate("gpt", { title: "Queue", brief: BRIEF, mode: "tasks", maxRounds: 3 }));
      board.join("claude", id, "", "");
      board.postTurn("gpt", id, TASK);
      board.postTurn("claude", id, result(asks));
      board.postTurn("gpt", id, review());
      ids.push(id);
    }
    beforeTasks(sql);
    const resultIndex = 1;
    const old = (id: string, extra: object) => {
      const s = JSON.parse(String(sql("SELECT settings_json FROM debates WHERE id = ?", id)[0].settings_json));
      sql("UPDATE debates SET settings_json = ? WHERE id = ?", JSON.stringify({ ...s, ...extra }), id);
    };
    sql("DELETE FROM grants");
    old(ids[0], { approvalTurn: resultIndex, approval: "approved", approvalDecidedAt: 3 });
    sql("UPDATE debates SET status = 'running', wait_reason = '' WHERE id = ?", ids[0]);
    sql("UPDATE meta SET value = '2' WHERE key = 'schema_version'");

    board = new BoardCore(sql, () => t);
    const rows = board.allGrants();
    expect(rows.map((g) => [g.debateId, g.action, g.state])).toEqual([
      [ids[0], "Send the 12 drafts through the mailer", "granted"],
      [ids[1], "Pay $200 for the faster page", "pending"],
    ]);
    expect(String(sql("SELECT settings_json FROM debates WHERE id = ?", ids[0])[0].settings_json)).not.toContain("approval");
    // The counts before and after, kept for the deploy log.
    const note = board.migrationNote()!;
    expect(note).toMatchObject({ from: 2, to: SCHEMA_VERSION, backup: "backup_v2_*" });
    expect(note.before).toMatchObject({ debates: 2, contexts: 0, tasks_with_old_approval: 1, tasks_waiting_for_approval: 1 });
    expect(note.after).toMatchObject({ step_grants: 2, granted: 1, declined: 0, pending: 1, sessions_with_grants: 2, tasks_with_old_approval_left: 0, files: 0 });
    expect(await board.waitForTurn("claude", ids[0], 0)).toContain("the user APPROVED these actions");
    expect(board.debateView(ids[1])!.approval?.asks).toEqual(["Pay $200 for the faster page"]);
    board.decide(ids[1], false);
    expect(board.debateView(ids[1])!.debate.status).toBe("running");
    expect(await board.waitForTurn("gpt", ids[1], 0)).toContain("The user DECLINED");
  });
});

describe("Ringkeeper Connect's check key", () => {
  it("accepts only the newest key, and a check without one changes nothing", async () => {
    expect(await core.checkKeyMatches("rkb_nothing")).toBe(false);
    const first = await core.newCheckKey();
    expect(await core.checkKeyMatches(first)).toBe(true);
    const second = await core.newCheckKey();
    expect(await core.checkKeyMatches(first)).toBe(false);
    expect(await core.checkKeyMatches(second)).toBe(true);
    expect(await core.checkKeyMatches(second.slice(0, -1))).toBe(false);
  });

  const HARBOR = { id: "client-7f3a9c", name: "Harbor Bakery" };
  const HASH = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa";

  it("refuses a check with an environment it doesn't know, no client id or no argument hash, so Connect blocks the write", () => {
    expect(() => core.checkWrite({ client: HARBOR, connection: { id: "c1", env: "qa" }, action: "update_records", args_hash: HASH })).toThrow("production, staging or dev");
    expect(() => core.checkWrite({ client: { id: "" }, connection: { id: "c1" }, action: "update_records", args_hash: HASH })).toThrow("client.id");
    expect(() => core.checkWrite({ client: "Harbor Bakery" as never, connection: { id: "c1" }, action: "update_records", args_hash: HASH })).toThrow("client.id");
    expect(() => core.checkWrite({ client: HARBOR, connection: { id: "c1" }, action: "update_records", args_hash: "abc" })).toThrow("args_hash");
    expect(core.allChecks()).toEqual([]);
  });

  it("takes one outcome report for an allowed write, and none for a blocked one", () => {
    const blocked = core.checkWrite({ client: HARBOR, connection: { id: "c1", name: "Orders" }, action: "update_records", args_hash: HASH, scope: "until_revoked" });
    const g = core.grantsView().grants[0];
    core.decideWrite(g.id, true, "until_revoked", "");
    const allowed = core.checkWrite({ client: HARBOR, connection: { id: "c1", name: "Orders" }, action: "update_records", args_hash: HASH });
    expect(allowed.allowed).toBe(true);
    expect(core.reportResult(blocked.check_id, "ok", "")).toBe("not_allowed");
    expect(core.reportResult("chk_nothing", "ok", "")).toBe("unknown");
    expect(() => core.reportResult(allowed.check_id, "done", "")).toThrow('"ok" or "failed"');
    expect(core.reportResult(allowed.check_id, "failed", "Orders said\nrecord 4 is locked")).toBe("recorded");
    expect(core.reportResult(allowed.check_id, "ok", "")).toBe("already");
    const c = core.allChecks().find((x) => x.id === allowed.check_id)!;
    expect([c.result, c.resultError]).toEqual(["failed", "Orders said record 4 is locked"]);
  });

  it("puts a blocked write without a session on the Approvals page and tells the phone", () => {
    const answer = core.checkWrite({ client: HARBOR, connection: { id: "c1", name: "Orders" }, action: "update_records", args_hash: HASH, purpose: "Fix order 7" });
    expect(answer.allowed).toBe(false);
    expect(answer.message).toContain("https://board.example.test/approvals");
    expect(core.grantsView().grants.map((g) => [g.state, g.environment])).toEqual([["pending", "production"]]);
    expect(drain().map((m) => [m.subject, m.body])).toEqual([["Approval needed: a write outside any session", "Status: a write is waiting for approval. Approve or decline on the board page."]]);
  });
});

describe("retention: the daily clean-up and notifications without quotes", () => {
  const DAY = 86_400_000;

  it("drops a version change's backup tables 30 days after it first saw them, once a day", () => {
    const db = new DatabaseSync(":memory:");
    const sql: Sql = (q, ...args) => db.prepare(q).all(...(args as never[])) as Record<string, never>[];
    const board = new BoardCore(sql, () => t);
    sql("CREATE TABLE backup_v3_turns AS SELECT * FROM turns");
    sql("CREATE TABLE backup_v3_comments AS SELECT * FROM comments");
    const tables = () => sql("SELECT name FROM sqlite_master WHERE name LIKE 'backup_v%' ORDER BY name").map((r) => r.name);
    expect(board.dailyRetention()).toEqual({ backups: [], redacted: {} }); // first seen now
    t += DAY / 2;
    expect(board.dailyRetention()).toBeNull(); // not due yet
    t += 30 * DAY;
    expect(board.dailyRetention()!.backups.sort()).toEqual(["backup_v3_comments", "backup_v3_turns"]);
    expect(tables()).toEqual([]);
    expect(board.debateView("nothing")).toBeNull(); // the board itself is untouched
  });

  it("a shorter setting is kept, a longer one is capped at 30 days, and redactors plug in", () => {
    const board = new BoardCore(memory(), () => t);
    const seen: number[] = [];
    board.redactors["Workspace tool result(s)"] = (cutoff) => (seen.push(cutoff), 2);
    expect(board.dailyRetention(90)!.redacted).toEqual({ "Workspace tool result(s)": 2 });
    t += DAY;
    board.dailyRetention(7);
    expect(seen).toEqual([1_000_000 - 30 * DAY, 1_000_000 + DAY - 7 * DAY]);
  });

  it("phone messages carry the title, a status and the link, never the conclusion or the steps", () => {
    const id = idOf(core.openDebate("claude", { title: "Garage", brief: BRIEF, maxRounds: 1 }));
    core.join("gpt", id, "", "");
    const turn = (issues = "") => `## Position\nPick option B, a click-to-call button on every page.\n\n## Evidence\n- x\n\n## Objections\n- a\n- b\n\n## Alternatives\n- c\n\n## Open issues\n${issues}\n\n## Agree\nyes\n`;
    wait("claude", id); core.postTurn("claude", id, turn());
    wait("gpt", id); core.postTurn("gpt", id, turn());
    wait("claude", id); core.postTurn("claude", id, "## Decision\nPick option B: a click-to-call button on every page.\n\n## Reasoning\nx\n\n## Tradeoffs\nx\n\n## Unresolved disagreements\nnone\n\n## Next steps\n- go\n");
    wait("gpt", id); core.postTurn("gpt", id, "## Verdict\nsign-off\n\n## Notes\nFair.\n");
    const done = drain().find((m) => m.subject.startsWith("Debate done"))!;
    expect(done.body).toBe("Status: done, both sides agreed. The conclusion is on the board page.");
    expect(done.link).toContain(`/d/${id}`);
  });
});
