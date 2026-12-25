// A question in the middle of a task: the lead answers it or passes it to the user, the user can answer at any time, only
// that task waits, and no answer is ever an approval. Fake chats and a fake worker only.
import { DatabaseSync } from "node:sqlite";
import { beforeEach, describe, expect, it } from "vitest";
import { BoardCore, NUDGE_MS } from "../src/core";
import type { DebateView, Sql } from "../src/core";
import { answeredIn, isAnswer, isQuestion, parseAnswer, parseQuestion } from "../src/questions";
import { FormatError } from "../src/rules";
import { debatePage } from "../src/web";
import { beforeTasks } from "./older";

const BRIEF = {
  summary: "A made-up bakery, Harbor Bakery, wants a menu page, a demo site that shows it, and an export of the menu as a file.",
  goal: "The export works and the demo site uses it.",
  decisions_so_far: ["prices are in dollars"], open_questions: ["Which format should the export use?"], constraints: ["No claims that can't be checked"],
};
const T = (what: string, who: string, waits = "") => `## Task\n${what}, exactly as the brief describes it.\n\n## For\n${who}\n\n${waits && `## Waits for\n${waits}\n\n`}## Acceptance criteria\n- it does what the task says\n`;
const R = (what = "Done as asked, with the test output.", asks = "- none") => `## Result\n${what} It is ready for a look.\n\n## Needs approval\n${asks}\n`;
const V = (rev: string, verdict = "accept", more = "") => `## Reviewed\n${rev}\n\n## Verdict\n${verdict}\n\n## Notes\nChecked against the criteria, one by one.\n${more}`;
const Q = (what = "Should the export have prices with cents?") => `## Question\n${what}\n\n## Why it matters\nThe file format depends on it. I would write cents.\n`;
const ANSWER = (task: number, n: number, words = "Yes, dollars and cents.", source = "The brief, under decisions so far: prices are in dollars.") => `## Answers\ntask ${task}, question ${n}\n\n## Answer\n${words}\n\n## Source\n${source}\n`;
const PASS = (task: number, n: number) => `## Answers\ntask ${task}, question ${n}\n\n## Pass to the user\nThe brief doesn't say. I would suggest cents.\n`;

const WORKS = "## Tested\n- Opened it and tried every page.\n\n## Failed\nnone\n\n## Not tested\nnone\n";

let t = 1_000_000;
let core: BoardCore;
let sql: Sql;
beforeEach(() => {
  t = 1_000_000;
  const db = new DatabaseSync(":memory:");
  const ready = new Map<string, ReturnType<typeof db.prepare>>(); // the same few queries run thousands of times here
  sql = (q, ...args) => {
    if (/^\s*(SELECT|INSERT|UPDATE)/i.test(q) && !ready.has(q)) ready.set(q, db.prepare(q));
    return (ready.get(q) ?? db.prepare(q)).all(...(args as never[])) as Record<string, never>[];
  };
  core = new BoardCore(sql, () => ++t);
  core.useBase("https://board.example.test");
});
const view = (id: string, user = 1): DebateView => core.debateView(id, user)!;
const keyOf = (id: string, label: string) => view(id).seats.find((s) => s.label === label)!.key;
const task = (id: string, n: number) => view(id).tasks!.find((x) => x.n === n)!;
const states = (id: string) => view(id).tasks!.map((x) => x.status);
const alerts = () => core.dueOutbox().map((m) => { core.outboxSent(m); return m; });
const page = async (id: string, user = 1) => (await debatePage(view(id, user)).text());

