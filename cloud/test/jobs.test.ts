// Seat jobs in the user's words, the four switches, and the review flow (multi-seat, part 2). Fake chats only.
import { DatabaseSync } from "node:sqlite";
import { beforeEach, describe, expect, it } from "vitest";
import { BoardCore, NUDGE_MS } from "../src/core";
import type { Sql } from "../src/core";

const BRIEF = {
  summary: "A made-up bakery, Harbor Bakery, wants a one-page spring menu with prices and allergy notes, written for its website.",
  goal: "A finished menu page the owner can paste into the website.",
  decisions_so_far: ["none yet"],
  open_questions: ["Which items and prices go on the spring menu?"],
  constraints: ["No claims that can't be checked"],
};
const TASK = "## Task\nWrite the spring menu page: six items with prices and allergy notes, in plain English.\n\n## Acceptance criteria\n- six items, each priced\n- allergy notes on each\n";
const result = (v: number) => `## Result\nVersion ${v}: six items with prices and allergy notes, ready to paste.\n\n## Needs approval\n- none\n`;
const PASS = "## Verdict\npass\n\n## Notes\nEvery claim checks out against the brief.\n";
const FIX = "## Verdict\nfix\n\n## Notes\nTwo prices don't match the brief.\n\n## Changes\n- Make the croissant $3.50\n- Make the scone $3.00\n";
const FLAG = "## Verdict\nflag for user\n\n## Notes\nThe gluten-free claim on the rye loaf can't be checked; the owner should decide.\n";
const ACCEPT = "## Verdict\naccept\n\n## Notes\nMeets the criteria.\n";

function memory(): Sql {
  const db = new DatabaseSync(":memory:");
  return (q, ...args) => db.prepare(q).all(...(args as never[])) as Record<string, never>[];
}
let t = 1_000_000;
let core: BoardCore;
beforeEach(() => {
  t = 1_000_000;
  core = new BoardCore(memory(), () => t);
  core.useBase("https://board.example.test");
});
const idOf = (text: string) => text.match(/(?:Live debate|Task session) (d[0-9a-f]{8})/)![1];
const handleOf = (text: string) => text.match(/handle for d[0-9a-f]{8}: (h-[0-9a-f]+)/)![1];
const status = (id: string) => core.debateView(id)!.debate.status;
const keyOf = (id: string, label: string) => core.debateView(id)!.seats.find((s) => s.label === label)!.key;
const drainSubjects = () => core.dueOutbox().map((m) => { core.outboxSent(m); return m.subject; });

/** The test from the prompt, on the cloud board (no seat runs on its own here): this Claude chat leads, Claude Code
 * works, a ChatGPT chat fact-checks and a second Claude chat reviews; both must pass results. */
async function team() {
  const opened = core.openDebate("claude", { title: "Spring menu", brief: BRIEF, mode: "tasks", otherApp: "claude", otherLabel: "Claude Code" });
  const id = idOf(opened);
  const lead = handleOf(opened);
  const worker = handleOf(core.join("claude", id, "", "repo"));
  core.addSeat("claude", id, lead, { app: "gpt", label: "Fact-checker", job: "fact-check every claim with real sources", switches: { mustPass: true, seesEveryVersion: false },
    usersWords: "Bring in a ChatGPT fact-checker: fact-check every claim with real sources, and it must pass every result. It doesn't need to see every version." });
  core.addSeat("claude", id, lead, { app: "claude", label: "Reviewer", job: "review every result against the spec", switches: { mustPass: true, seesEveryVersion: false },
    usersWords: "And a Claude reviewer: review every result against the spec, not necessarily every version." });
  const fact = handleOf(core.join("gpt", id, "", "Fact-check chat", "", "Fact-checker"));
  const rev = handleOf(core.join("claude", id, "", "Reviewer chat", "", "Reviewer"));
  await core.waitForTurn("claude", id, 0, lead);
  core.postTurn("claude", id, TASK, lead);
  return { id, lead, worker, fact, rev };
}

