// Several tasks at once in one session: two workers side by side, a task that waits for another, and approvals, checks
// and versions that belong to one task only. Fake chats, a fake worker and a fake runner only.
import { DatabaseSync } from "node:sqlite";
import { beforeEach, describe, expect, it } from "vitest";
import { BoardCore, NUDGE_MS, SCHEMA_VERSION } from "../src/core";
import type { DebateView, Sql } from "../src/core";
import { FormatError } from "../src/rules";
import { isPlan, overall, parseLeadReview, parsePlan, ready, stuck } from "../src/tasks";
import type { PlanFor, Task } from "../src/tasks";
import { debatePage } from "../src/web";
import { beforeTasks } from "./older";

const BRIEF = {
  summary: "A made-up bakery, Harbor Bakery, wants a menu page, a demo site that shows it, and an export of the menu as a file.",
  goal: "The export works and the demo site uses it.",
  decisions_so_far: ["none yet"], open_questions: ["Which format should the export use?"], constraints: ["No claims that can't be checked"],
};
const T = (what: string, who = "", waits = "") => `## Task\n${what}, exactly as the brief describes it.\n\n${who && `## For\n${who}\n\n`}${waits && `## Waits for\n${waits}\n\n`}## Acceptance criteria\n- it does what the task says\n`;
const R = (what = "Done as asked, with the test output.", asks = "- none") => `## Result\n${what} It is ready for a look.\n\n## Needs approval\n${asks}\n`;
const V = (rev: string, verdict = "accept", more = "") => `${rev && `## Reviewed\n${rev}\n\n`}## Verdict\n${verdict}\n\n## Notes\nChecked against the criteria.\n${more && `\n${more}`}`;
const CHECK = (verdict: string, rev = "") => `${rev && `## Checked\n${rev}\n\n`}## Verdict\n${verdict}\n\n## Notes\nRead it against the criteria.\n${verdict === "fix" ? "\n## Changes\n- name the file format\n" : ""}`;
const A = "a".repeat(40);
const OFFERS = [{ name: "publish", command: "npm publish" }];

let t = 1_000_000;
let core: BoardCore;
let sql: Sql;
let asked: string[] = [];
beforeEach(() => {
  t = 1_000_000;
  const db = new DatabaseSync(":memory:");
  sql = (q, ...args) => { asked.push(q); return db.prepare(q).all(...(args as never[])) as Record<string, never>[]; };
  core = new BoardCore(sql, () => ++t);
  core.useBase("https://board.example.test");
});
const view = (id: string): DebateView => core.debateView(id)!;
const keyOf = (id: string, label: string) => view(id).seats.find((s) => s.label === label)!.key;
const task = (id: string, n: number) => view(id).tasks!.find((x) => x.n === n)!;
const states = (id: string) => view(id).tasks!.map((x) => x.status);
const subjects = () => core.dueOutbox().map((m) => { core.outboxSent(m); return m.subject; });

/** This Claude chat leads; the worker program holds "Export" and "Demo site"; in a project with a runner if asked. */
async function team(o: { project?: boolean; checker?: boolean; most?: number } = {}) {
  const opened = core.openDebate("claude", { title: "Menu export", brief: BRIEF, mode: "tasks", otherApp: "claude", otherLabel: "Export", maxRounds: o.most ?? 12 });
  const id = opened.match(/d[0-9a-f]{8}/)![0];
  const lead = opened.match(/h-[0-9a-f]+/)![0];
  core.addSeat("claude", id, lead, { app: "claude", label: "Demo site", job: "", switches: {}, usersWords: "add a worker for the demo site" });
  let checker = "";
  if (o.checker) {
    core.addSeat("claude", id, lead, { app: "gpt", label: "Reviewer", job: "Check every result.", switches: { mustPass: true }, usersWords: "add a reviewer who must pass results. Check every result." });
    checker = core.join("gpt", id, "", "", "", "Reviewer").match(/h-[0-9a-f]+/)![0];
  }
  const project = o.project ? core.pageAddProject(1, "Harbor export", null) : 0;
  const runner = project ? await core.makeRunnerKey(1, project) : "";
  if (project) {
    core.pageSetProject(1, id, project);
    await core.runnerNext(runner, OFFERS);
  }
  const exp = await core.makeWorkerKey(1, id, keyOf(id, "Export"));
  const demo = await core.makeWorkerKey(1, id, keyOf(id, "Demo site"));
  return { id, lead, checker, exp, demo, runner, project };
}
type Team = Awaited<ReturnType<typeof team>>;
const lead = (s: Team, text: string) => core.postTurn("claude", s.id, text, s.lead);
const next = async (key: string, have?: string) => (await core.workerNext(key, "pc-1", { have, commands: [] }))!;
/** The worker of one seat takes its work and answers it. */
async function work(key: string, text: string) {
  const w = await next(key);
  expect(w.state, JSON.stringify(w)).toBe("work");
  return (await core.workerPost(key, "pc-1", w.step!, text))!;
}

