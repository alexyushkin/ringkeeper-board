// The project page: what needs the user, what each seat does right now, the last test, and Stop all seats. Fake chats and
// a fake worker only. The Python board gets the same cases with its own part.
import { DatabaseSync } from "node:sqlite";
import { beforeEach, describe, expect, it } from "vitest";
import { BoardCore } from "../src/core";
import type { Sql } from "../src/core";
import { seatNow } from "../src/now";
import type { SeatFacts, WorkerNow } from "../src/now";
import { boardPages } from "../src/pages";
import type { BoardApi } from "../src/pages";
import { asResult } from "../src/result";
import { makeSession, makeTeammateSession, setCookie } from "../src/session";
import type { SeatIn } from "../src/setup";

const A = "a".repeat(40);
const MIN = 60_000;
const EXPORT: SeatIn = { label: "Export", app: "claude", worker: true, folder: "export package", job: "Work on the menu export." };
const DEMO: SeatIn = { label: "Demo", app: "claude", worker: true, folder: "demo site", job: "Work on the demo page." };
const CHECK: SeatIn = { label: "Reviewer", app: "gpt", mustPass: true, job: "Check the prices." };
const task = (seat: string, waits = "none", what = "Fix the Download link on the menu page so it opens the file the export makes.") => `## Task\n${what}\n\n## For\n${seat}\n\n## Waits for\n${waits}\n\n## Acceptance criteria\n- the link opens the file\n`;
const result = (asks = "- none") => `## Result\nThe link opens export.csv now, tried in the page itself.\n\n## Needs approval\n${asks}\n`;
const ACCEPT = "## Verdict\naccept\n\n## Notes\nMeets the criteria.\n";
const QUESTION = "## Question\nShould the file name have the date <b>in it</b>?\n\n## Why it matters\nThe page shows the name. I would leave the date out.\n";
const PASS = "## Answers\ntask 1, question 1\n\n## Pass to the user\nNothing in the brief or the rules says it, and it changes what customers see.\n";
const TESTED = (failed = "none") => `## Tested\n- Opened the demo page and pressed Download.\n\n## Failed\n${failed}\n\n## Not tested\n- the phone layout\n`;

let t = 1_000_000;
let core: BoardCore;
let sql: Sql;
beforeEach(() => {
  t = 1_000_000;
  const db = new DatabaseSync(":memory:");
  sql = (x, ...args) => db.prepare(x).all(...(args as never[])) as Record<string, never>[];
  core = new BoardCore(sql, () => ++t);
  core.useBase("https://board.example.test");
});

class Pc {
  have = "";
  knows = "";
  constructor(readonly key: string) {}
  async ask(state = "idle") {
    const got = (await core.workerNext(this.key, "pc-1", { commands: ["npm test"], state, have: this.have, knows: this.knows }))!;
    if (got.state === "work" && got.step !== this.have) { this.have = got.step!; this.knows = got.session; }
    return got;
  }
  async post(text: string) { expect((await core.workerPost(this.key, "pc-1", this.have, text))!.status).toBe("posted"); }
}
/** A project with a round going, led by a Claude chat. */
async function lab(seats = [EXPORT, DEMO]) {
  const p = core.pageAddProject(1, "Harbor site", null);
  for (const s of seats) core.pageSaveSeat(1, p, "", s);
  const pc: Record<string, Pc> = {};
  for (const s of core.projectView(1, p).setup.seats) if (s.worker) pc[s.label] = new Pc(await core.makeSeatKey(1, p, s.id));
  const text = core.startRound("claude", { project: "Harbor site", usersWords: "Start a round on Harbor site: the Download link is broken" });
  const id = text.match(/d[0-9a-f]{8}/)![0];
  const lead = text.match(/h-[0-9a-f]+/)![0];
  return { p, pc, id, post: (x: string) => core.postTurn("claude", id, x, lead), listen: () => core.waitForTurn("claude", id, 0, lead) };
}
const seat = (p: number, name: string) => core.projectNow(1, p).seats.find((s) => s.name === name)!;
const states = (p: number) => Object.fromEntries(core.projectNow(1, p).seats.map((s) => [s.name, s.state]));