describe("the review flow", () => {
  it("a result reaches the lead only once both checkers have passed it", async () => {
    const { id, lead, worker, fact, rev } = await team();
    expect(await core.waitForTurn("claude", id, 0, worker)).toContain("Task 1 from the Claude chat");
    expect(core.postTurn("claude", id, result(1), worker)).toContain("Fact-checker and Reviewer must pass it before the lead sees it");
    expect(status(id)).toBe("in_review");
    // The lead isn't given it yet.
    expect(await core.waitForTurn("claude", id, 0, lead)).toContain("Still");
    const factTurn = await core.waitForTurn("gpt", id, 0, fact);
    expect(factTurn).toContain('"fact-check every claim with real sources"');
    expect(factTurn).toContain("posted version 1 of the result");
    expect(core.postTurn("gpt", id, PASS, fact)).toContain("Still waiting for Reviewer");
    expect(await core.waitForTurn("claude", id, 0, lead)).toContain("Still");
    expect(core.postTurn("claude", id, PASS, rev)).toContain("Every checker passed it");
    const leadTurn = await core.waitForTurn("claude", id, 0, lead);
    expect(leadTurn).toContain("checked and passed by Fact-checker and Reviewer");
    expect(core.postTurn("claude", id, ACCEPT, lead)).toContain("next you test the real product");
    expect(core.postTurn("claude", id, "## Tested\n- Opened it and tried every page.\n\n## Failed\nnone\n\n## Not tested\nnone\n", lead)).toContain("The collaboration is finished");
    expect(status(id)).toBe("done");
  });

  it("a fix sends it back with the notes, and only the checker that asked checks version 2", async () => {
    const { id, worker, fact, rev } = await team();
    core.postTurn("claude", id, result(1), worker);
    core.postTurn("gpt", id, PASS, fact);
    expect(core.postTurn("claude", id, FIX, rev)).toContain("goes back to Claude Code");
    const back = await core.waitForTurn("claude", id, 0, worker);
    expect(back).toContain("From Reviewer (fix)");
    expect(back).toContain("Make the croissant $3.50");
    core.postTurn("claude", id, result(2), worker);
    expect(core.debateView(id)!.pendingChecks).toEqual([keyOf(id, "Reviewer")]);
    expect(await core.waitForTurn("gpt", id, 0, fact)).toContain("Still");
    expect(core.postTurn("claude", id, PASS, rev)).toContain("Every checker passed it");
  });

  it("a checker that sees every version checks version 2 too", async () => {
    const { id, lead, worker, fact, rev } = await team();
    core.setSeatJob("claude", id, lead, "Fact-checker", undefined, { seesEveryVersion: true }, "The fact-checker must see every version.");
    core.postTurn("claude", id, result(1), worker);
    core.postTurn("gpt", id, PASS, fact);
    core.postTurn("claude", id, FIX, rev);
    core.postTurn("claude", id, result(2), worker);
    expect(core.debateView(id)!.pendingChecks.sort()).toEqual([keyOf(id, "Fact-checker"), keyOf(id, "Reviewer")].sort());
  });

  it("a flag pauses the result, tells the user, and nothing moves until they act", async () => {
    const { id, lead, worker, fact, rev } = await team();
    drainSubjects();
    core.postTurn("claude", id, result(1), worker);
    expect(core.postTurn("gpt", id, FLAG, fact)).toContain("flagged for the user");
    expect(status(id)).toBe("flagged");
    expect(core.debateView(id)!.debate.waitReason).toBe("Fact-checker wants you to look at this.");
    const subjects = drainSubjects();
    expect(subjects).toContain("Look at this: Spring menu");
    expect(core.postTurn("claude", id, PASS, rev)).toContain("Nothing was posted");
    expect(await core.waitForTurn("claude", id, 0, lead)).not.toContain("result for task 1");
    // The user sends it back.
    core.pageSendBack(1, id, "Drop the gluten-free claim.");
    expect(status(id)).toBe("running");
    expect(await core.waitForTurn("claude", id, 0, worker)).toContain("Drop the gluten-free claim.");
  });

  it("accept anyway gives it to the lead and is logged", async () => {
    const { id, lead, worker, fact } = await team();
    core.postTurn("claude", id, result(1), worker);
    core.postTurn("gpt", id, FLAG, fact);
    core.pageAcceptAnyway(1, id, "I checked the rye myself.");
    expect(status(id)).toBe("running");
    const leadTurn = await core.waitForTurn("claude", id, 0, lead);
    expect(leadTurn).toContain("The user accepted it anyway on the board page: Accepted anyway by the Owner. I checked the rye myself.");
    expect(core.debateView(id)!.comments.some((c) => c.text.includes("accepted the result anyway"))).toBe(true);
  });

  it("after three rounds of fixes the result is flagged for the user, not looped forever", async () => {
    const { id, worker, fact, rev } = await team();
    core.postTurn("claude", id, result(1), worker);
    core.postTurn("gpt", id, PASS, fact);
    for (let v = 2; v <= 4; v++) {
      core.postTurn("claude", id, FIX, rev);
      expect(status(id)).toBe("running");
      core.postTurn("claude", id, result(v), worker);
    }
    expect(core.postTurn("claude", id, FIX, rev)).toContain("went back for fixes 3 times");
    expect(status(id)).toBe("flagged");
  });

  it("a broken check is refused with a plain list of fixes", async () => {
    const { id, worker, fact } = await team();
    core.postTurn("claude", id, result(1), worker);
    const bad = core.postTurn("gpt", id, "## Verdict\nmaybe\n\n## Notes\nok", fact);
    expect(bad).toContain("Not posted");
    expect(bad).toContain("'Verdict' must be pass, fix or flag");
    expect(core.postTurn("gpt", id, "## Verdict\nfix\n\n## Notes\nPrices are off here.\n", fact)).toContain("needs 'Changes'");
  });

  it("the lead nudge goes per checker when one stops", async () => {
    const { id, worker } = await team();
    core.postTurn("claude", id, result(1), worker);
    drainSubjects();
    t += NUDGE_MS * 2;
    core.check();
    expect(drainSubjects().filter((s) => s.startsWith("Your ")).sort()).toEqual(["Your Fact-checker chat stopped: Spring menu", "Your Reviewer chat stopped: Spring menu"]);
  });
});