describe("two workers side by side", () => {
  it("each gets its own task at once, and the lead reviews whichever comes first", async () => {
    const s = await team();
    expect(await core.waitForTurn("claude", s.id, 0, s.lead)).toContain('- "Demo site"');
    const said = lead(s, `${T("Write the menu export", "Export")}\n${T("Draw the demo page", "Demo site")}`);
    expect(said).toContain("Task 1, for Export: started.");
    expect(said).toContain("Task 2, for Demo site: started.");
    const [a, b] = [await next(s.exp), await next(s.demo)];
    expect([a.state, b.state]).toEqual(["work", "work"]);
    expect(a.turn).toContain("Write the menu export");
    expect(a.turn).not.toContain("Draw the demo page");
    expect(b.turn).toContain("Draw the demo page");
    expect((await core.workerPost(s.demo, "pc-1", b.step!, R("The demo page is drawn.")))!.status).toBe("posted");
    // The export worker's work is untouched by that.
    expect(await next(s.exp, a.step)).toEqual({ state: "work", session: s.id, title: "Menu export", seat: "Export", step: a.step });
    const turn = await core.waitForTurn("claude", s.id, 0, s.lead);
    expect(turn).toContain("result for task 2");
    expect(turn).toContain(`## Reviewed\n${task(s.id, 2).revision}`);
    lead(s, V(task(s.id, 2).revision));
    expect(states(s.id)).toEqual(["running", "done"]);
    expect(view(s.id).debate.status).toBe("running");
    await core.workerPost(s.exp, "pc-1", a.step!, R("The export is written."));
    await core.waitForTurn("claude", s.id, 0, s.lead);
    expect(lead(s, V(task(s.id, 1).revision))).toContain("Every task of round 1 is finished");
    expect(lead(s, "## Tested\n- Opened it and tried every page.\n\n## Failed\nnone\n\n## Not tested\nnone\n")).toContain("The collaboration is finished");
    expect(view(s.id).debate).toMatchObject({ status: "done", outcome: "accepted" });
    expect(subjects().filter((x) => x.startsWith("Tasks done"))).toHaveLength(1);
  });

  it("two results waiting at once: a review counts for the version it names, and never for the other task", async () => {
    const s = await team();
    lead(s, `${T("Write the menu export", "Export")}\n${T("Draw the demo page", "Demo site")}`);
    // The same words from both: still two versions with ids of their own.
    await work(s.exp, R());
    await work(s.demo, R());
    const [one, two] = [task(s.id, 1).revision, task(s.id, 2).revision];
    expect(one).not.toBe(two);
    expect(await core.waitForTurn("claude", s.id, 0, s.lead)).toContain(one);
    expect(lead(s, V("v1-000000000000"))).toContain("Nothing was posted");
    lead(s, V(two, "revise"));
    expect(states(s.id)).toEqual(["running", "running"]);
    expect((await next(s.demo)).turn).toContain("Checked against the criteria");
    expect((await next(s.exp)).state).toBe("wait");
    // The lead was handed task 1 before; what it posts without a version is for that one.
    lead(s, V("", "stop"));
    expect(task(s.id, 1).words).toBe("stopped by the lead");
    expect(task(s.id, 2).status).toBe("running");
  });

  it("a seat does one task at a time, in order", async () => {
    const s = await team();
    lead(s, `${T("Write the menu export", "Export")}\n${T("Document the menu export", "Export")}`);
    expect(task(s.id, 2).words).toBe("starts when Export is done with task 1");
    await work(s.exp, R());
    expect((await next(s.exp)).state).toBe("wait");
    lead(s, V(task(s.id, 1).revision));
    expect((await next(s.exp)).turn).toContain("Document the menu export");
  });

  it("what one seat shared isn't counted into the other seat's result", async () => {
    const s = await team();
    lead(s, `${T("Write the menu export", "Export")}\n${T("Draw the demo page", "Demo site")}`);
    const limits = { imageBytes: 5e6, totalBytes: 1e9 };
    const handle = (label: string) => String(sql("SELECT handle FROM session_seats WHERE debate_id = ? AND label = ?", s.id, label)[0].handle);
    core.shareFile("claude", { debateId: s.id, name: "export.txt", text: "croissant,3.50", handle: handle("Export") }, limits);
    core.shareFile("claude", { debateId: s.id, name: "page.txt", text: "Croissant $3.50", handle: handle("Demo site") }, limits);
    await work(s.demo, R());
    expect(view(s.id).turns.at(-1)!.files!.map((f) => f.name)).toEqual(["page.txt"]);
  });
});