describe("what a seat does right now, from the facts", () => {
  const worker = (state: WorkerNow["state"]): WorkerNow => ({ state, words: `the worker: ${state}` });
  const of = (f: Partial<SeatFacts>, paused = false) => seatNow({ kind: "chat", app: "ChatGPT", session: "d00000001", mine: false, joined: true, silent: 0, worker: null, step: "", held: null, next: "", leads: false, othersBusy: false, ...f }, paused);
  const step = "the result for task 1";

  it("a chat works while it asks, may have stopped after five minutes, and has to be opened first", () => {
    expect(of({ step })).toEqual({ state: "working", words: "Working on the result for task 1.", ask: false });
    expect(of({ step, silent: 4 }).state).toBe("working");
    expect(of({ step, silent: 5 })).toMatchObject({ state: "quiet", ask: true, words: expect.stringContaining('hasn\'t asked the board for 5 minutes. If its chat stopped, open it and say "continue the board debate d00000001"') });
    expect(of({ step, silent: 180 }).words).toContain("3 hours");
    expect(of({ step, joined: false, silent: null })).toMatchObject({ state: "you", ask: true, words: expect.stringContaining('Open a ChatGPT chat and say "join the board debate d00000001"') });
    expect(of({ joined: false, silent: null })).toMatchObject({ state: "quiet", ask: false });
  });

  it("a worker's state decides, and only what the user can fix asks for them", () => {
    const at = (state: WorkerNow["state"]) => { const x = of({ kind: "worker", step, worker: worker(state) }); return [x.state, x.ask]; };
    expect(at("working")).toEqual(["working", false]);
    expect(at("idle")).toEqual(["working", false]);
    expect(at("queued")).toEqual(["other", false]);
    expect(at("limit")).toEqual(["quiet", false]); // the usage limit passes by itself
    expect(at("away")).toEqual(["quiet", true]);
    for (const s of ["failed", "none", "new"] as const) expect(at(s)).toEqual(["you", true]);
    expect(of({ kind: "worker", worker: worker("away") })).toMatchObject({ state: "quiet", ask: false, words: "No task now. The worker: away." });
    expect(of({ kind: "worker", worker: worker("failed") })).toMatchObject({ state: "you", ask: true });
  });

  it("a person's seat, a task that is held, a task that can't start yet, and the lead", () => {
    expect(of({ kind: "person", mine: true, step }).state).toBe("you");
    expect(of({ kind: "person", step }).state).toBe("other");
    expect(of({ held: { by: "you", words: "It has a question for you." } })).toMatchObject({ state: "you", ask: false });
    expect(of({ next: "task 3 starts after task 1" })).toMatchObject({ state: "other", words: "Task 3 starts after task 1." });
    expect(of({ leads: true, othersBusy: true }).state).toBe("other");
    expect(of({ leads: true }).state).toBe("quiet");
  });

  it("stopped: a run that hasn't ended yet says so", () => {
    expect(of({ kind: "worker", step, worker: worker("working") }, true).state).toBe("stopping");
    expect(of({ kind: "worker", step, worker: worker("idle") }, true).state).toBe("stopped");
    expect(of({ step }, true).state).toBe("stopped");
  });
});