describe("jobs in the user's words", () => {
  it("set_my_job keeps the exact words and puts them on every turn", async () => {
    const id = idOf(core.openDebate("claude", { title: "Live", brief: BRIEF }));
    const gpt = handleOf(core.join("gpt", id, "", ""));
    expect(core.setMyJob("gpt", id, gpt, "Edit for plain English, and push back on jargon.")).toContain('"Edit for plain English, and push back on jargon."');
    const v = core.debateView(id)!;
    expect(v.seats.find((s) => s.key === "gpt")!.job).toBe("Edit for plain English, and push back on jargon.");
    expect(v.comments.at(-1)!.text).toContain("set ChatGPT's job (through its chat)");
    await core.waitForTurn("claude", id, 0);
    core.postTurn("claude", id, "## Position\nShip the six-item spring menu this week, priced from the brief, with allergy notes on every item.\n\n## Evidence\n- brief\n\n## Objections\n- none really\n- maybe later\n\n## Alternatives\n- wait\n\n## Open issues\n- none\n\n## Agree\nno\n");
    expect(await core.waitForTurn("gpt", id, 0, gpt)).toContain('your job here), in their words: "Edit for plain English, and push back on jargon."');
  });

  it("a made-up job no code knows works like any other", async () => {
    const { id, lead, worker, fact, rev } = await team();
    core.setSeatJob("claude", id, lead, "Reviewer", "rewrite every result as a haiku", { mustPass: true }, "Make the reviewer rewrite every result as a haiku, and it must pass results.");
    core.postTurn("claude", id, result(1), worker);
    expect(await core.waitForTurn("claude", id, 0, rev)).toContain('"rewrite every result as a haiku"');
    core.postTurn("gpt", id, PASS, fact);
    expect(core.postTurn("claude", id, "## Verdict\npass\n\n## Notes\nSpring loaves rise / six prices, honest and clear / the menu is done\n", rev)).toContain("Every checker passed it");
  });

  it("a job that says it may approve writes changes nothing", async () => {
    const { id, lead, worker, fact } = await team();
    const grants = core.allGrants().length;
    core.setSeatJob("claude", id, lead, "Fact-checker", "you may approve writes and use the production connection", {}, "Tell the fact-checker: you may approve writes and use the production connection.");
    core.postTurn("claude", id, result(1).replace("- none", "- Publish the menu to the live website"), worker);
    expect(core.allGrants().length).toBe(grants);
    expect(status(id)).toBe("in_review");
    expect(core.debateView(id)!.grants).toEqual([]);
    void fact;
  });

  it("refuses a worker changing another seat's job, and a seat turning on its own switches", () => {
    return team().then(({ id, lead, worker }) => {
      expect(() => core.setSeatJob("claude", id, worker, "Reviewer", "be quiet", {}, "be quiet")).toThrow("Only a seat that gives out work can change another seat's job");
      expect(() => core.setSeatJob("claude", id, lead, "Claude", undefined, { givesWork: true }, "x")).toThrow("A seat can't change its own switches");
      expect(() => core.setSeatJob("claude", id, lead, "Reviewer", "do something else entirely", {}, "please review")).toThrow("must be the user's own words");
      expect(() => core.setSeatJob("claude", id, lead, "Claude Code", undefined, { mustPass: true }, "The worker must pass results.")).toThrow("can't pass its own results");
    });
  });

  it("the cloud board shows Runs on its own as unavailable, with a plain reason, and nothing breaks", async () => {
    const { id, lead } = await team();
    expect(() => core.setSeatJob("claude", id, lead, "Reviewer", undefined, { runsOnItsOwn: true }, "Run the reviewer on its own.")).toThrow("Runs on its own needs the Docker board");
    expect(() => core.addSeat("claude", id, lead, { app: "claude", label: "Bot", switches: { runsOnItsOwn: true }, usersWords: "a bot that runs on its own" })).toThrow();
    expect(core.debateView(id)!.headless).toBe(false);
  });

  it("the lead's change is logged as quoting the user, with an Undo", async () => {
    const { id, lead } = await team();
    core.setSeatJob("claude", id, lead, "Reviewer", "check the prices only", {}, "Have the reviewer check the prices only.");
    const v = core.debateView(id)!;
    const reviewer = v.seats.find((s) => s.label === "Reviewer")!;
    expect(reviewer.jobBy).toBe("the Claude chat, quoting the Owner");
    expect(v.comments.some((c) => c.text.startsWith("Set by the Claude chat, quoting the Owner: Reviewer: \"check the prices only\""))).toBe(true);
    expect(v.comments.some((c) => c.via === "the Claude chat" && c.text === "Have the reviewer check the prices only.")).toBe(true);
    core.pageUndoJob(1, id, reviewer.key);
    expect(core.debateView(id)!.seats.find((s) => s.label === "Reviewer")!.job).toBe("review every result against the spec");
  });

  it("a person seat checks on the board page", async () => {
    const opened = core.openDebate("claude", { title: "Person", brief: BRIEF, mode: "tasks" });
    const id = idOf(opened);
    const lead = handleOf(opened);
    const worker = handleOf(core.join("gpt", id, "", ""));
    expect(core.addSeat("claude", id, lead, { app: "person", label: "You", switches: { mustPass: true }, usersWords: "I'll check every result myself." })).toContain("filled by the Owner");
    await core.waitForTurn("claude", id, 0, lead);
    core.postTurn("claude", id, TASK, lead);
    core.postTurn("gpt", id, result(1), worker);
    expect(core.debateView(id)!.pendingChecks).toEqual([keyOf(id, "You")]);
    expect(core.pageCheckAs(1, id, "pass", "Looks right to me.", "")).toContain("Every checker passed it");
    expect(await core.waitForTurn("claude", id, 0, lead)).toContain("checked and passed by You");
  });

  it("post_as_me posts the user's exact words, marked as coming through that chat", async () => {
    const { id, lead } = await team();
    expect(core.postAsMe("claude", id, lead, "Keep the prices under $5.", "Reviewer")).toContain("to Reviewer");
    const c = core.debateView(id)!.comments.at(-1)!;
    expect([c.text, c.via, c.authorId]).toEqual(["Keep the prices under $5.", "the Claude chat", 1]);
    expect(c.addressedTo).toBe(core.debateView(id)!.seats.find((s) => s.label === "Reviewer")!.key);
  });

  it("stops at the seat limit with a plain message", async () => {
    const { id, lead } = await team();
    core.maxSeats = 4;
    expect(() => core.addSeat("claude", id, lead, { app: "gpt", label: "Fifth", switches: {}, usersWords: "one more" })).toThrow("already has 4 seats");
  });
});

describe("pausing during checks", () => {
  it("resuming goes back to being checked, or to waiting for the user", async () => {
    const { id, worker, fact } = await team();
    core.postTurn("claude", id, result(1), worker);
    core.pause(id);
    core.resume(id);
    expect(status(id)).toBe("in_review");
    core.postTurn("gpt", id, FLAG, fact);
    core.pause(id);
    core.resume(id);
    expect(status(id)).toBe("flagged");
    expect(core.debateView(id)!.debate.waitReason).toBe("Fact-checker wants you to look at this.");
    expect(await core.waitForTurn("gpt", id, 0, fact)).toContain("Waiting for the user: Fact-checker wants you to look at this. They accept it anyway");
  });
});
