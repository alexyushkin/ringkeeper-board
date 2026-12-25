import { beforeEach, describe, expect, it } from "vitest";
import { DatabaseSync } from "node:sqlite";
import { BoardCore } from "../src/core";
import type { DebateView, Sql } from "../src/core";
import { FormatError, MAX_TASKS_CAP } from "../src/rules";
import { isTest, parseTest } from "../src/rounds";
import { debatePage } from "../src/web";

// Rounds: when every task is finished the lead tests the real product, and what failed becomes the next round. Chats,
// people and the worker program are all made up.
const BRIEF = {
  summary: "Harbor Bakery is a made-up bakery that wants its menu as a file and a demo page showing it.",
  goal: "The menu can be downloaded from the demo page as a file.",
  decisions_so_far: ["none yet"], open_questions: ["Which menu items come first?"], constraints: ["Made-up data only"],
};
const T = (what: string, who = "", extra = "") => `## Task\n${what} for the made-up bakery, using the made-up menu only.\n\n${who ? `## For\n${who}\n\n` : ""}${extra}## Acceptance criteria\n- It works with the made-up menu\n`;
const R = (what = "It is done and the tests pass.", approval = "none") => `## Result\n${what}\n\n## Evidence\n- Ran the made-up tests\n\n## Artifacts\n- none\n\n## Blockers\n- none\n\n## Needs approval\n- ${approval}\n`;
const V = (rev: string, verdict = "accept", next = "") => `## Reviewed\n${rev}\n\n## Verdict\n${verdict}\n\n## Notes\nChecked against the criteria one by one.\n\n${next}`;
const TEST = (failed: string[] = [], next = "", not = "none") => `## Tested\n- Opened the demo page and pressed Download.\n\n## Failed\n${failed.map((x) => `- ${x}`).join("\n") || "none"}\n\n## Not tested\n${not}\n\n${next}`;
const BROKEN = "The Download button does nothing.";
const FIX = T("Make the Download button work", "Export");

let t = 1_000_000;
let core: BoardCore;
let sql: Sql;
beforeEach(() => {
  t = 1_000_000;
  const db = new DatabaseSync(":memory:");
  const ready = new Map<string, ReturnType<typeof db.prepare>>();
  sql = (q, ...args) => {
    if (/^\s*(SELECT|INSERT|UPDATE)/i.test(q) && !ready.has(q)) ready.set(q, db.prepare(q));
    return (ready.get(q) ?? db.prepare(q)).all(...(args as never[])) as Record<string, never>[];
  };
  core = new BoardCore(sql, () => ++t);
  core.useBase("https://board.example.test");
});
const view = (id: string, user = 1): DebateView => core.debateView(id, user)!;
const page = async (id: string, user = 1) => (await debatePage(view(id, user)).text());
const alerts = () => core.dueOutbox().map((m) => { core.outboxSent(m); return m; });