describe("a task that waits for another", () => {
  it("starts once the first is accepted and what the user approved for it ran well, and gets its result", async () => {
    const s = await team({ project: true });
    lead(s, `${T("Write the menu export", "Export")}\n${T("Use the new export in the demo", "Demo site", "task 1")}`);
    expect(task(s.id, 2).words).toBe("starts after task 1");
    expect((await next(s.demo)).state).toBe("wait");
    await work(s.exp, R("Export 2.0 writes CSV.", `- publish at commit ${A}`));
    lead(s, V(task(s.id, 1).revision));
    expect(task(s.id, 1).status).toBe("waiting_approval");
    expect(view(s.id).debate).toMatchObject({ status: "waiting_approval" });
    expect((await next(s.demo)).state).toBe("wait");
    core.pageDecideWrite(1, view(s.id).actions![0].id, true, "once", "");
    const o = (await core.runnerNext(s.runner, OFFERS))!;
    expect(o.state).toBe("run");
    await core.runnerStart(s.runner, o.id!, o.command!, o.commit!, o.revision!);
    expect((await next(s.demo)).state).toBe("wait");
    await core.runnerDone(s.runner, o.id!, "ok", 0, "");
    // Its worker reports what happened, the lead accepts, and only then does the demo start.
    expect((await next(s.demo)).state).toBe("wait");
    await work(s.exp, R("Published 2.0."));
    lead(s, V(task(s.id, 1).revision));
    const w = await next(s.demo);
    expect(w.turn).toContain("It builds on task 1, which is done");
    expect(w.turn).toContain("Published 2.0.");
  });

  it("doesn't start when the publish failed: the lead decides, and can drop it, start it anyway or give out another", async () => {
    const s = await team({ project: true });
    lead(s, `${T("Write the menu export", "Export")}\n${T("Use the new export in the demo", "Demo site", "task 1")}`);
    await work(s.exp, R("Export 2.0.", `- publish at commit ${A}`));
    lead(s, V(task(s.id, 1).revision));
    core.pageDecideWrite(1, view(s.id).actions![0].id, false, "once", "not today");
    expect(await core.waitForTurn("claude", s.id, 0, s.lead)).toContain("DECLINED");
    expect(lead(s, V(task(s.id, 1).revision))).toContain("Task 2 won't start by itself");
    expect(view(s.id).debate.status).toBe("running");
    expect((await next(s.demo)).state).toBe("wait");
    const ask = await core.waitForTurn("claude", s.id, 0, s.lead);
    expect(ask).toContain("ended without finishing");
    expect(lead(s, "## Start anyway\n- task 1")).toContain("Not posted");
    expect(lead(s, "## Start anyway\n- task 2")).toContain("Task 2, for Demo site: started.");
    // It is told that what it builds on isn't finished, with what there is.
    const { turn } = await next(s.demo);
    expect(turn).toContain("ended without finishing; the lead started this one anyway");
    expect(turn).toContain("Export 2.0.");
  });

  it("an approval that waits stops only its own task", async () => {
    const s = await team();
    lead(s, `${T("Write the menu export", "Export")}\n${T("Draw the demo page", "Demo site")}`);
    await work(s.exp, R("Ready.", "- Publish the export"));
    lead(s, V(task(s.id, 1).revision));
    expect(states(s.id)).toEqual(["waiting_approval", "running"]);
    expect(view(s.id).debate.status).toBe("running");
    await work(s.demo, R("The page is drawn.", "- Put the demo page online"));
    // The other task's result came in between: the approval still stands for its own version.
    expect(task(s.id, 1).approval!.asks).toEqual(["Publish the export"]);
    lead(s, V(task(s.id, 2).revision));
    expect(view(s.id).debate).toMatchObject({ status: "waiting_approval" });
    expect(view(s.id).debate.waitReason).toContain("Task 1: ");
    core.pageDecide(1, s.id, false, "not yet", 2);
    expect(states(s.id)).toEqual(["waiting_approval", "running"]);
    expect(await core.waitForTurn("claude", s.id, 0, s.lead)).toContain("The user DECLINED");
    core.pageDecide(1, s.id, true, "", 1);
    expect((await next(s.exp)).turn).toContain("the user APPROVED");
    expect(() => core.pageDecide(1, s.id, true, "", 1)).toThrow();
  });

  it("a command approved for one task still runs after the other task posted", async () => {
    const s = await team({ project: true });
    lead(s, `${T("Write the menu export", "Export")}\n${T("Draw the demo page", "Demo site")}`);
    await work(s.exp, R("Ready.", `- publish at commit ${A}`));
    lead(s, V(task(s.id, 1).revision));
    core.pageDecideWrite(1, view(s.id).actions![0].id, true, "once", "");
    await work(s.demo, R());
    lead(s, V(task(s.id, 2).revision, "revise"));
    const o = (await core.runnerNext(s.runner, OFFERS))!;
    expect(o.state).toBe("run");
    expect(await core.runnerStart(s.runner, o.id!, o.command!, o.commit!, o.revision!)).toEqual({ state: "go" });
  });
});