describe("a round, as the project page sees it", () => {
  it("from the first task to the last test", async () => {
    const s = await lab([EXPORT, DEMO, CHECK]);
    expect(states(s.p)).toEqual({ Claude: "working", Export: "quiet", Demo: "quiet", Reviewer: "quiet" });
    s.post(task("Export") + "\n" + task("Demo", "task 1"));
    expect(seat(s.p, "Export")).toMatchObject({ state: "you", ask: true, words: "Waiting for the worker to start on your computer. Next is the result for task 1." });
    await s.pc.Export.ask();
    await s.pc.Export.ask("working");
    expect(states(s.p)).toEqual({ Claude: "other", Export: "working", Demo: "other", Reviewer: "quiet" });
    expect(seat(s.p, "Demo").words).toBe("Task 2 starts after task 1.");
    await s.pc.Export.post(result());
    expect(seat(s.p, "Export")).toMatchObject({ state: "other", words: "Task 1: Its result is being checked by Reviewer." });
    expect(seat(s.p, "Reviewer")).toMatchObject({ state: "you", ask: true, words: expect.stringContaining("join the board debate") });
  });

  it("a question is the lead's first and the user's once it is passed on", async () => {
    const s = await lab([DEMO]);
    s.post(task("Demo"));
    await s.pc.Demo.ask();
    await s.pc.Demo.post(QUESTION);
    expect(seat(s.p, "Demo")).toMatchObject({ state: "other", words: expect.stringContaining("Claude answers it, or passes it to you") });
    expect(seat(s.p, "Claude").state).toBe("working");
    s.post(PASS);
    expect(seat(s.p, "Demo")).toMatchObject({ state: "you", words: "It has a question for you." });
    core.pageAnswer(1, s.id, 1, 1, "Leave the date out.");
    expect(seat(s.p, "Demo").state).toBe("working");
  });

  it("a computer that is off is said, not guessed around", async () => {
    const s = await lab([DEMO]);
    s.post(task("Demo"));
    await s.pc.Demo.ask();
    t += 10 * MIN;
    expect(seat(s.p, "Demo")).toMatchObject({ state: "quiet", ask: true, words: expect.stringContaining("Its computer may be off") });
  });

  it("the last test comes from this session, and before its first test from an earlier one", async () => {
    const s = await lab([DEMO]);
    expect(core.projectNow(1, s.p).lastTest).toBeNull();
    const round = async (post: (x: string) => string, failed?: string) => {
      post(task("Demo"));
      await s.pc.Demo.ask();
      await s.pc.Demo.post(result());
      post(ACCEPT);
      post(TESTED(failed));
    };
    await round(s.post);
    let now = core.projectNow(1, s.p);
    expect(now).toMatchObject({ session: null, seats: [], last: { id: s.id, status: "Done" }, lastTest: { id: s.id, failed: [], notTested: ["the phone layout"] } });
    const text = core.startRound("claude", { project: "Harbor site", usersWords: "Start a round on Harbor site: prices with cents" });
    const id = text.match(/d[0-9a-f]{8}/)![0];
    const lead = text.match(/h-[0-9a-f]+/)![0];
    expect(core.projectNow(1, s.p)).toMatchObject({ session: { debate: { id } }, last: null, lastTest: { id: s.id } });
    core.pageSetRounds(1, id, 1);
    await round((x) => core.postTurn("claude", id, x, lead), "- prices have no cents");
    now = core.projectNow(1, s.p);
    expect(now.lastTest).toMatchObject({ id, failed: ["prices have no cents"] });
    core.pageControl(1, id, "stop");
    core.pageAddProject(1, "Harbor blog", null);
    expect(core.projectNow(1, 2).lastTest).toBeNull();
  });
});

