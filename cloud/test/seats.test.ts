// Multi-seat: seats with their own ids and keys, found by handle; an old two-seat session migrates and runs as
// before; two seats of the same app (this Claude chat leads, Claude Code works) can share a session.
import { DatabaseSync } from "node:sqlite";
import { beforeEach, describe, expect, it } from "vitest";
import { BoardCore, SCHEMA_VERSION } from "../src/core";
import { beforeTasks } from "./older";
import type { Sql } from "../src/core";

const BRIEF = {
  summary: "A made-up garage door company wants more calls from its website. It gets 40 visits a day and 2 calls a week.",
  goal: "Pick one change to test first and say why.",
  decisions_so_far: ["none yet"],
  open_questions: ["Which change brings the most calls for the least work?"],
  constraints: ["Budget under $500"],
};
const TASK = "## Task\nList the three cheapest website changes that could bring more calls, with a price for each.\n\n## Acceptance criteria\n- three changes, each priced\n";
const RESULT = "## Result\nThree changes: click-to-call ($0), faster page ($200), Google profile ($0).\n\n## Needs approval\n- none\n";
const ACCEPT = "## Verdict\naccept\n\n## Notes\nAll three priced and cheap enough.\n";

function memory(): { sql: Sql } {
  const db = new DatabaseSync(":memory:");
  return { sql: (q, ...args) => db.prepare(q).all(...(args as never[])) as Record<string, never>[] };
}
let t = 1_000_000;
let sql: Sql;
let core: BoardCore;
beforeEach(() => {
  t = 1_000_000;
  sql = memory().sql;
  core = new BoardCore(sql, () => t);
  core.useBase("https://board.example.test");
});
const idOf = (text: string) => text.match(/(?:Live debate|Task session) (d[0-9a-f]{8})/)![1];
const handleOf = (text: string) => text.match(/handle for d[0-9a-f]{8}: (h-[0-9a-f]+)/)![1];

describe("seats with their own ids", () => {
  it("gives each seat an id and a key, and finds it by handle", () => {
    const id = idOf(core.openDebate("claude", { title: "Two", brief: BRIEF }));
    const view = core.debateView(id)!;
    expect(view.seats.map((s) => [s.key, s.app, s.label])).toEqual([["claude", "claude", "Claude"], ["gpt", "gpt", "ChatGPT"]]);
    expect(new Set(view.seats.map((s) => s.id)).size).toBe(2);
    const h = handleOf(core.join("gpt", id, "", ""));
    expect(core.debateView(id)!.seats.find((s) => s.key === "gpt")!.handle).toBe(h);
    expect(() => core.postTurn("claude", id, "x", h)).toThrow("is for the ChatGPT seat");
  });

  it("this Claude chat leads and a second Claude chat (or Claude Code) does the work", async () => {
    const opened = core.openDebate("claude", { title: "Same app", brief: BRIEF, mode: "tasks", otherApp: "claude", otherLabel: "Claude Code" });
    const id = idOf(opened);
    const lead = handleOf(opened);
    expect(opened).toContain("it assigns tasks to Claude Code");
    expect(core.debateView(id)!.seats.map((s) => [s.key, s.app, s.label, s.givesWork])).toEqual([["claude", "claude", "Claude", true], ["s2", "claude", "Claude Code", false]]);
    const joined = core.join("claude", id, "", "Claude Code in the repo");
    expect(joined).toContain(`is the worker in task session ${id}`);
    const worker = handleOf(joined);
    expect(await core.waitForTurn("claude", id, 0, lead)).toContain("Write task 1");
    expect(core.postTurn("claude", id, TASK, lead)).not.toContain("Not posted");
    expect(await core.waitForTurn("claude", id, 0, worker)).toContain("Task 1 from the Claude chat");
    // The lead's handle can't post the worker's result.
    expect(core.postTurn("claude", id, RESULT, lead)).toContain("It isn't this chat's turn");
    expect(core.postTurn("claude", id, RESULT, worker)).not.toContain("Not posted");
    expect(await core.waitForTurn("claude", id, 0, lead)).toContain("The Claude Code chat's result for task 1");
    expect(core.postTurn("claude", id, ACCEPT, lead)).toContain("next you test the real product");
    expect(core.postTurn("claude", id, "## Tested\n- Opened it and tried every page.\n\n## Failed\nnone\n\n## Not tested\nnone\n", lead)).toContain("accepted");
    expect(core.debateView(id)!.debate.status).toBe("done");
    // Each turn points at its seat's id.
    const rows = sql("SELECT author, seat_id FROM turns WHERE debate_id = ? ORDER BY id", id);
    const ids = Object.fromEntries(core.debateView(id)!.seats.map((s) => [s.key, s.id]));
    expect(rows.map((r) => [r.author, r.seat_id])).toEqual([["claude", ids.claude], ["s2", ids.s2], ["claude", ids.claude], ["claude", ids.claude]]);
  });

  it("a chat without a handle still finds its seat by app, and the seat says which one it took", () => {
    const id = idOf(core.openDebate("gpt", { title: "No handle", brief: BRIEF }));
    core.join("claude", id, "", "");
    expect(() => core.join("gpt", id, "", "")).toThrow("is the chat that opened it");
  });
});