describe("giving out and dropping", () => {
  it("the lead can give out more while the others work, and the same post twice counts once", async () => {
    const s = await team();
    lead(s, T("Write the menu export", "Export"));
    const more = T("Draw the demo page", "Demo site");
    expect(lead(s, more)).toContain("Task 2, for Demo site: started.");
    expect(lead(s, more)).toContain("It isn't this chat's turn");
    expect(view(s.id).tasks).toHaveLength(2);
    expect(lead(s, "I think we should also look at the prices.")).toContain("It isn't this chat's turn");
  });

  it("a dropped task's late answer isn't posted, and dropping the last one ends the session", async () => {
    const s = await team();
    lead(s, `${T("Write the menu export", "Export")}\n${T("Draw the demo page", "Demo site")}`);
    const w = await next(s.exp);
    expect(lead(s, "## Drop\n- task 1")).toContain("Dropped task 1");
    expect((await core.workerPost(s.exp, "pc-1", w.step!, R()))!.status).toBe("moved");
    expect((await next(s.exp, w.step)).state).toBe("wait");
    lead(s, "## Drop\n- task 2");
    expect(view(s.id).debate).toMatchObject({ status: "done", outcome: "stopped" });
  });

  it("a chat that was handed a task which moved on posts nothing", async () => {
    const s = await team({ checker: true });
    lead(s, `${T("Write the menu export", "Export")}\n${T("Draw the demo page", "Demo site")}`);
    const w = await next(s.exp);
    expect((await core.workerPost(s.exp, "pc-1", w.step!, R()))!.status).toBe("posted");
    expect((await core.workerPost(s.exp, "pc-1", w.step!, R()))!.status).toBe("already");
    expect(core.postTurn("claude", s.id, V(task(s.id, 1).revision), s.lead)).toContain("It isn't this chat's turn");
  });

  it("the plan is refused with every problem in plain words", async () => {
    const s = await team({ most: 3, checker: true });
    const bad = lead(s, `${T("Write the menu export", "Nobody")}\n${T("Draw the demo page", "Demo site", "task 9")}\n${T("Look at everything", "Reviewer", "task 3")}\n${T("One more thing", "Export")}`);
    for (const words of ['no seat named "Nobody"', '"Export", "Demo site"', "task 2 waits for task 9, which doesn't exist", 'no seat named "Reviewer"', "task 3 can't wait for itself", "this round can have only 3 more"]) expect(bad).toContain(words);
    expect(view(s.id).tasks).toHaveLength(0);
  });

  it("a seat with a task can't be turned into one that must pass results", async () => {
    const s = await team();
    lead(s, T("Draw the demo page", "Demo site"));
    expect(() => core.pageSetSeat(1, s.id, keyOf(s.id, "Demo site"), "", { mustPass: true })).toThrow("has a task in this session");
  });
});