describe("a page asks the storage for each thing once", () => {
  const views = (s: { p: number; id: string }) => [() => core.projectNow(1, s.p), () => core.projectView(1, s.p), () => core.debateView(s.id)];
  /** A round with work, a question and a finished task, and every read from now on noted in `asked`. */
  async function busy() {
    const asked: string[] = [];
    const plain = sql;
    let note = false;
    core = new BoardCore((q, ...args) => { if (note) asked.push(JSON.stringify([q, args])); return plain(q, ...args); }, () => t);
    core.useBase("https://board.example.test");
    const s = await lab();
    s.post(task("Export") + task("Demo") + task("Demo", "task 1"));
    await s.pc.Export.ask();
    await s.pc.Demo.ask();
    await s.pc.Export.post(result());
    await s.pc.Demo.post(QUESTION);
    note = true;
    return { ...s, asked };
  }

  it("no read is made twice, and nothing is written", async () => {
    const s = await busy();
    for (const view of views(s)) {
      s.asked.length = 0;
      view();
      expect(s.asked.length).toBeGreaterThan(5);
      expect(s.asked.filter((q, i) => s.asked.indexOf(q) !== i)).toEqual([]);
      expect(s.asked.filter((q) => !/^\["\s*(\\n\s*)*SELECT/.test(q))).toEqual([]);
    }
  });

  it("the page is the same as when everything is read again each time", async () => {
    const s = await busy();
    const bare = core as unknown as { reading: (fn: () => unknown) => unknown };
    const once = views(s).map((view) => view());
    bare.reading = (fn) => fn();
    expect(views(s).map((view) => view())).toEqual(once);
  });

  it("the next refresh shows what changed, also after a page that failed", async () => {
    const s = await busy();
    expect(core.projectNow(1, s.p).session!.debate.status).not.toBe("paused");
    core.pageStopAll(1, s.p);
    expect(core.projectNow(1, s.p).session!.debate.status).toBe("paused");
    expect(() => core.projectNow(1, 99)).toThrow("no such project");
    core.pageGoOn(1, s.p, s.id);
    expect(core.projectNow(1, s.p).session!.debate.status).not.toBe("paused");
  });

  it("a write in between forgets what was read", async () => {
    const s = await busy();
    const inside = core as unknown as { reading: <T>(fn: () => T) => T; sql: Sql };
    const label = () => String(inside.sql("SELECT label FROM session_seats WHERE debate_id = ? AND label IN ('Demo', 'Shop')", s.id)[0].label);
    inside.reading(() => {
      expect(label()).toBe("Demo");
      inside.sql("UPDATE session_seats SET label = 'Shop' WHERE debate_id = ? AND label = 'Demo'", s.id);
      expect(label()).toBe("Shop");
    });
  });
});

describe("Stop all seats", () => {
  it("stops the run on the computer, keeps the work, and resumes where it was", async () => {
    const s = await lab();
    s.post(task("Export") + "\n" + task("Demo", "task 1"));
    const step = (await s.pc.Export.ask()).step;
    await s.pc.Export.ask("working");
    core.pageStopAll(1, s.p);
    expect(states(s.p)).toEqual({ Claude: "stopped", Export: "stopping", Demo: "stopped" });
    expect((await s.pc.Export.ask("working")).state).not.toBe("work");
    expect((await core.workerPost(s.pc.Export.key, "pc-1", s.pc.Export.have, result()))!.status).not.toBe("posted");
    expect(await s.listen()).toContain("paused");
    s.pc.Export.have = "";
    await s.pc.Export.ask();
    expect(seat(s.p, "Export").state).toBe("stopped");
    core.pageStopAll(1, s.p); // pressed twice
    core.pageGoOn(1, s.p, s.id);
    core.pageGoOn(1, s.p, s.id);
    expect(await s.pc.Export.ask()).toMatchObject({ state: "work", step });
    await s.pc.Export.post(result());
  });

  it("also stops while a round choice, a question or an approval waits, and each still waits afterwards", async () => {
    const s = await lab([DEMO]);
    core.pageAddHand(1, s.p, "publish the site");
    s.post(task("Demo"));
    await s.pc.Demo.ask();
    await s.pc.Demo.post(QUESTION);
    s.post(PASS);
    core.pageSetRounds(1, s.id, 1);
    const again = async (check: () => void) => { await s.pc.Demo.ask(); check(); core.pageStopAll(1, s.p); expect(states(s.p).Demo).toBe("stopped"); core.pageGoOn(1, s.p, s.id); check(); };
    await again(() => expect(seat(s.p, "Demo").words).toBe("It has a question for you."));
    core.pageAnswer(1, s.id, 1, 1, "Leave the date out.");
    await s.pc.Demo.ask();
    await s.pc.Demo.post(result("- publish the site"));
    s.post(ACCEPT);
    await again(() => expect(seat(s.p, "Demo")).toMatchObject({ state: "you", words: "Waiting for your approval: publish the site." }));
    const g = core.projectNow(1, s.p).session!.actions![0];
    core.pageDecideWrite(1, g.id, true, "once", "");
    expect(seat(s.p, "Demo").state).toBe("working");
    await s.pc.Demo.ask();
    await s.pc.Demo.post(result());
    s.post(ACCEPT);
    s.post(TESTED("- the link gives an error"));
    await again(() => expect(core.projectNow(1, s.p).session!.rounds).toMatchObject({ asks: true }));
    expect(seat(s.p, "Claude")).toMatchObject({ state: "you", ask: false });
  });

  it("stops every session an older board left going, and never lets two go on together", async () => {
    const s = await lab([DEMO]);
    sql("UPDATE debates SET project_id = NULL WHERE id = ?", s.id);
    const second = core.startRound("claude", { project: "Harbor site", usersWords: "Start a round on Harbor site: prices with cents" }).match(/d[0-9a-f]{8}/)![0];
    sql("UPDATE debates SET project_id = ? WHERE id = ?", s.p, s.id);
    expect(core.projectNow(1, s.p).others).toHaveLength(1);
    core.pageStopAll(1, s.p);
    expect([s.id, second].map((id) => core.debate(id)!.status)).toEqual(["paused", "paused"]);
    core.pageGoOn(1, s.p, second);
    expect(core.projectNow(1, s.p).session!.debate.id).toBe(second);
    expect(() => core.pageGoOn(1, s.p, s.id)).toThrow("two would work in the same folders");
  });

  it("with nothing going on it says so, and a session that is over never goes on again", async () => {
    const s = await lab([DEMO]);
    core.pageControl(1, s.id, "stop");
    expect(() => core.pageStopAll(1, s.p)).toThrow("nothing to stop");
    expect(() => core.pageGoOn(1, s.p, s.id)).toThrow("That session is over");
  });
});

describe("the page", () => {
  const PASSWORD = "made-up-password";
  const pages = new Proxy({
    sessionOk: () => true, clients: () => core.clients(), debateView: (id: string, u: number) => core.debateView(id, u), grantsViewAs: (u: number) => core.grantsView(u),
    projectViewAs: (u: number, i: number) => asResult(() => core.projectView(u, i)), projectNowAs: (u: number, i: number) => asResult(() => core.projectNow(u, i)),
    stopAllAs: (u: number, i: number) => asResult(() => core.pageStopAll(u, i)), goOnAs: (u: number, i: number, d: string) => asResult(() => core.pageGoOn(u, i, d)),
    answerAs: (u: number, d: string, n: number, q: number, x: string) => asResult(() => core.pageAnswer(u, d, n, q, x)),
    decideWriteAs: (u: number, g: number, yes: boolean, scope: string, note: string) => asResult(() => core.pageDecideWrite(u, g, yes, scope, note)),
    decideRoundAs: (u: number, d: string, more: boolean, round: number) => asResult(() => core.pageDecideRound(u, d, more, round)),
  }, {}) as unknown as BoardApi;
  const page = async (path: string, form?: Record<string, string>, who = 1) => {
    const url = new URL(`https://board.example.test${path}`);
    const headers = { Cookie: setCookie(await (who === 1 ? makeSession(PASSWORD, Date.now()) : makeTeammateSession(PASSWORD, who, Date.now()))).split(";")[0] };
    const r = await boardPages(new Request(url, form ? { method: "POST", headers, body: new URLSearchParams(form) } : { headers }), pages, PASSWORD, url, false);
    return { status: r.status, to: r.headers.get("Location") ?? "", text: await r.text() };
  };

  it("shows what needs the user first, answers and approves right there, and comes back", async () => {
    const s = await lab([DEMO]);
    const at = `/projects/${s.p}`;
    core.pageAddHand(1, s.p, "publish the site");
    core.pageSetRounds(1, s.id, 1);
    expect((await page(at)).text).toContain("Nothing needs you right now");
    s.post(task("Demo"));
    await s.pc.Demo.ask();
    await s.pc.Demo.post(QUESTION);
    expect((await page(at)).text).toContain("1 question the lead is looking at");
    s.post(PASS);
    let text = (await page(at)).text;
    const order = ["Needs you (1)", "Demo has a question for you", "round 1 of at most", "Last test", "Stop all seats", '<details class="card" id="setup"', 'id="lists"', 'id="runner"', 'id="sessions"'].map((x) => text.indexOf(x));
    expect(order.every((x, i) => x > (i ? order[i - 1] : 0)), JSON.stringify(order)).toBe(true);
    expect(text).not.toMatch(/<details[^>]* open/);
    expect(text).not.toContain("<b>in it</b>");
    const empty = await page(`/d/${s.id}/answer`, { task: "1", question: "1", text: " ", back: at });
    expect(empty.status).toBe(400);
    expect(empty.text).toContain("The answer is empty.");
    expect(empty.text).toContain("Stop all seats");
    expect((await page(`/d/${s.id}/answer`, { task: "1", question: "1", text: "Leave the date out.", back: at })).to).toBe(at);
    await s.pc.Demo.ask();
    await s.pc.Demo.post(result("- publish the site"));
    s.post(ACCEPT);
    text = (await page(`${at}/live`)).text;
    expect(text).toContain("Your approval is needed: publish the site");
    expect(text).not.toContain("<html");
    const g = core.projectNow(1, s.p).session!.actions![0].id;
    expect((await page(`${at}/stop`, {})).to).toBe(at);
    text = (await page(at)).text;
    expect(text).toContain("Resume all seats");
    expect(text).not.toContain("Stop all seats?");
    expect(text).not.toContain(`/grants/${g}/approve`);
    const early = await page(`/grants/${g}/approve`, { back: at });
    expect([early.status, early.text.includes("This session is paused. Resume it, then decide.")]).toEqual([400, true]);
    expect((await page(`${at}/go`, { session: s.id })).to).toBe(at);
    expect((await page(`/grants/${g}/approve`, { back: at })).to).toBe(at);
    await s.pc.Demo.ask();
    await s.pc.Demo.post(result());
    s.post(ACCEPT);
    s.post(TESTED("- the link gives an <i>error</i>"));
    text = (await page(at)).text;
    expect(text).toContain("One more round");
    expect(text).toContain("1 failed");
    expect(text).not.toContain("<i>error</i>");
    expect((await page(`/d/${s.id}/round`, { choice: "finish", round: "1", back: at })).to).toBe(at);
    text = (await page(at)).text;
    expect(text).toContain("Nothing is going on.");
    expect(text).not.toContain("Stop all seats");
    expect((await page(`${at}/stop`, {})).status).toBe(400);
  });

  it("says when an approved command still runs after Stop", async () => {
    const s = await lab([DEMO]);
    const runner = await core.makeRunnerKey(1, s.p);
    const offers = [{ name: "push main", command: "git push origin HEAD:main" }];
    await core.runnerNext(runner, offers);
    s.post(task("Demo"));
    await s.pc.Demo.ask();
    await s.pc.Demo.post(result(`- push main at commit ${A}`));
    s.post(ACCEPT);
    core.pageDecideWrite(1, core.projectNow(1, s.p).session!.actions![0].id, true, "once", "");
    expect(seat(s.p, "Demo")).toMatchObject({ state: "other", words: expect.stringContaining("Waiting for the runner on your computer: push main. Now: the runner is connected") });
    const o = (await core.runnerNext(runner, offers))!;
    await core.runnerStart(runner, o.id!, o.command!, o.commit!, o.revision!);
    core.pageStopAll(1, s.p);
    expect((await page(`/projects/${s.p}`)).text).toContain("Still running on your computer:</strong> push main");
  });

  it("only the Owner sees or stops it, looking changes nothing, and a button can't lead anywhere else", async () => {
    const client = core.addClient(1, "Harbor Bakery");
    const dana = (await core.useLink(await core.invite(1, client, "dana@example.com", "Dana", "Approver"), "invite"));
    const s = await lab([DEMO]);
    const at = `/projects/${s.p}`;
    for (const [path, form] of [[at], [`${at}/live`], [`${at}/stop`, {}], [`${at}/go`, { session: s.id }]] as [string, Record<string, string>?][]) expect((await page(path, form, dana)).status, path).toBe(404);
    expect(() => core.projectNow(dana, s.p)).toThrow("no such project");
    expect(() => core.pageStopAll(dana, s.p)).toThrow("no such project");
    for (const path of ["stop", "go"]) expect((await page(`${at}/${path}`)).status).toBe(404);
    expect((await page(`${at}/live`, {})).status).toBe(404);
    expect((await page("/projects/99/stop", {})).status).toBe(404);
    expect(core.debate(s.id)!.status).not.toBe("paused");
    // Another project's session can't be reached through this one.
    const other = core.pageAddProject(1, "Harbor blog", null);
    core.pageStopAll(1, s.p);
    expect((await page(`/projects/${other}/go`, { session: s.id })).status).toBe(400);
    expect(core.debate(s.id)!.status).toBe("paused");
    core.pageGoOn(1, s.p, s.id);
    s.post(task("Demo"));
    await s.pc.Demo.ask();
    await s.pc.Demo.post(QUESTION);
    for (const back of ["https://evil.example/projects/1", "//evil.example", "/projects/1/stop", "/projects/1?open=x"]) {
      const r = await page(`/d/${s.id}/answer`, { task: "1", question: "1", text: "", back });
      expect(r.text).toContain("The answer is empty.");
      expect(r.text).not.toContain("evil.example");
    }
    expect((await page(`/d/${s.id}/answer`, { task: "1", question: "1", text: "No date.", back: "https://evil.example/projects/1" })).to).toBe(`/d/${s.id}`);
  });
});
