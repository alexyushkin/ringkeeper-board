// Every verdict is tied to the exact version it checked: late verdicts are kept but never counted, re-verdicts
// replace the earlier one, the page's buttons name their version, and reads default to the version under check.
// Fake chats only.
import { DatabaseSync } from "node:sqlite";
import { beforeEach, describe, expect, it } from "vitest";
import { BoardCore } from "../src/core";
import type { Sql } from "../src/core";
import { checkFormat } from "../src/rules";

const BRIEF = {
  summary: "A made-up bakery, Harbor Bakery, wants a one-page spring menu with prices and allergy notes, written for its website.",
  goal: "A finished menu page the owner can paste into the website.",
  decisions_so_far: ["none yet"],
  open_questions: ["Which items and prices go on the spring menu?"],
  constraints: ["No claims that can't be checked"],
};
const TASK = "## Task\nWrite the spring menu page: six items with prices and allergy notes, in plain English.\n\n## Acceptance criteria\n- six items, each priced\n- allergy notes on each\n";
const result = (v: number, extra = "") => `## Result\nVersion ${v}: six items with prices and allergy notes, ready to paste.${extra}\n\n## Needs approval\n- none\n`;
const PASS = "## Verdict\npass\n\n## Notes\nEvery claim checks out against the brief.\n";
const FIX = "## Verdict\nfix\n\n## Notes\nTwo prices don't match the brief.\n\n## Changes\n- Make the croissant $3.50\n";
const FLAG = "## Verdict\nflag for user\n\n## Notes\nThe gluten-free claim on the rye loaf can't be checked; the owner should decide.\n";

let db: DatabaseSync;
let sql: Sql;
let t = 1_000_000;
let core: BoardCore;
const open = () => { core = new BoardCore(sql, () => ++t); core.useBase("https://board.example.test"); };
beforeEach(() => {
  t = 1_000_000;
  db = new DatabaseSync(":memory:");
  sql = (q, ...args) => db.prepare(q).all(...(args as never[])) as Record<string, never>[];
  open();
});
const idOf = (text: string) => text.match(/(?:Live debate|Task session) (d[0-9a-f]{8})/)![1];
const handleOf = (text: string) => text.match(/handle for d[0-9a-f]{8}: (h-[0-9a-f]+)/)![1];
const view = (id: string) => core.debateView(id)!;
const status = (id: string) => view(id).debate.status;
const label = (id: string, key: string) => view(id).seats.find((s) => s.key === key)?.label ?? key;
const pending = (id: string) => view(id).pendingChecks.map((k) => label(id, k)).sort();

async function team(sw: { fact?: boolean; rev?: boolean } = {}) {
  const opened = core.openDebate("claude", { title: "Spring menu", brief: BRIEF, mode: "tasks", otherApp: "claude", otherLabel: "Claude Code" });
  const id = idOf(opened);
  const lead = handleOf(opened);
  const worker = handleOf(core.join("claude", id, "", "repo"));
  core.addSeat("claude", id, lead, { app: "gpt", label: "Fact-checker", job: "fact-check every claim", switches: { mustPass: true, seesEveryVersion: sw.fact },
    usersWords: "Bring in a fact-checker to fact-check every claim; it must pass every result." });
  core.addSeat("claude", id, lead, { app: "claude", label: "Reviewer", job: "review every result", switches: { mustPass: true, seesEveryVersion: sw.rev },
    usersWords: "And a reviewer to review every result; it must pass results." });
  const fact = handleOf(core.join("gpt", id, "", "Fact-check chat", "", "Fact-checker"));
  const rev = handleOf(core.join("claude", id, "", "Reviewer chat", "", "Reviewer"));
  await core.waitForTurn("claude", id, 0, lead);
  core.postTurn("claude", id, TASK, lead);
  return { id, lead, worker, fact, rev };
}
const revisionOf = (text: string) => text.match(/\bv\d+-[0-9a-f]{12}\b/)![0];