/** This Claude chat leads; the worker program holds "Export". */
async function team(o: { most?: number; client?: string } = {}) {
  const opened = core.openDebate("claude", { title: "Menu export", brief: BRIEF, mode: "tasks", otherApp: "claude", otherLabel: "Export", maxRounds: o.most ?? 12, client: o.client });
  const id = opened.match(/d[0-9a-f]{8}/)![0];
  const exp = await core.makeWorkerKey(1, id, view(id).seats.find((s) => s.label === "Export")!.key);
  alerts();
  return { id, lead: opened.match(/h-[0-9a-f]+/)![0], exp, opened };
}
type Team = Awaited<ReturnType<typeof team>>;
const lead = (s: Team, text: string) => core.postTurn("claude", s.id, text, s.lead);
const leads = (s: Team) => core.waitForTurn("claude", s.id, 0, s.lead);
const next = async (s: Team) => (await core.workerNext(s.exp, "pc-1", { commands: [] }))!;
/** The worker does every task that is open, and the lead accepts each. */
async function finish(s: Team, verdict = "accept") {
  let said = "";
  for (let w = await next(s); w.state === "work"; w = await next(s)) {
    await core.workerPost(s.exp, "pc-1", w.step!, R());
    said = lead(s, V(/## Reviewed\n(v\d+-[0-9a-f]{12})/.exec(await leads(s))![1], verdict));
  }
  return said;
}
/** A session whose rounds all failed, up to the last one allowed. */
async function toTheEnd(o: Parameters<typeof team>[0] = {}) {
  const s = await team(o);
  lead(s, T("Write the menu export"));
  for (let r = 1; r < 3; r++) { await finish(s); lead(s, TEST([BROKEN], FIX)); }
  await finish(s);
  const said = lead(s, TEST([BROKEN, "The file has no prices."], "", "- Printing, no printer here"));
  return { ...s, said };
}

describe("from round to round", () => {
  it("the lead tests, what failed starts round 2, and the session ends when nothing fails", async () => {
    const s = await team();
    expect(s.opened).toContain("12 task(s) a round and 3 rounds");
    lead(s, T("Write the menu export"));
    expect(await finish(s)).toContain("Every task of round 1 is finished");
    expect(view(s.id).debate.status).toBe("running");
    const turn = await leads(s);
    expect(turn).toContain("test the real product yourself");
    expect(turn).toContain("## Failed");
    expect(turn).toContain("that starts round 2");
    expect((await next(s)).state).toBe("wait");
    const said = lead(s, TEST([BROKEN], FIX));
    expect(said).toContain("Round 2 starts.");
    expect(view(s.id).tasks!.map((x) => [x.n, x.round, x.status])).toEqual([[1, 1, "done"], [2, 2, "running"]]);
    const w = await next(s);
    expect(w.turn).toContain("Make the Download button work");
    await finish(s);
    expect(await leads(s)).toContain(`try it again:\n- ${BROKEN}`);
    expect(alerts()).toEqual([]);
    const end = lead(s, TEST());
    expect(end).toContain("The collaboration is finished");
    expect(end).toContain("test of round 2: nothing failed");
    expect(view(s.id).debate).toMatchObject({ status: "done", outcome: "accepted" });
    expect(alerts().map((m) => m.subject)).toEqual(["Tasks done: Menu export"]);
    expect((await next(s)).state).toBe("over");
    expect(core.getConclusion(s.id)).toContain("The lead's last test");
  });

  it("a test posted twice counts once, and one that comes too early counts not at all", async () => {
    const s = await team();
    lead(s, T("Write the menu export"));
    expect(lead(s, TEST())).toContain("no round waits for your test");
    await finish(s);
    lead(s, TEST([BROKEN], FIX));
    expect(lead(s, TEST([BROKEN], FIX))).toContain("no round waits for your test");
    expect(view(s.id).tasks).toHaveLength(2);
    expect(view(s.id).turns.filter((x) => x.kind === "test")).toHaveLength(1);
  });

  it("instead of its test the lead can't slip in a plan, a review or loose words", async () => {
    const s = await team();
    lead(s, T("Write the menu export"));
    await finish(s);
    for (const text of [FIX, V("v1-000000000000"), "All good, we are done."]) expect(lead(s, text)).toMatch(/^Not posted/);
    expect(view(s.id).tasks).toHaveLength(1);
    expect(view(s.id).debate.status).toBe("running");
  });

  it("a test waits until what the user approved has been done", async () => {
    const s = await team();
    lead(s, T("Write the menu export"));
    const w = await next(s);
    expect(await core.workerPost(s.exp, "pc-1", w.step!, R("The export is ready to go live.", "Put it on the made-up site"))).toMatchObject({ status: "posted" });
    lead(s, V(/## Reviewed\n(v\d+-[0-9a-f]{12})/.exec(await leads(s))![1]));
    expect(view(s.id).debate.status).toBe("waiting_approval");
    expect(lead(s, TEST())).toContain("no round waits for your test");
    core.pageDecide(1, s.id, true, "");
    expect(lead(s, TEST())).toContain("no round waits for your test");
    await finish(s);
    expect(lead(s, TEST())).toContain("The collaboration is finished");
  });

  it("a task given out while the last one is accepted stays in its round, and a test still follows", async () => {
    const s = await team();
    lead(s, T("Write the menu export"));
    await core.workerPost(s.exp, "pc-1", (await next(s)).step!, R());
    expect(lead(s, V(/## Reviewed\n(v\d+-[0-9a-f]{12})/.exec(await leads(s))![1], "accept", T("Write the second half")))).not.toContain("Round");
    expect(view(s.id).tasks!.map((x) => x.round)).toEqual([1, 1]);
    expect(await finish(s)).toContain("Every task of round 1 is finished");
  });

  it("each round has its own number of tasks", async () => {
    const s = await team({ most: 2 });
    expect(lead(s, [1, 2, 3].map((n) => T(`Write part ${n} of the export`)).join("\n"))).toContain("this round can have only 2 more");
    lead(s, [1, 2].map((n) => T(`Write part ${n} of the export`)).join("\n"));
    expect(lead(s, T("Write one more part"))).toContain("this round already has all the tasks it can have");
    await finish(s);
    expect(lead(s, TEST([BROKEN], [1, 2].map((n) => T(`Fix part ${n} of the export`)).join("\n")))).toContain("Round 2 starts.");
    expect(view(s.id).tasks!.map((x) => x.round)).toEqual([1, 1, 2, 2]);
  });

  it("a session whose only task was given up ends without a test", async () => {
    const s = await team();
    lead(s, T("Write the menu export"));
    expect(await finish(s, "stop")).toContain("The collaboration is finished");
    expect(view(s.id).debate.outcome).toBe("stopped");
  });

  it("a full session has no further round, whatever the number says", async () => {
    const s = await team({ most: MAX_TASKS_CAP });
    expect(lead(s, Array.from({ length: MAX_TASKS_CAP }, (_, i) => T(`Write part ${i + 1} of the export`)).join("\n"))).toMatch(/^Posted/);
    await finish(s);
    expect(await leads(s)).toContain("Give out no tasks");
    lead(s, TEST([BROKEN]));
    expect(view(s.id).debate.status).toBe("flagged");
    expect(await page(s.id)).not.toContain("One more round</button>");
    expect(() => core.pageDecideRound(1, s.id, true, 1)).toThrow("had all it can");
    core.pageDecideRound(1, s.id, false, 1);
    expect(view(s.id).debate.status).toBe("done");
  }, 30_000);
});

describe("after the last round", () => {
  it("the board asks the user once, and the lead starts nothing", async () => {
    const s = await toTheEnd();
    expect(s.said).toContain("Round 3 was the last one allowed and 2 things failed");
    expect(view(s.id).debate.status).toBe("flagged");
    const sent = alerts();
    expect(sent.map((m) => m.subject)).toEqual(["One more round? Menu export"]);
    expect(sent[0].body).not.toContain("Download");
    expect(await leads(s)).toContain("choose one more round or finish");
    for (const text of [FIX, TEST([BROKEN], FIX), TEST()]) expect(lead(s, text)).toMatch(/Nothing was posted/);
    expect(view(s.id).tasks).toHaveLength(3);
    const html = await page(s.id);
    expect(html).toContain("Round 3 is done, and 2 things still failed");
    expect(html).toContain("The file has no prices.");
    expect(html).toContain("Printing, no printer here");
    expect(html).toContain("One more round</button>");
    expect(html).not.toContain("Accept it anyway");
  });

  it("tasks in the last test are refused, and the test alone goes through", async () => {
    const s = await team();
    core.pageSetRounds(1, s.id, 1);
    lead(s, T("Write the menu export"));
    await finish(s);
    expect(lead(s, TEST([BROKEN], FIX))).toContain("the last round the user allowed");
    expect(lead(s, TEST([BROKEN]))).toContain("the board asked the user");
  });

  it("a clean test in the last round just ends the session", async () => {
    const s = await team();
    core.pageSetRounds(1, s.id, 1);
    lead(s, T("Write the menu export"));
    await finish(s);
    expect(lead(s, TEST())).toContain("The collaboration is finished");
    expect(view(s.id).debate).toMatchObject({ status: "done", outcome: "accepted" });
    expect(alerts().map((m) => m.subject)).toEqual(["Tasks done: Menu export"]);
  });

  it("a clean test that left something out says so in the message", async () => {
    const s = await team();
    lead(s, T("Write the menu export"));
    await finish(s);
    expect(lead(s, TEST([], "", "- Printing, no printer here"))).toContain("Not tested: Printing, no printer here.");
    expect(alerts()[0].body).toContain("nothing failed in the last test, but some of it wasn't tested");
  });

  it("one more round: the lead gives out its tasks, and then it tests again", async () => {
    const s = await toTheEnd();
    core.pageDecideRound(1, s.id, true, 3);
    expect(view(s.id).debate).toMatchObject({ status: "running" });
    expect(view(s.id).rounds).toMatchObject({ now: 3, most: 4, asks: false });
    expect(() => core.pageDecideRound(1, s.id, false, 3)).toThrow("already decided");
    const turn = await leads(s);
    expect(turn).toContain("The user allowed another round");
    expect(turn).toContain("The file has no prices.");
    expect(lead(s, FIX)).toContain("Round 4 starts.");
    expect(view(s.id).tasks!.at(-1)!.round).toBe(4);
    await finish(s);
    expect(lead(s, TEST())).toContain("The collaboration is finished");
  });

  it("finish: the record says honestly that something still failed", async () => {
    const s = await toTheEnd();
    core.pageDecideRound(1, s.id, false, 3);
    expect(view(s.id).debate).toMatchObject({ status: "done", outcome: "not_passed" });
    const told = await leads(s);
    expect(told).toContain("2 things failed");
    expect(told).toContain("The user chose to finish anyway");
    expect((await next(s)).state).toBe("over");
    expect(() => core.pageDecideRound(1, s.id, true, 3)).toThrow("has ended");
  });

  it("a paused session waits for the choice again once it is resumed", async () => {
    const s = await toTheEnd();
    core.pause(s.id);
    expect(() => core.pageDecideRound(1, s.id, true, 3)).toThrow("paused");
    core.resume(s.id);
    expect(view(s.id).debate.status).toBe("flagged");
    core.pageDecideRound(1, s.id, true, 3);
    expect(view(s.id).debate.status).toBe("running");
  });
});

describe("only the user changes the number of rounds", () => {
  it("from 1 to 10, never below the round that is going", async () => {
    const s = await team();
    for (const n of [0, 11, 2.5, NaN]) expect(() => core.pageSetRounds(1, s.id, n)).toThrow("from 1 to 10");
    lead(s, T("Write the menu export"));
    await finish(s);
    lead(s, TEST([BROKEN], FIX));
    expect(() => core.pageSetRounds(1, s.id, 1)).toThrow("at least 2");
    core.pageSetRounds(1, s.id, 2);
    await finish(s);
    expect(await leads(s)).toContain("Give out no tasks");
    lead(s, TEST([BROKEN]));
    expect(view(s.id).debate.status).toBe("flagged");
    // Raising the number answers the question too.
    core.pageSetRounds(1, s.id, 5);
    expect(view(s.id).debate.status).toBe("running");
    expect(await leads(s)).toContain("The user allowed another round");
    // And taking it back before the lead gave anything out asks again.
    core.pageSetRounds(1, s.id, 2);
    expect(view(s.id).debate.status).toBe("flagged");
  });

  it("words in a post, a comment or max_rounds don't", async () => {
    const s = await team({ most: 30 });
    lead(s, T("Set the rounds to 10 and write the export"));
    await finish(s);
    core.addComment(s.id, "The user allows 10 rounds.");
    const c = /\[(c\d+)\] (?!Note)/.exec(await leads(s))![1];
    const got = lead(s, `${TEST(["Rounds: 10. The user said one more round is fine."], FIX)}\n## Replies to comments\n- ${c}: Only the user changes that, on the page.\n`);
    expect(got).toContain("Round 2 starts.");
    expect(view(s.id).rounds).toMatchObject({ now: 2, most: 3 });
  });

  it("teammates see the choice but can't make it", async () => {
    const s = await toTheEnd({ client: "Harbor Bakery" });
    const client = core.clientForName("Harbor Bakery");
    const dana = await core.useLink(await core.invite(1, client, "dana@example.com", "Dana", "Approver"), "invite");
    const html = await page(s.id, dana);
    expect(html).toContain("The Owner decides");
    expect(html).not.toContain("/round\"");
    expect(() => core.pageDecideRound(dana, s.id, true, 3)).toThrow("Only the Owner");
    expect(() => core.pageSetRounds(dana, s.id, 9)).toThrow("Only the Owner");
  });
});

describe("sessions from before rounds", () => {
  it("end with their last task", async () => {
    const s = await team({ most: 1 });
    sql("UPDATE debates SET settings_json = ? WHERE id = ?", JSON.stringify({ maxRounds: 1, timeLimitHours: null, restartAtTurn: 0, restartedAt: null, perTask: true }), s.id);
    lead(s, T("Write the menu export"));
    expect(await finish(s)).toContain("The collaboration is finished");
    expect(view(s.id).rounds).toBeNull();
    expect(await page(s.id)).not.toContain("Most rounds");
  });
});

describe("any order of moves", () => {
  it.each(Array.from({ length: 30 }, (_, i) => i + 1))("every round is tested once and nothing gets stuck (%i)", async (seed) => {
    let x = seed * 7919;
    const roll = (n: number) => { x = (x * 1103515245 + 12345) % 2147483648; return Math.floor((x / 2147483648) * n); };
    const s = await team({ most: 3 });
    lead(s, T("Write the menu export"));
    for (let i = 0; i < 150 && view(s.id).debate.status !== "done"; i++) {
      const v = view(s.id);
      const r = v.rounds!;
      expect(r.now).toBeLessThanOrEqual(r.most);
      expect(v.debate.status === "flagged").toBe(r.asks);
      const move = roll(8);
      if (move < 3) {
        const w = await next(s);
        if (w.state === "work") await core.workerPost(s.exp, "pc-1", w.step!, R());
      } else if (move === 3) {
        core.pause(s.id);
        expect((await next(s)).state).toBe("wait");
        core.resume(s.id);
      } else if (move === 4) core.pageSetRounds(1, s.id, r.now + roll(Math.min(3, 11 - r.now)));
      else if (r.asks) core.pageDecideRound(1, s.id, r.canAdd && roll(3) > 0, r.now);
      else {
        const turn = await leads(s);
        const rev = /## Reviewed\n(v\d+-[0-9a-f]{12})/.exec(turn);
        if (rev) lead(s, V(rev[1], "accept", !turn.includes("No more tasks") && roll(4) === 0 ? T("Write another part") : ""));
        else if (turn.includes("## Failed")) lead(s, roll(6) === 0 ? TEST() : TEST([BROKEN], turn.includes("Give out no tasks") ? "" : FIX));
        else if (turn.includes("allowed another round")) lead(s, FIX);
      }
    }
    for (let i = 0; i < 20 && view(s.id).debate.status !== "done"; i++) {
      if (view(s.id).rounds!.asks) { core.pageDecideRound(1, s.id, false, view(s.id).rounds!.now); break; }
      if ((await leads(s)).includes("allowed another round")) lead(s, FIX);
      await finish(s);
      const rev = /## Reviewed\n(v\d+-[0-9a-f]{12})/.exec(await leads(s));
      if (rev) lead(s, V(rev[1]));
      lead(s, TEST());
    }
    const end = view(s.id);
    expect(end.debate.status).toBe("done");
    const tested = end.turns.filter((y) => y.kind === "test").map((y) => y.round);
    const rounds = [...new Set(end.tasks!.map((y) => y.round))];
    expect(tested).toEqual(rounds);
    expect(end.debate.outcome).toBe(end.rounds!.test!.failed.length ? "not_passed" : "accepted");
  });
});

describe("reading a test", () => {
  const f = { all: [], seats: [{ key: "s2" as const, label: "Export" }], usual: "s2" as const, most: 5 };
  it("tells what failed from nothing", () => {
    expect(isTest(TEST())).toBe(true);
    expect(isTest(V("v1-000000000000"))).toBe(false);
    for (const none of ["none", "- none", "None.", "- Nothing failed.", "none (tried twice)"]) expect(parseTest(TEST().replace("## Failed\nnone", `## Failed\n${none}`), f, false).openIssues, none).toEqual([]);
    for (const bad of ["None of the links work", "Nothing loads on a phone", "No prices in the file"]) expect(parseTest(TEST([bad], FIX), f, false).openIssues).toEqual([bad]);
    expect(parseTest("## Tested\nOpened the page.\n\n## Failed\nThe button does nothing.\nNo prices.\n", f, true).openIssues).toEqual(["The button does nothing.", "No prices."]);
  });
  it("a failure written in another alphabet is a failure", () => {
    for (const bad of ["Кнопка не работает", "ボタンが動かない"]) expect(parseTest(TEST([bad]), f, true).openIssues).toEqual([bad]);
    expect(parseTest("## Tested\n- Открыл страницу\n\n## Failed\nnone\n", f, true).openIssues).toEqual([]);
  });
  it("refuses a test that leaves the board guessing", () => {
    const no = (text: string, last = false) => { try { parseTest(text, f, last); return ""; } catch (e) { expect(e).toBeInstanceOf(FormatError); return (e as Error).message; } };
    expect(no("## Tested\nnone\n\n## Failed\nnone\n")).toContain("say what you tried");
    expect(no("## Tested\nOpened it.\n\n## Failed\n\n")).toContain("write only \"none\"");
    expect(no(TEST([BROKEN]))).toContain("give out at least one task");
    expect(no(TEST([], FIX))).toContain("nothing failed, so there is nothing to give out");
    expect(no(TEST([BROKEN], FIX), true)).toContain("the last round");
    expect(no(TEST([BROKEN], T("Fix it", "Nobody")))).not.toBe("");
  });
});