describe("a seat that must pass results", () => {
  it("checks every task, and its verdict counts for the version it names", async () => {
    const s = await team({ checker: true });
    lead(s, `${T("Write the menu export", "Export")}\n${T("Draw the demo page", "Demo site")}`);
    await work(s.exp, R("The export."));
    await work(s.demo, R("The page."));
    expect(states(s.id)).toEqual(["in_review", "in_review"]);
    const first = await core.waitForTurn("gpt", s.id, 0, s.checker);
    expect(first).toContain(task(s.id, 1).revision);
    core.postTurn("gpt", s.id, CHECK("pass", task(s.id, 1).revision), s.checker);
    expect(states(s.id)).toEqual(["running", "in_review"]);
    expect(await core.waitForTurn("gpt", s.id, 0, s.checker)).toContain(task(s.id, 2).revision);
    core.postTurn("gpt", s.id, CHECK("fix", task(s.id, 2).revision), s.checker);
    expect((await next(s.demo)).turn).toContain("name the file format");
    expect(await core.waitForTurn("claude", s.id, 0, s.lead)).toContain("result for task 1");
  });

  it("a flagged result waits for the user, and Accept anyway is for the version on the card", async () => {
    const s = await team({ checker: true });
    lead(s, `${T("Write the menu export", "Export")}\n${T("Draw the demo page", "Demo site")}`);
    await work(s.exp, R("The export."));
    await work(s.demo, R("The page."));
    core.postTurn("gpt", s.id, CHECK("flag", task(s.id, 2).revision), s.checker);
    expect(states(s.id)).toEqual(["in_review", "flagged"]);
    expect(() => core.pageAcceptAnyway(1, s.id, "", "v7-000000000000")).toThrow("The result changed");
    core.pageAcceptAnyway(1, s.id, "fine", task(s.id, 2).revision);
    expect(states(s.id)).toEqual(["in_review", "running"]);
  });
});

