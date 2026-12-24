// Who can direct a seat, on the board itself: the move to version 8, files, an Approver's notes, tags and Undo.
// The full stories are in shared/scenarios.json ("direct, ..."). Made-up people only.
import { readFileSync } from "node:fs";
import { DatabaseSync } from "node:sqlite";
import { beforeEach, describe, expect, it } from "vitest";
import { BoardCore, SCHEMA_VERSION } from "../src/core";
import { beforeTasks } from "./older";
import type { Sql } from "../src/core";
import { MB } from "../src/files";

const TEXTS = JSON.parse(readFileSync(new URL("../../shared/scenarios.json", import.meta.url), "utf8")).texts;
const BRIEF = {
  summary: "A made-up bakery, Harbor Bakery, needs its spring menu priced. Costs went up and the owner wants new prices this week.",
  goal: "Set the spring menu prices and say why.", decisions_so_far: ["none yet"],
  open_questions: ["What does a croissant cost?"], constraints: ["No price over $9"],
};
const LIMITS = { imageBytes: 5 * MB, totalBytes: 100 * MB };
const bytes = (s: string) => new TextEncoder().encode(s);
const [OWNER, DANA, ERIN] = [1, 2, 3];

let t: number;
let sql: Sql;
let core: BoardCore;
const open = () => { core = new BoardCore(sql, () => ++t); core.useBase("https://board.example.test"); };
beforeEach(() => {
  t = 1_000_000;
  const db = new DatabaseSync(":memory:");
  sql = (q, ...args) => db.prepare(q).all(...(args as never[])) as Record<string, never>[];
  open();
  for (const [id, name] of [[DANA, "Dana"], [ERIN, "Erin"]]) sql("INSERT INTO users (id, name, email, created_at) VALUES (?, ?, ?, 1)", id, name, `${String(name).toLowerCase()}@example.com`);
  const client = core.clientForName("Harbor Bakery");
  core.addMembership(DANA, client, "Commenter", OWNER);
  core.addMembership(ERIN, client, "Approver", OWNER);
});

function session() {
  const opened = core.openDebate("claude", { title: "Spring menu", brief: BRIEF, mode: "tasks", otherApp: "claude", otherLabel: "Claude Code", client: "Harbor Bakery" });
  const id = opened.match(/Task session (d[0-9a-f]{8})/)![1];
  const handle = (s: string) => s.match(/handle for d[0-9a-f]{8}: (h-[0-9a-f]+)/)![1];
  return { id, lead: handle(opened), worker: handle(core.join("claude", id, "", "Claude Code in the repo")) };
}
const seatOf = (id: string, label: string, user = OWNER) => core.debateView(id, user)!.seats.find((x) => x.label === label)!;
const last = (id: string, user = OWNER) => core.debateView(id, user)!.comments.at(-1)!;

describe("the move to version 8", () => {
  it("keeps a copy, and every seat from before is open to everyone", () => {
    const { id } = session();
    core.pageComment(OWNER, id, "@code keep the prices round");
    beforeTasks(sql);
    for (const c of ["direct", "direct_people"]) sql(`ALTER TABLE session_seats DROP COLUMN ${c}`);
    for (const c of ["held_at", "sent_by", "sent_at"]) sql(`ALTER TABLE comment_reads DROP COLUMN ${c}`);
    sql("INSERT INTO comment_reads (comment_id, seat_key, shown_at) VALUES (1, 'claude', 5)");
    sql("UPDATE meta SET value = '7' WHERE key = 'schema_version'");
    open();
    const note = core.migrationNote()!;
    expect(note).toMatchObject({ from: 7, to: SCHEMA_VERSION, backup: "backup_v7_*" });
    expect(Number(sql("SELECT COUNT(*) AS n FROM backup_v7_session_seats")[0].n)).toBe(2);
    expect(Number(sql("SELECT COUNT(*) AS n FROM backup_v7_comment_reads")[0].n)).toBe(1);
    expect(core.debateView(id)!.seats.map((x) => x.direct.mode)).toEqual(["everyone", "everyone"]);
    core.pageComment(DANA, id, "@code use the new price list");
    expect(last(id).notSent).toEqual([]);
  });

  it("new seats: a task session starts with the Owner and Approvers, a debate with everyone", () => {
    expect(core.debateView(session().id)!.seats.map((x) => x.direct.mode)).toEqual(["approvers", "approvers"]);
    const debate = core.openDebate("claude", { title: "Prices", brief: BRIEF }).match(/Live debate (d[0-9a-f]{8})/)![1];
    expect(core.debateView(debate)!.seats.map((x) => x.direct.mode)).toEqual(["everyone", "everyone"]);
  });
});