async function team(o: { checker?: boolean; client?: number } = {}) {
  const opened = core.openDebate("claude", { title: "Menu export", brief: BRIEF, mode: "tasks", otherApp: "claude", otherLabel: "Export", maxRounds: 12, ...(o.client ? { client: "Harbor Bakery" } : {}) } as never);
  const id = opened.match(/d[0-9a-f]{8}/)![0];
  const lead = opened.match(/h-[0-9a-f]+/)![0];
  core.addSeat("claude", id, lead, { app: "claude", label: "Demo site", job: "", switches: {}, usersWords: "add a worker for the demo site" });
  let checker = "";
  if (o.checker) {
    core.addSeat("claude", id, lead, { app: "gpt", label: "Reviewer", job: "Check every result.", switches: { mustPass: true }, usersWords: "add a reviewer who must pass results. Check every result." });
    checker = core.join("gpt", id, "", "", "", "Reviewer").match(/h-[0-9a-f]+/)![0];
  }
  const exp = await core.makeWorkerKey(1, id, keyOf(id, "Export"));
  const demo = await core.makeWorkerKey(1, id, keyOf(id, "Demo site"));
  core.postTurn("claude", id, `${T("Write the menu export", "Export")}\n${T("Draw the demo page", "Demo site")}`, lead);
  alerts();
  return { id, lead, checker, exp, demo };
}
type Team = Awaited<ReturnType<typeof team>>;
const lead = (s: Team, text: string) => core.postTurn("claude", s.id, text, s.lead);
const leads = (s: Team) => core.waitForTurn("claude", s.id, 0, s.lead);
const next = async (key: string, have?: string) => (await core.workerNext(key, "pc-1", { have, commands: [] }))!;
async function work(key: string, text: string) {
  const w = await next(key);
  expect(w.state, JSON.stringify(w)).toBe("work");
  return (await core.workerPost(key, "pc-1", w.step!, text))!;
}