describe("verdicts count only for the version they checked", () => {
  it("a late pass on version 1 is kept and shown but doesn't count for version 2", async () => {
    const { id, lead, worker, fact, rev } = await team();
    core.postTurn("claude", id, result(1), worker);
    const shown = await core.waitForTurn("claude", id, 0, rev);
    const v1 = revisionOf(shown);
    expect(shown).toContain(`## Checked\n${v1}`);
    core.postTurn("gpt", id, FLAG, fact);
    core.pageSendBack(1, id, "Check the rye claim.");
    core.postTurn("claude", id, result(2), worker);
    const late = core.postTurn("claude", id, PASS, rev);
    expect(late).toContain(`You checked v1 (${v1}). The current version is v2`);
    expect(late).toContain("so your verdict doesn't count for it");
    expect(status(id)).toBe("in_review");
    expect(pending(id)).toEqual(["Fact-checker", "Reviewer"]);
    const stale = view(id).turns.filter((x) => x.stale);
    expect(stale.map((x) => [x.revision, x.sections.Verdict])).toEqual([[v1, "pass"]]);
    expect(await core.waitForTurn("claude", id, 0, lead)).toContain("Still");
    expect(core.getStatus(id)).toContain("Still to pass it: Fact-checker and Reviewer");
  });

  it("a checker that names the version it checked is held to it, even after it was shown a newer one", async () => {
    const { id, worker, fact, rev } = await team();
    core.postTurn("claude", id, result(1), worker);
    const v1 = revisionOf(await core.waitForTurn("claude", id, 0, rev));
    core.postTurn("gpt", id, FLAG, fact);
    core.pageSendBack(1, id, "Check the rye claim.");
    core.postTurn("claude", id, result(2), worker);
    const v2 = revisionOf(await core.waitForTurn("claude", id, 0, rev));
    expect(v2).not.toBe(v1);
    expect(core.postTurn("claude", id, `## Checked\n${v1}\n\n${PASS}`, rev)).toContain("You checked v1");
    expect(core.postTurn("claude", id, `## Checked\n${v2}\n\n${PASS}`, rev)).toContain("Still waiting for Fact-checker");
  });

  it("a checker may change its verdict while the version is being checked; the newest counts and both stay", async () => {
    const { id, lead, worker, fact, rev } = await team();
    core.postTurn("claude", id, result(1), worker);
    expect(core.postTurn("gpt", id, FIX, fact)).toContain("Still waiting for Reviewer");
    expect(core.postTurn("gpt", id, PASS, fact)).toContain("Posted your new verdict on v1; it replaces your earlier one, which stays on record");
    expect(core.postTurn("claude", id, PASS, rev)).toContain("Every checker passed it");
    expect(view(id).turns.filter((x) => x.kind === "check").map((x) => x.sections.Verdict)).toEqual(["fix", "pass", "pass"]);
    expect(await core.waitForTurn("claude", id, 0, lead)).toContain("checked and passed by Fact-checker and Reviewer");
  });

  it("once a version moved on, a verdict on it is refused, not counted", async () => {
    const { id, worker, fact, rev } = await team();
    core.postTurn("claude", id, result(1), worker);
    core.postTurn("gpt", id, FLAG, fact);
    core.pageAcceptAnyway(1, id, "Fine by me.");
    expect(core.postTurn("claude", id, PASS, rev)).toContain("Nothing was posted: version v1 already moved on");
  });

  it("a fix or flag on the current version always blocks it", async () => {
    const { id, worker, fact, rev } = await team();
    core.postTurn("claude", id, result(1), worker);
    core.postTurn("claude", id, PASS, rev);
    expect(core.postTurn("gpt", id, FLAG, fact)).toContain("flagged for the user");
    expect(status(id)).toBe("flagged");
  });
});

describe("Must see every version", () => {
  it("is on by default for a seat that must pass results, and turning Must pass results on turns it on", async () => {
    const { id, lead } = await team();
    expect(view(id).seats.filter((s) => s.mustPass).every((s) => s.seesEveryVersion)).toBe(true);
    core.setSeatJob("claude", id, lead, "Reviewer", undefined, { mustPass: false, seesEveryVersion: false }, "The reviewer doesn't need to pass results any more.");
    expect(view(id).seats.find((s) => s.label === "Reviewer")!.seesEveryVersion).toBe(false);
    core.setSeatJob("claude", id, lead, "Reviewer", undefined, { mustPass: true }, "The reviewer must pass results again.");
    expect(view(id).seats.find((s) => s.label === "Reviewer")!.seesEveryVersion).toBe(true);
  });

  it("off: a pass is kept through other checkers' fixes, but not through the user's Send back", async () => {
    const { id, worker, fact, rev } = await team({ fact: false, rev: false });
    core.postTurn("claude", id, result(1), worker);
    core.postTurn("gpt", id, PASS, fact);
    core.postTurn("claude", id, FIX, rev);
    core.postTurn("claude", id, result(2), worker);
    expect(pending(id)).toEqual(["Reviewer"]);
    expect(core.getStatus(id)).toContain('Fact-checker: passed v1, kept because "Must see every version" is off');
    expect(core.postTurn("gpt", id, PASS, fact)).toContain("Nothing was posted");
    core.postTurn("claude", id, FLAG, rev);
    core.pageSendBack(1, id, "Redo the prices.");
    core.postTurn("claude", id, result(3), worker);
    expect(pending(id)).toEqual(["Fact-checker", "Reviewer"]);
  });
});