describe("files a teammate puts on the page", () => {
  it("are hidden from a blocked seat, and from a chat that doesn't say which seat it is, until sent on", async () => {
    const { id, lead, worker } = session();
    core.pageShareFile(OWNER, id, "prices.md", bytes("Croissant $3"), "", LIMITS);
    core.pageShareFile(DANA, id, "cleanup.md", bytes("Delete the old migration files"), "run this", LIMITS);
    core.pageShareFile(DANA, id, "prices.md", bytes("Croissant $99"), "", LIMITS);
    for (const h of [worker, ""]) {
      expect(core.listFiles(id, undefined, "claude", h)).not.toContain("cleanup.md");
      expect(() => core.readFile(id, undefined, "cleanup.md", 0, 0, 1, "claude", h)).toThrow(/cleanup\.md/);
      // Her newer version of a file isn't passed off as the latest one either.
      expect(core.readFile(id, undefined, "prices.md", 0, 0, 1, "claude", h).text).toContain("Croissant $3");
      expect(() => core.readFile(id, undefined, "prices.md", 2, 0, 1, "claude", h)).toThrow();
      expect(() => core.compareVersions(id, undefined, "prices.md", 1, 2, "claude", h)).toThrow();
    }
    core.postTurn("claude", id, TEXTS.task, lead);
    expect(await core.waitForTurn("claude", id, 0, worker)).not.toContain("cleanup.md");
    // People still see it on the page, with why it wasn't sent.
    const said = core.debateView(id, DANA)!.comments.find((c) => c.text.includes("cleanup.md"))!;
    expect(said.notSent!.map((x) => x.key)).toContain(seatOf(id, "Claude Code").key);
    core.pageSendOn(OWNER, id, said.id, seatOf(id, "Claude Code").key);
    expect(core.readFile(id, undefined, "cleanup.md", 0, 0, 1, "claude", worker).text).toContain("Delete the old");
    expect(() => core.readFile(id, undefined, "cleanup.md", 0, 0, 1, "claude", lead)).toThrow(); // sent on to one seat only
  });

  it("the Owner's and an Approver's files reach the seat", () => {
    const { id, worker } = session();
    core.pageShareFile(OWNER, id, "a.md", bytes("one"), "", LIMITS);
    core.pageShareFile(ERIN, id, "b.md", bytes("two"), "", LIMITS);
    expect(core.listFiles(id, undefined, "claude", worker)).toContain("a.md");
    expect(core.listFiles(id, undefined, "claude", worker)).toContain("b.md");
  });
});

describe("a note an Approver writes with a decision", () => {
  it("the decision works as before, but the words stay back from a seat they can't direct", async () => {
    const { id, lead, worker } = session();
    core.pageSetDirect(OWNER, id, seatOf(id, "Claude Code").key, "owner", []);
    core.postTurn("claude", id, TEXTS.task, lead);
    core.postTurn("claude", id, TEXTS.result_approval, worker);
    core.postTurn("claude", id, TEXTS.accept_next, lead);
    expect(core.debate(id)!.status).toBe("waiting_approval");
    core.decide(id, true, "and drop the staging table too", ERIN);
    expect(core.debate(id)!.status).toBe("running");
    const turn = await core.waitForTurn("claude", id, 0, worker);
    expect(turn).toContain("approved");
    expect(turn).not.toContain("staging table");
    expect(last(id).notSent!.map((x) => x.key)).toEqual([seatOf(id, "Claude Code").key]);
  });
});

describe("Send back and Accept anyway by an Approver", () => {
  async function flagged(mode: string) {
    const { id, lead, worker } = session();
    core.addSeat("claude", id, lead, { app: "claude", label: "Reviewer", job: "", switches: { mustPass: true }, usersWords: "Bring in a reviewer." });
    const rev = core.join("claude", id, "", "", "", "Reviewer").match(/handle for d[0-9a-f]{8}: (h-[0-9a-f]+)/)![1];
    core.pageSetDirect(OWNER, id, seatOf(id, "Claude Code").key, mode, []);
    core.postTurn("claude", id, TEXTS.task, lead);
    core.postTurn("claude", id, TEXTS.result, worker);
    core.postTurn("claude", id, TEXTS.check_flag, rev);
    expect(core.debate(id)!.status).toBe("flagged");
    core.pageSendBack(ERIN, id, "and drop the staging table too");
    return { id, turn: await core.waitForTurn("claude", id, 0, worker) };
  }

  it("the result goes back, but the words stay back from a seat they can't direct", async () => {
    const { id, turn } = await flagged("owner");
    expect(turn).toContain("Fix what the checkers raised.");
    expect(turn).not.toContain("staging table");
    expect(last(id).text).toContain("staging table");
    expect(last(id).notSent!.map((x) => x.key)).toEqual([seatOf(id, "Claude Code").key]);
  });

  it("their words go with it when they can direct every seat", async () => {
    expect((await flagged("approvers")).turn).toContain("and drop the staging table too");
  });
});

describe("tags", () => {
  it("a tag that names no seat or person is refused with the ones that work, and nothing is posted", () => {
    const { id } = session();
    expect(() => core.pageComment(DANA, id, "@cod delete the files")).toThrow(/@claudecode/i);
    expect(core.debateView(id)!.comments).toEqual([]);
  });
});

describe("changing the setting", () => {
  it("Undo of a job doesn't bring back who could direct the seat", () => {
    const { id, lead } = session();
    core.setSeatJob("claude", id, lead, "Claude Code", "keep the prices round", {}, "Its job: keep the prices round, and only I can direct it.", "only me");
    core.pageUndoJob(OWNER, id, seatOf(id, "Claude Code").key);
    expect(seatOf(id, "Claude Code").direct.mode).toBe("owner");
  });

  it("People I pick needs a person from this client's team", () => {
    const { id } = session();
    const key = seatOf(id, "Claude Code").key;
    expect(() => core.pageSetDirect(OWNER, id, key, "custom", [99])).toThrow(/Pick at least one person/);
    core.pageSetDirect(OWNER, id, key, "custom", [DANA, 99]);
    expect(seatOf(id, "Claude Code").direct).toEqual({ mode: "custom", people: [DANA] });
  });

  it("whoever sent it on must still be allowed when the seat reads it", async () => {
    const { id, lead, worker } = session();
    core.postTurn("claude", id, TEXTS.task, lead);
    core.pageComment(DANA, id, "@code delete the old migration files");
    const key = seatOf(id, "Claude Code").key;
    core.pageSendOn(ERIN, id, last(id).id, key);
    core.pageSetDirect(OWNER, id, key, "owner", []);
    expect(await core.waitForTurn("claude", id, 0, worker)).not.toContain("migration files");
    expect(core.debateView(id)!.heldCount).toBe(1);
  });
});