describe("migration to version 6", () => {
  it("turns each old (session, app) seat into a seat with an id, keeps the turns and comments, and the session runs on", async () => {
    const id = idOf(core.openDebate("claude", { title: "Old one", brief: BRIEF, mode: "tasks" }));
    core.join("gpt", id, "Business", "Old worker");
    await core.waitForTurn("claude", id, 0);
    core.postTurn("claude", id, TASK);
    core.addComment(id, "Keep it under $500.");
    beforeTasks(sql);
    // Make it look like a version 5 board: seats in the old table, reads in the old columns.
    sql(`CREATE TABLE IF NOT EXISTS seats (debate_id TEXT NOT NULL, app TEXT NOT NULL, joined_at INTEGER, last_seen INTEGER, project TEXT NOT NULL DEFAULT '',
         chat TEXT NOT NULL DEFAULT '', link TEXT NOT NULL DEFAULT '', nudged_for INTEGER, handle TEXT, openai_session TEXT NOT NULL DEFAULT '',
         session_mismatches INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (debate_id, app))`);
    sql(`INSERT INTO seats (debate_id, app, joined_at, last_seen, project, chat, handle) SELECT debate_id, key, joined_at, last_seen, project, chat, handle FROM session_seats`);
    const cid = Number(sql("SELECT id FROM comments WHERE debate_id = ?", id)[0].id);
    sql("UPDATE comments SET read_by_claude_turn = 1, shown_claude_at = 5 WHERE id = ?", cid);
    sql("DELETE FROM session_seats");
    sql("DELETE FROM comment_reads");
    sql("UPDATE turns SET seat_id = NULL");
    sql("UPDATE debates SET partner = ''");
    sql("UPDATE meta SET value = '5' WHERE key = 'schema_version'");
    core = new BoardCore(sql, () => t);
    core.useBase("https://board.example.test");
    const note = core.migrationNote()!;
    expect(note).toMatchObject({ from: 5, to: SCHEMA_VERSION, backup: "backup_v5_*" });
    expect(note.after).toMatchObject({ seats: 2, turns_with_seat: 1, comment_reads: 1 });
    const v = core.debateView(id)!;
    expect(v.seats.map((s) => [s.key, s.label, s.givesWork, s.chat])).toEqual([["claude", "Claude", true, ""], ["gpt", "ChatGPT", false, "Old worker"]]);
    expect(v.debate.partner).toBe("gpt");
    expect(v.comments[0].readBy.claude).toBe(1);
    expect(Number(sql("SELECT COUNT(*) AS n FROM backup_v5_seats")[0].n)).toBe(2);
    // The worker carries on as before.
    expect(await core.waitForTurn("gpt", id, 0)).toContain("Task 1 from the Claude chat");
    // It still has to answer the comment it was shown.
    expect(core.postTurn("gpt", id, `${RESULT}\n## Replies to comments\n- c${cid}: All three stay under $500.\n`)).not.toContain("Not posted");
  });
});