describe("the session around its tasks", () => {
  it("a pause stops every seat and Resume brings each task back where it was", async () => {
    const s = await team();
    lead(s, `${T("Write the menu export", "Export")}\n${T("Draw the demo page", "Demo site")}`);
    await work(s.exp, R("Ready.", "- Publish the export"));
    lead(s, V(task(s.id, 1).revision));
    core.pause(s.id);
    expect((await next(s.demo)).state).toBe("wait");
    core.resume(s.id);
    expect(states(s.id)).toEqual(["waiting_approval", "running"]);
    expect((await next(s.demo)).state).toBe("work");
    core.stop(s.id);
    expect((await next(s.demo)).state).toBe("over");
    expect(task(s.id, 2).words).toBe("not finished when the session ended");
  });

  it("the page shows every task and one approval card for each that waits", async () => {
    const s = await team();
    lead(s, `${T("Write the menu export", "Export")}\n${T("Draw the demo page", "Demo site")}`);
    for (const key of [s.exp, s.demo]) await work(key, R("Ready.", "- Put it online"));
    for (const n of [1, 2]) lead(s, V(task(s.id, n).revision));
    const html = await debatePage(view(s.id)).text();
    expect(html).toContain("Task 1: Your approval is needed");
    expect(html).toContain("Task 2: Your approval is needed");
    expect(html).toContain('name="task" value="2"');
    expect(html).toContain("Tasks 1, 2, from");
    expect(core.getStatus(s.id)).toContain("Task 2 (Demo site): ");
  });

  it("one reminder for each quiet seat, not one for each thing that waits", async () => {
    const s = await team();
    lead(s, `${T("Write the menu export", "Export")}\n${T("Draw the demo page", "Demo site")}`);
    for (const key of [s.exp, s.demo]) await work(key, R());
    subjects();
    t += NUDGE_MS * 2;
    core.check();
    core.check();
    expect(subjects()).toHaveLength(1);
    // The next thing that waits for it gets its own reminder once the first is done.
    await core.waitForTurn("claude", s.id, 0, s.lead);
    lead(s, V(task(s.id, 1).revision));
    t += NUDGE_MS * 2;
    core.check();
    expect(subjects()).toHaveLength(1);
  });

  it("a session from before finishes in one line, and new ones get their tasks", async () => {
    const s = await team();
    beforeTasks(sql);
    sql("UPDATE meta SET value = '9' WHERE key = 'schema_version'");
    core = new BoardCore(sql, () => ++t);
    core.useBase("https://board.example.test");
    expect(core.migrationNote()).toMatchObject({ from: 9, to: SCHEMA_VERSION, backup: "backup_v9_*" });
    expect(view(s.id).tasks).toBeUndefined();
    lead(s, T("Write the menu export"));
    await work(s.exp, R());
    expect(lead(s, V("", "accept"))).toContain("The collaboration is finished");
    expect(view(s.id).debate.outcome).toBe("accepted");
    expect(view((await team()).id).tasks).toEqual([]);
  });

  it("deleting a session takes its tasks with it", async () => {
    const s = await team();
    lead(s, T("Write the menu export", "Export"));
    core.stop(s.id);
    core.pageDeleteDebate(1, s.id);
    expect(sql("SELECT COUNT(*) AS n FROM session_tasks")[0].n).toBe(0);
  });
});

describe("asking again while nothing changed", () => {
  it("the worker and a waiting chat get the same answer without the board reading the session again", async () => {
    const s = await team({ checker: true });
    lead(s, `${T("Write the menu export", "Export")}\n${T("Draw the demo page", "Demo site", "task 1")}`);
    const w = await next(s.exp);
    await next(s.demo); // both workers have called once
    const [work1, wait1] = [await next(s.exp, w.step), await next(s.demo)];
    await core.waitForTurn("claude", s.id, 0, s.lead); // hands it the messages so far
    const still = await core.waitForTurn("claude", s.id, 0, s.lead);
    asked = [];
    expect(await next(s.exp, w.step)).toEqual(work1);
    expect(await next(s.demo)).toEqual(wait1);
    expect(asked.filter((q) => /FROM (turns|session_tasks|comments|grants)/.test(q))).toEqual([]);
    asked = [];
    expect(await core.waitForTurn("claude", s.id, 0, s.lead)).toBe(still);
    expect(asked.filter((q) => /FROM (turns|session_tasks|grants)/.test(q))).toEqual([]);
    // Anything that matters to it is seen at once.
    core.pageComment(1, s.id, "@Export use CSV");
    expect((await next(s.exp, w.step)).step).toBe(w.step);
    core.pause(s.id);
    expect((await next(s.exp, w.step)).state).toBe("wait");
  });

  it("a computer that went off is still noticed, though nothing changed on the board", async () => {
    const s = await team();
    lead(s, `${T("Write the menu export", "Export")}\n${T("Draw the demo page", "Demo site")}`);
    const w = await next(s.exp);
    await core.workerNext(s.exp, "pc-1", { have: w.step, commands: [], state: "working" });
    expect(await core.waitForTurn("claude", s.id, 0, s.lead)).toContain("the worker is on it");
    t += 4 * 60_000;
    expect(await core.waitForTurn("claude", s.id, 0, s.lead)).toContain("Its computer may be off");
  });

  it("another computer is still refused, and a worker without the work gets it in full", async () => {
    const s = await team();
    lead(s, T("Write the menu export", "Export"));
    const w = await next(s.exp);
    await next(s.exp, w.step);
    expect((await core.workerNext(s.exp, "pc-2", { have: w.step, commands: [] }))!.state).toBe("busy");
    expect((await next(s.exp)).turn).toContain("Write the menu export");
  });
});