describe("the lead answers", () => {
  it("the worker is offered a question, asks, waits, and goes on with the answer as a new piece of work", async () => {
    const s = await team();
    const first = await next(s.exp);
    expect(first.turn).toContain("post a question instead of the result");
    expect(first.turn).toContain("nobody answers while you work");
    expect((await core.workerPost(s.exp, "pc-1", first.step!, Q()))!.message).toContain("answers it or passes it to the user");
    // The same post again changes nothing.
    expect((await core.workerPost(s.exp, "pc-1", first.step!, Q()))!.status).toBe("already");
    expect(await next(s.exp)).toMatchObject({ state: "wait", reason: expect.stringContaining("asked a question") });
    const turn = await leads(s);
    expect(turn).toContain("Should the export have prices with cents?");
    expect(turn).toContain("## Answers\ntask 1, question 1");
    expect(turn).toContain("don't answer from your own judgment");
    expect(lead(s, ANSWER(1, 1))).toContain("Export goes on with task 1");
    const again = await next(s.exp);
    expect(again.state).toBe("work");
    expect(again.step).not.toBe(first.step);
    expect(again.turn).toContain("Yes, dollars and cents.");
    expect(again.turn).toContain("from: The brief, under decisions so far");
    expect(again.turn).toContain("never an approval");
    expect(again.turn).toContain("Write the menu export");
    expect(again.context).toContain("question in task 1");
    expect(alerts().filter((m) => m.subject.startsWith("Question"))).toEqual([]);
    // The lead's review shows what was asked, and the task ends as usual.
    await core.workerPost(s.exp, "pc-1", again.step!, R());
    const review = await leads(s);
    expect(review).toContain("Question 1: Should the export have prices with cents?");
    lead(s, V(task(s.id, 1).revision));
    expect(states(s.id)).toEqual(["done", "running"]);
  });

  it("an answer without a source is refused, and one that names none or guesses too", async () => {
    const s = await team();
    await work(s.exp, Q());
    await leads(s);
    for (const source of ["", "none", "My own judgment.", "I think so", "It's my opinion"]) expect(lead(s, ANSWER(1, 1, "Yes.", source)), source).toContain("pass the question to the user instead");
    expect(lead(s, "Yes, cents.")).toContain("Not posted");
    expect(lead(s, `${ANSWER(1, 1)}\n${T("Something else", "Export")}`)).toContain("a post of its own");
    expect(task(s.id, 1).question).toMatchObject({ n: 1, passed: null });
  });

  it("two questions at once: each answer goes to the task it names", async () => {
    const s = await team();
    await work(s.exp, Q());
    await work(s.demo, Q("Which photo goes on the demo page?"));
    expect(await leads(s)).toContain("task 1, question 1");
    expect(lead(s, ANSWER(2, 1, "The croissant photo.", "The brief, summary."))).toContain("Demo site goes on with task 2");
    expect((await next(s.demo)).turn).toContain("The croissant photo.");
    expect((await next(s.exp)).state).toBe("wait");
    expect(lead(s, ANSWER(2, 1, "Another photo.", "The brief, summary."))).toContain("doesn't wait for you now");
    expect(lead(s, ANSWER(1, 7))).toContain("doesn't wait for you now");
    expect(lead(s, ANSWER(1, 1))).toContain("Export goes on with task 1");
  });

  it("an answer without a name counts only for the question the lead was handed", async () => {
    const s = await team();
    const bare = ANSWER(1, 1).replace(/^## Answers\n.*\n\n/, "");
    await work(s.exp, Q());
    await work(s.demo, Q("Which photo goes on the demo page?"));
    expect(lead(s, bare)).toContain("more than one question waits");
    await leads(s);
    core.pageAnswer(1, s.id, 1, 1, "Whole dollars.");
    // The question it was handed is gone; its answer must not land on the other one.
    expect(lead(s, bare)).toContain("doesn't wait for you now");
    expect(task(s.id, 2).question).toMatchObject({ passed: null });
  });

  it("the lead can still give out or drop tasks while a question waits", async () => {
    const s = await team();
    await work(s.exp, Q());
    await leads(s);
    expect(lead(s, T("Write a second export", "Export"))).toContain("Task 3");
    expect(lead(s, T("Write a second export", "Export"))).toContain("nothing was posted");
    expect(lead(s, "## Drop\n- task 1\n")).toContain("Dropped task 1");
    expect(task(s.id, 1).question).toBeNull();
    expect((await next(s.exp)).turn).toContain("Write a second export");
    expect(() => core.pageAnswer(1, s.id, 1, 1, "Too late.")).toThrow("This task has ended");
  });
});

describe("passed to the user", () => {
  it("one phone alert with no words of the question, only that task waits, and the answer goes to the same seat", async () => {
    const s = await team();
    await work(s.exp, Q());
    await leads(s);
    expect(lead(s, PASS(1, 1))).toContain("Only task 1 waits");
    const sent = alerts();
    expect(sent.map((m) => m.subject)).toEqual(["Question for you: Menu export"]);
    expect(sent[0].body).toBe("Status: task 1 waits for your answer. Answer it on the board page.");
    expect(states(s.id)).toEqual(["flagged", "running"]);
    expect(view(s.id).debate.status).toBe("running");
    expect((await next(s.demo)).state).toBe("work");
    expect((await next(s.exp)).state).toBe("wait");
    // The lead can't answer it any more, and no button for results shows.
    expect(lead(s, ANSWER(1, 1))).toContain("doesn't wait for you now");
    const html = await page(s.id);
    expect(html).toContain("Task 1: Export has a question for you");
    expect(html).toContain("I would suggest cents.");
    expect(html).not.toContain("Accept anyway");
    expect(() => core.pageAcceptAnyway(1, s.id, "")).toThrow("no result waiting");
    expect(() => core.pageSendBack(1, s.id, "")).toThrow("Only a flagged result");
    core.pageAnswer(1, s.id, 1, 1, "Cents, always two digits.");
    expect(states(s.id)).toEqual(["running", "running"]);
    const w = await next(s.exp);
    expect(w.turn).toContain("answered on the board page:\n\nCents, always two digits.");
    expect(await page(s.id)).not.toContain("has a question for you");
    expect(() => core.pageAnswer(1, s.id, 1, 1, "Again.")).toThrow("already answered");
  });

  it("the session waits for the user only when nothing else can go on, through a pause too", async () => {
    const s = await team();
    await work(s.exp, Q());
    await leads(s);
    lead(s, PASS(1, 1));
    await work(s.demo, R());
    await leads(s);
    lead(s, V(task(s.id, 2).revision));
    expect(view(s.id).debate.status).toBe("flagged");
    expect(await leads(s)).toContain("They answer the question, or stop, on the board page");
    expect(core.getStatus(s.id)).toContain("Export has a question in task 1. Answer it on the board page.");
    core.pause(s.id);
    core.pageAnswer(1, s.id, 1, 1, "Cents.");
    expect(view(s.id).debate.status).toBe("paused");
    expect((await next(s.exp)).state).toBe("wait");
    core.resume(s.id);
    expect(view(s.id).debate.status).toBe("running");
    expect((await next(s.exp)).turn).toContain("Cents.");
  });

  it("a pause and Resume keep a question that still waits", async () => {
    const s = await team();
    await work(s.exp, Q());
    await leads(s);
    lead(s, PASS(1, 1));
    core.pause(s.id);
    core.resume(s.id);
    expect(states(s.id)).toEqual(["flagged", "running"]);
    expect(task(s.id, 1).question).toMatchObject({ n: 1 });
  });

  it("the user can answer before the lead does, and the lead's late answer isn't posted", async () => {
    const s = await team();
    await work(s.exp, Q());
    await leads(s);
    expect(await page(s.id)).toContain("You can also answer it here.");
    core.pageAnswer(1, s.id, 1, 1, "Whole dollars.");
    expect(lead(s, ANSWER(1, 1))).toContain("Nothing was posted");
    const w = await next(s.exp);
    expect(w.turn).toContain("Whole dollars.");
    expect(w.turn).not.toContain("dollars and cents");
  });

  it("a stopped session takes no answer, and nothing waits on its page", async () => {
    const s = await team();
    await work(s.exp, Q());
    core.stop(s.id);
    expect(() => core.pageAnswer(1, s.id, 1, 1, "Cents.")).toThrow("has ended");
    expect(await page(s.id)).not.toContain("Send the answer");
  });

  it("refuses an empty answer, a very long one and a question that isn't there", async () => {
    const s = await team();
    await work(s.exp, Q());
    expect(() => core.pageAnswer(1, s.id, 1, 1, "  ")).toThrow("empty");
    expect(() => core.pageAnswer(1, s.id, 1, 1, "x".repeat(4001))).toThrow("too long");
    expect(() => core.pageAnswer(1, s.id, 1, 2, "Cents.")).toThrow("no such question");
    expect(() => core.pageAnswer(1, s.id, 2, 1, "Cents.")).toThrow("no such question");
    expect(() => core.pageAnswer(99, s.id, 1, 1, "Cents.")).toThrow();
  });
});

describe("an answer is never an approval", () => {
  it("\"approved\" in an answer starts nothing: the step still waits for the button", async () => {
    const s = await team();
    await work(s.exp, Q("May I publish the export?"));
    await leads(s);
    lead(s, PASS(1, 1));
    core.pageAnswer(1, s.id, 1, 1, "Approved, publish it.");
    await work(s.exp, R("The export is ready.", "- publish the export"));
    await leads(s);
    lead(s, V(task(s.id, 1).revision));
    expect(states(s.id)[0]).toBe("waiting_approval");
    expect(task(s.id, 1).approval!.asks).toEqual(["publish the export"]);
  });

  it("a question after an approval leaves it as it was", async () => {
    const s = await team();
    await work(s.exp, R("The export is ready.", "- publish the export"));
    await leads(s);
    lead(s, V(task(s.id, 1).revision));
    core.pageDecide(1, s.id, true, "", 1);
    await work(s.exp, Q("Under which name should it be published?"));
    await leads(s);
    lead(s, ANSWER(1, 1, "Harbor export.", "The brief, summary."));
    const w = await next(s.exp);
    expect(w.turn).toContain("APPROVED these actions");
    expect(w.turn).toContain("Harbor export.");
  });
});

describe("the rest of the flow", () => {
  it("works after a review and after a check, and the checker sees the answer", async () => {
    const s = await team({ checker: true });
    const check = (rev: string, v: string) => core.postTurn("gpt", s.id, `## Checked\n${rev}\n\n## Verdict\n${v}\n\n## Notes\nRead it against the criteria.\n${v === "fix" ? "\n## Changes\n- name the file format\n" : ""}`, s.checker);
    await work(s.exp, R());
    const one = task(s.id, 1).revision;
    check(one, "fix");
    await work(s.exp, Q("Which file format is meant?"));
    expect(states(s.id)[0]).toBe("running");
    await leads(s);
    lead(s, ANSWER(1, 1, "CSV.", "The brief, summary."));
    const w = await next(s.exp);
    expect(w.turn).toContain("name the file format");
    expect(w.turn).toContain("CSV.");
    await core.workerPost(s.exp, "pc-1", w.step!, R("Now as CSV."));
    expect(task(s.id, 1).revision).toMatch(/^v2-/);
    expect(await core.waitForTurn("gpt", s.id, 0, s.checker)).toContain("Which file format is meant?");
  });

  it("a task may ask five questions, and then has to finish", async () => {
    const s = await team();
    for (let n = 1; n <= 5; n++) {
      await work(s.exp, Q(`Question number ${n} about cents?`));
      await leads(s);
      lead(s, ANSWER(1, n));
    }
    expect((await next(s.exp)).turn).toContain("has asked the 5 questions it may ask");
    expect((await work(s.exp, Q())).status).toBe("rejected");
    expect((await work(s.exp, R())).status).toBe("posted");
  });

  it("a message from the user still needs its reply in the result, not in the question", async () => {
    const s = await team();
    core.pageComment(1, s.id, "@Export please use two digits for cents");
    const w = await next(s.exp);
    expect(w.turn).toContain("two digits for cents");
    expect((await core.workerPost(s.exp, "pc-1", w.step!, Q()))!.status).toBe("posted");
    await leads(s);
    lead(s, ANSWER(1, 1));
    expect((await next(s.exp)).turn).toContain("two digits for cents");
  });

  it("one reminder when the lead went quiet with a question, and none while the user has it", async () => {
    const s = await team();
    await work(s.exp, Q());
    await leads(s);
    t += NUDGE_MS + 1000;
    await next(s.exp);
    await next(s.demo);
    core.check();
    core.check();
    expect(alerts().map((m) => m.subject)).toEqual(["Your Claude chat stopped: Menu export"].map((x) => expect.stringMatching(/stopped: Menu export$/) as unknown as string));
    lead(s, PASS(1, 1));
    alerts();
    t += NUDGE_MS + 1000;
    await next(s.exp);
    await next(s.demo);
    core.check();
    expect(alerts()).toEqual([]);
  });

  it("only who may direct the seat can answer; others see the question without the box", async () => {
    core.updatePerson(1, { name: "Alex" });
    const client = core.addClient(1, "Harbor Bakery");
    const invited = async (name: string, role: string) => core.useLink(await core.invite(1, client, `${name.toLowerCase()}@example.test`, name, role), "invite");
    const dana = await invited("Dana", "Approver");
    const robin = await invited("Robin", "Commenter");
    const s = await team({ client });
    sql("UPDATE debates SET client_id = ? WHERE id = ?", client, s.id);
    core.pageSetDirect(1, s.id, keyOf(s.id, "Export"), "owner", []);
    await work(s.exp, Q());
    for (const who of [dana, robin]) {
      expect(() => core.pageAnswer(who, s.id, 1, 1, "Cents.")).toThrow("Only the Owner, or an Approver who can direct Export");
      const html = await page(s.id, who);
      expect(html).toContain("Should the export have prices with cents?");
      expect(html).not.toContain("Send the answer");
    }
    core.pageSetDirect(1, s.id, keyOf(s.id, "Export"), "approvers", []);
    expect(await page(s.id, dana)).toContain("Send the answer");
    core.pageAnswer(dana, s.id, 1, 1, "Cents.");
    expect((await next(s.exp)).turn).toContain("Dana answered on the board page");
  });

  it("the words of a question are shown as text, never as part of the page", async () => {
    const s = await team();
    await work(s.exp, Q("Is <img src=x onerror=alert(1)> the right photo?"));
    const html = await page(s.id);
    expect(html).toContain("&#60;img src=x");
    expect(html).not.toContain("<img src=x");
  });

  it("a session from before has no questions: the format of a result is still asked for", async () => {
    const opened = core.openDebate("claude", { title: "Older", brief: BRIEF, mode: "tasks", otherApp: "gpt" });
    const id = opened.match(/d[0-9a-f]{8}/)![0];
    const mine = opened.match(/h-[0-9a-f]+/)![0];
    beforeTasks(sql);
    core = new BoardCore(sql, () => ++t);
    const theirs = core.join("gpt", id, "", "").match(/h-[0-9a-f]+/)![0];
    core.postTurn("claude", id, T("Write the menu export", "").replace("## For\n\n\n", ""), mine);
    expect(await core.waitForTurn("gpt", id, 0, theirs)).not.toContain("post a question instead");
    expect(core.postTurn("gpt", id, Q(), theirs)).toContain("Not posted");
  });
});

describe("any order of moves", () => {
  it.each(Array.from({ length: 40 }, (_, i) => i + 1))("nothing is lost and nothing gets stuck (%i)", async (seed) => {
    let x = seed * 7919;
    const roll = (n: number) => { x = (x * 1103515245 + 12345) % 2147483648; return Math.floor((x / 2147483648) * n); };
    const s = await team();
    const keys = [s.exp, s.demo];
    let answers = 0;
    for (let i = 0; i < 60 && view(s.id).debate.status !== "done"; i++) {
      const v = view(s.id);
      const waits = v.tasks!.filter((x) => x.question);
      // A question always belongs to a task that isn't finished, and one passed on is the only reason a task is flagged here.
      for (const q of v.tasks!) expect(q.status === "flagged", JSON.stringify(q)).toBe(!!q.question && q.question.passed !== null);
      const move = roll(6);
      if (move < 2) {
        const w = await next(keys[move]);
        if (w.state !== "work") continue;
        const asked = v.turns.filter((y) => y.kind === "question" && y.round === move + 1).length;
        expect((await core.workerPost(keys[move], "pc-1", w.step!, roll(2) && asked < 5 ? Q() : R()))!.status).toBe("posted");
      } else if (move === 2 && waits.length) {
        const q = waits[roll(waits.length)];
        core.pageAnswer(1, s.id, q.n, q.question!.n, "Cents.");
        answers++;
      } else if (move === 3) {
        core.pause(s.id);
        expect((await next(keys[roll(2)])).state).toBe("wait");
        core.resume(s.id);
      } else if (v.debate.status !== "flagged") {
        const turn = await leads(s);
        const named = /## Answers\ntask (\d+), question (\d+)/.exec(turn);
        const rev = /## Reviewed\n(v\d+-[0-9a-f]{12})/.exec(turn);
        if (named) {
          const pass = roll(2);
          expect(lead(s, (pass ? PASS : ANSWER)(Number(named[1]), Number(named[2])))).toMatch(/^Posted/);
          if (!pass) answers++;
        } else if (rev) expect(lead(s, V(rev[1]))).toMatch(/^Posted/);
      }
    }
    // From wherever it got to, everybody doing their part ends it.
    for (let i = 0; i < 30 && view(s.id).debate.status !== "done"; i++) {
      for (const q of view(s.id).tasks!.filter((x) => x.question)) { core.pageAnswer(1, s.id, q.n, q.question!.n, "Cents."); answers++; }
      for (const k of keys) { const w = await next(k); if (w.state === "work") await core.workerPost(k, "pc-1", w.step!, R()); }
      const rev = /## Reviewed\n(v\d+-[0-9a-f]{12})/.exec(await leads(s));
      if (rev) lead(s, V(rev[1]));
      else if (view(s.id).tasks!.every((x) => x.status === "done")) lead(s, WORKS);
    }
    const end = view(s.id);
    expect(end.debate).toMatchObject({ status: "done", outcome: "accepted" });
    const kinds = end.turns.map((y) => y.kind);
    expect(kinds.filter((k) => k === "question")).toHaveLength(answers);
    expect(kinds.filter((k) => k === "answer")).toHaveLength(answers);
    // One phone alert for each question that was passed on.
    expect(sql("SELECT COUNT(*) AS n FROM outbox WHERE key LIKE 'question:%'")[0].n).toBe(kinds.filter((k) => k === "passed").length);
  });
});

describe("reading the posts", () => {
  it("tells questions from results and answers from reviews", () => {
    expect([isQuestion(Q()), isQuestion(R())]).toEqual([true, false]);
    expect(() => isQuestion(`${Q()}\n${R()}`)).toThrow(FormatError);
    expect([isAnswer(ANSWER(1, 1)), isAnswer(PASS(1, 1)), isAnswer(V("v1-000000000000")), isAnswer(T("Write", "Export"))]).toEqual([true, true, false, false]);
    expect(answeredIn(ANSWER(12, 3))).toEqual({ task: 12, n: 3 });
    expect(answeredIn("## Answer\nYes")).toBeNull();
    expect(parseAnswer(PASS(1, 1)).kind).toBe("passed");
    expect(() => parseAnswer(`${ANSWER(1, 1)}\n## Pass to the user\nNot sure.`)).toThrow("not both");
    expect(() => parseQuestion("## Question\nWhy?")).toThrow("too short");
    expect(parseAnswer(ANSWER(1, 1, "Yes.", "Nothing in the brief says no, but the user's words in this chat do: use cents.")).kind).toBe("answer");
    expect(parseAnswer(ANSWER(1, 1, "Да.", "Бриф, решения")).kind).toBe("answer");
  });
});