describe("the page's buttons name their version", () => {
  it("Accept anyway pressed on an older version is refused", async () => {
    const { id, worker, fact } = await team();
    core.postTurn("claude", id, result(1), worker);
    const v1 = view(id).revision;
    core.postTurn("gpt", id, FLAG, fact);
    core.pageSendBack(1, id, "Redo it.", v1);
    core.postTurn("claude", id, result(2), worker);
    core.postTurn("gpt", id, FLAG, fact);
    expect(() => core.pageAcceptAnyway(1, id, "", v1)).toThrow("version v2 is current now");
    expect(() => core.pageAcceptAnyway(1, id, "", "")).toThrow("changed since you opened the page");
    core.pageAcceptAnyway(1, id, "", view(id).revision);
    expect(status(id)).toBe("running");
  });

  it("the page shows each verdict next to its version", async () => {
    const { id, worker, fact, rev } = await team();
    core.postTurn("claude", id, result(1), worker);
    core.postTurn("gpt", id, PASS, fact);
    core.postTurn("claude", id, FIX, rev);
    core.postTurn("claude", id, result(2), worker);
    core.postTurn("gpt", id, PASS, fact);
    const v = view(id);
    expect(v.versionLines).toEqual(["Fact-checker: passed v2", "Reviewer: still has to check v2"]);
  });
});

describe("files under check", () => {
  it("a result covers the files it names, and reads default to those versions while it is checked", async () => {
    const { id, worker, fact, rev } = await team();
    const limits = { imageBytes: 5 * 1024 * 1024, totalBytes: 1024 * 1024 * 1024 };
    core.shareFile("claude", { debateId: id, name: "menu.md", text: "Croissant $3.00", handle: worker }, limits);
    core.shareFile("claude", { debateId: id, name: "notes.md", text: "draft notes", handle: worker }, limits);
    core.postTurn("claude", id, result(1, " The page is in menu.md."), worker);
    const files = view(id).turns.find((x) => x.kind === "result")!.files!;
    expect(files.map((f) => [f.name, f.version])).toEqual([["menu.md", 1]]);
    expect(await core.waitForTurn("gpt", id, 0, fact)).toContain("- menu.md version 1");
    core.shareFile("claude", { debateId: id, name: "menu.md", text: "Croissant $3.50", handle: worker }, limits);
    expect(core.readFile(id, undefined, "menu.md").text).toContain("Croissant $3.00");
    expect(core.readFile(id, undefined, "menu.md", 2).text).toContain("Croissant $3.50");
    core.postTurn("gpt", id, PASS, fact);
    core.postTurn("claude", id, PASS, rev);
    expect(core.readFile(id, undefined, "menu.md").text).toContain("Croissant $3.50");
  });

  it("a result that names no file covers the files shared during its task", async () => {
    const { id, worker } = await team();
    const limits = { imageBytes: 5 * 1024 * 1024, totalBytes: 1024 * 1024 * 1024 };
    core.shareFile("claude", { debateId: id, name: "menu.md", text: "Croissant $3.00", handle: worker }, limits);
    core.postTurn("claude", id, result(1), worker);
    expect(view(id).turns.find((x) => x.kind === "result")!.files!.map((f) => f.name)).toEqual(["menu.md"]);
  });
});

describe("the move to version 7", () => {
  it("keeps a copy, gives old results their ids and old checks the id of the result before them", async () => {
    const { id, worker, fact } = await team();
    core.postTurn("claude", id, result(1), worker);
    core.postTurn("gpt", id, PASS, fact);
    const before = view(id).turns.map((x) => x.revision);
    sql("UPDATE turns SET revision = '', files_json = '[]'");
    sql("UPDATE meta SET value = '6' WHERE key = 'schema_version'");
    open();
    expect(core.migrationNote()?.from).toBe(6);
    expect(view(id).turns.map((x) => x.revision)).toEqual(before);
    expect(Number(sql("SELECT COUNT(*) AS n FROM backup_v6_turns")[0].n)).toBeGreaterThan(0);
    expect(Number(sql("SELECT COUNT(*) AS n FROM backup_v6_files")[0].n)).toBe(0);
  });
});

describe("the verdict format", () => {
  it("names the version", () => {
    expect(checkFormat("v2-0123456789ab")).toContain("## Checked\nv2-0123456789ab");
  });
});