describe("the rules by themselves", () => {
  const of = (n: number, x: Partial<Task> = {}): Task => ({ id: n, n, round: 1, seat: "a", waits: [], state: "open", outcome: "", text: "", reason: "", turnId: 1, createdAt: 0, startedAt: null, endedAt: null, ...x });
  const f: PlanFor = { all: [of(1, { state: "done", outcome: "stopped" }), of(2, { waits: [1] })], seats: [{ key: "a", label: "Export" }, { key: "b", label: "Demo site" }], usual: "a", most: 9 };

  it("starts one task for each seat, lowest number first, and none that waits", () => {
    expect(ready([of(1), of(2), of(3, { seat: "b", waits: [1] }), of(4, { seat: "b" })]).map((x) => x.n)).toEqual([1, 4]);
    expect(ready([of(1, { state: "waiting_approval" }), of(2)])).toEqual([]);
    expect(ready([of(1, { state: "done", outcome: "accepted" }), of(2, { waits: [1] })]).map((x) => x.n)).toEqual([2]);
    expect(stuck(f.all).map((x) => x.n)).toEqual([2]);
    expect(overall([of(1, { state: "waiting_approval" }), of(2, { state: "in_review", seat: "b" })])).toBe("in_review");
  });

  it("reads tasks, what they wait for, and what is dropped", () => {
    expect(parsePlan(`${T("Write the first new part")}\n${T("Write the second new part", "demo site", "tasks 3 and 2")}\n## Drop\n- none`, f)).toMatchObject({
      tasks: [{ n: 3, seat: "a", waits: [] }, { n: 4, seat: "b", waits: [3, 2] }], drop: [], start: [],
    });
    expect(parsePlan("## Drop\n- task 2 (not needed)", f).drop).toEqual([2]);
    const wrong = (text: string) => { try { parsePlan(text, f); return ""; } catch (e) { return (e as FormatError).problems.join("; "); } };
    expect(wrong(T("Write the first new part", "", "task 1"))).toContain("ended without finishing");
    expect(wrong(`${T("Write the first new part", "", "4")}\n${T("Write the second new part", "", "3")}`)).toContain("waits for itself through other tasks");
    expect(wrong(T("Write the first new part").replace("## Task", "## Task 7"))).toContain("its number here is 3");
    expect(wrong(T("Write the first new part", "", "the export"))).toContain("'Waits for' must name tasks by number");
    expect([isPlan(T("x")), isPlan(V("")), isPlan("## Drop\n1"), isPlan("hello")]).toEqual([true, false, true, false]);
  });

  it("a seat named in another alphabet isn't taken for no seat", () => {
    const g = { ...f, seats: [...f.seats, { key: "c", label: "Экспорт" }] };
    expect(parsePlan(T("Write the first new part", "Экспорт"), g).tasks[0].seat).toBe("c");
    expect(() => parsePlan(T("Write the first new part", "Другой"), g)).toThrow('no seat named "Другой"');
  });

  it("reads a review with new tasks in it", () => {
    const got = parseLeadReview(V("v2-1a2b3c4d5e6f", "accept", T("Write the next part", "Demo site")), f);
    expect([got.revision, got.sections.Verdict, got.plan.tasks.map((x) => x.seat)]).toEqual(["v2-1a2b3c4d5e6f", "accept", ["b"]]);
  });
});
