// Grok as a third app: it holds a seat like Claude and ChatGPT do, in debates with either and in task sessions with
// both. Fake chats only.
import { DatabaseSync } from "node:sqlite";
import { beforeEach, describe, expect, it } from "vitest";
import { BoardCore } from "../src/core";
import type { Sql } from "../src/core";
import { appKey, appOf, commentLabel, other } from "../src/rules";
import { contextsPage, listPage, seatsPanel } from "../src/web";

const BRIEF = {
  summary: "A made-up bakery, Harbor Bakery, wants a spring menu page with prices and allergy notes for its website.",
  goal: "Pick what goes on the page first and say why.",
  decisions_so_far: ["none yet"],
  open_questions: ["Which items go on it?"],
  constraints: ["No claims that can't be checked"],
};
const TURN = `## Position
Start with the six best sellers, each with a price and an allergy note.

## Evidence
- The brief asks for prices and allergy notes.

## Objections
- Six items may look thin next to a full menu.
- Prices change in spring, so the page needs an owner.

## Alternatives
- Show the full menu as a file.

## Open issues

## Agree
yes
`;
const CONCLUSION = "## Decision\nSix best sellers with prices and allergy notes.\n\n## Reasoning\nQuick to check.\n\n## Tradeoffs\nThe full menu waits.\n\n## Unresolved disagreements\nnone\n\n## Next steps\n- Write the page.\n";
const TASK = "## Task\nWrite the spring menu page with six priced items and allergy notes.\n\n## Acceptance criteria\n- six items, each priced\n";
const RESULT = "## Result\nSix items with prices and allergy notes.\n\n## Needs approval\n- none\n";
const PASS = "## Verdict\npass\n\n## Notes\nEvery price matches the brief.\n";

let t = 1_000_000;
let core: BoardCore;
beforeEach(() => {
  t = 1_000_000;
  const db = new DatabaseSync(":memory:");
  const sql: Sql = (q, ...args) => db.prepare(q).all(...(args as never[])) as Record<string, never>[];
  core = new BoardCore(sql, () => t);
  core.useBase("https://board.example.test");
});
const idOf = (text: string) => text.match(/(?:Live debate|Task session) (d[0-9a-f]{8})/)![1];
const handleOf = (text: string) => text.match(/handle for d[0-9a-f]{8}: (h-[0-9a-f]+)/)![1];
const seats = (id: string) => core.debateView(id)!.seats.map((s) => [s.key, s.app, s.label]);

describe("which app is calling", () => {
  it("knows Grok by the name it signs in with, and still knows Claude and ChatGPT", () => {
    expect(appOf({ app: "Grok", clientId: "Zx81kQ" })).toBe("grok");
    expect(appOf({ app: "xAI" })).toBe("grok");
    expect(appOf({ app: "Claude", clientId: "https://claude.ai/oauth/x" })).toBe("claude");
    expect(appOf({ app: "ChatGPT" })).toBe("gpt");
  });

  it("an app it doesn't know gets no seat, even when its name only contains the letters", () => {
    for (const app of ["an app", "Cursor", "Maxairline", "Grokking Notes", ""]) expect(appOf({ app })).toBeNull();
    expect(appOf(undefined)).toBeNull();
  });

  it("the other app, when nobody names one: Claude and ChatGPT pick each other, Grok picks Claude", () => {
    expect([other("claude"), other("gpt"), other("grok")]).toEqual(["gpt", "claude", "claude"]);
    expect([appKey("claude"), appKey("chatgpt"), appKey("grok"), appKey("other"), appKey()]).toEqual(["claude", "gpt", "grok", undefined, undefined]);
  });
});

describe("debates with Grok", () => {
  it.each([["claude", "Claude"], ["gpt", "ChatGPT"]] as const)("%s opens one with Grok, and they agree on a conclusion", async (app, name) => {
    const opened = core.openDebate(app, { title: "Menu", brief: BRIEF, maxRounds: 1, otherApp: "grok" });
    expect(opened).toContain(`open your Grok chat, the one whose context should be used`);
    const id = idOf(opened);
    const mine = handleOf(opened);
    expect(seats(id)).toEqual([[app, app, name], ["grok", "grok", "Grok"]]);
    const joined = core.join("grok", "", "", "Menu ideas");
    expect(joined).toContain(`holds the Grok side of live debate ${id}`);
    expect(joined).not.toContain("one in ChatGPT");
    const grok = handleOf(joined);
    expect(await core.waitForTurn("grok", id, 0, grok)).toContain(`Still your ${name} chat's turn`);
    core.postTurn(app, id, TURN, mine);
    expect(await core.waitForTurn("grok", id, 0, grok)).toContain("It is your turn: round 1");
    expect(core.postTurn("grok", id, TURN, grok)).toContain("both sides agreed");
    core.postTurn(app, id, CONCLUSION, mine);
    expect(core.postTurn("grok", id, "## Verdict\nsign-off\n\n## Notes\nAgreed.\n", grok)).toContain("OUTCOME: AGREED. Grok signed off");
    expect(core.debateView(id)!.debate.status).toBe("done");
  });

  it("Grok opens one, and the other side is Claude unless it names ChatGPT", () => {
    expect(seats(idOf(core.openDebate("grok", { title: "A", brief: BRIEF })))).toEqual([["grok", "grok", "Grok"], ["claude", "claude", "Claude"]]);
    expect(seats(idOf(core.openDebate("grok", { title: "B", brief: BRIEF, otherApp: "gpt" })))).toEqual([["grok", "grok", "Grok"], ["gpt", "gpt", "ChatGPT"]]);
  });

  it("two Grok chats can debate each other", () => {
    const id = idOf(core.openDebate("grok", { title: "Same app", brief: BRIEF, otherApp: "grok" }));
    expect(seats(id)).toEqual([["grok", "grok", "Grok"], ["s2", "grok", "Grok (second chat)"]]);
    expect(core.join("grok", id, "", "")).toContain("holds the Grok (second chat) side");
  });

  it("Grok can't take a seat that is for another app, nor post with another seat's handle", () => {
    const opened = core.openDebate("claude", { title: "Two", brief: BRIEF });
    const id = idOf(opened);
    expect(() => core.join("grok", id, "", "")).toThrow("is waiting for a Grok chat");
    expect(() => core.join("grok", id, "", "", "", "ChatGPT")).toThrow('The seat "ChatGPT" is for a ChatGPT chat');
    expect(() => core.postTurn("grok", id, TURN, handleOf(opened))).toThrow("not this Grok chat");
    expect(() => core.postTurn("grok", id, TURN)).toThrow("hasn't joined");
  });

  it("a second Claude chat that tries to join is told to join from Grok", () => {
    const id = idOf(core.openDebate("claude", { title: "Two", brief: BRIEF, otherApp: "grok" }));
    expect(() => core.join("claude", id, "", "")).toThrow("Join from Grok instead");
  });
});

describe("task sessions with all three apps", () => {
  const session = () => {
    const opened = core.openDebate("claude", { title: "Spring menu", brief: BRIEF, mode: "tasks", otherApp: "gpt" });
    const id = idOf(opened);
    const lead = handleOf(opened);
    core.addSeat("claude", id, lead, { app: "grok", label: "Fact-checker", job: "fact-check every claim", switches: { mustPass: true },
      usersWords: "Bring in Grok as the fact-checker: fact-check every claim, and it must pass every result." });
    return { id, lead, worker: handleOf(core.join("gpt", id, "", "")), check: handleOf(core.join("grok", id, "", "", "", "Fact-checker")) };
  };

  it("Claude leads, ChatGPT works, and the result reaches Claude only once Grok passed that version", async () => {
    const { id, lead, worker, check } = session();
    core.postTurn("claude", id, TASK, lead);
    expect(core.postTurn("gpt", id, RESULT, worker)).toContain("Fact-checker must pass it before the lead sees it");
    expect(await core.waitForTurn("claude", id, 0, lead)).not.toContain("result for task 1");
    const asked = await core.waitForTurn("grok", id, 0, check);
    expect(asked).toContain("fact-check every claim");
    const line = asked.match(/## Checked\nv\d+-[0-9a-f]{12}/)![0];
    expect(core.postTurn("grok", id, `${line}\n\n${PASS}`, check)).not.toContain("Not posted");
    expect(await core.waitForTurn("claude", id, 0, lead)).toContain("result for task 1");
  });

  it("Grok can do the work", async () => {
    const opened = core.openDebate("claude", { title: "Spring menu", brief: BRIEF, mode: "tasks", otherApp: "grok" });
    const id = idOf(opened);
    const grok = handleOf(core.join("grok", id, "", ""));
    core.postTurn("claude", id, TASK, handleOf(opened));
    expect(await core.waitForTurn("grok", id, 0, grok)).toContain("Task 1 from the Claude chat");
    expect(core.postTurn("grok", id, RESULT, grok)).not.toContain("Not posted");
    expect(await core.waitForTurn("claude", id, 0, handleOf(opened))).toContain("The Grok chat's result for task 1");
  });

  it("the worker program can't take a Grok seat", async () => {
    const { id } = session();
    const key = core.debateView(id)!.seats.find((s) => s.label === "Fact-checker")!.key;
    await expect(core.makeWorkerKey(1, id, key)).rejects.toThrow("can only take a Claude seat");
  });

  it("in a project, another Grok chat can't sit down in a checker's seat that is taken", () => {
    const { id } = session();
    const project = core.pageAddProject(1, "Harbor site", null);
    core.pageSetProject(1, id, project);
    expect(() => core.join("grok", id, "", "", "", "Fact-checker")).toThrow('"Fact-checker" is taken');
  });

  it("the Owner adds a Grok seat on the page, and @grok reaches it", () => {
    const id = idOf(core.openDebate("claude", { title: "Menu", brief: BRIEF, mode: "tasks" }));
    core.pageAddSeat(1, id, "grok", "Grok", "check the prices", {});
    expect(seats(id)[2]).toEqual(["grok", "grok", "Grok"]);
    core.addComment(id, "@grok check the scone price", 1);
    expect(core.debateView(id)!.comments.at(-1)!.addressedTo).toBe("grok");
    expect(commentLabel(core.debateView(id)!.comments.at(-1)!)).toContain("to Grok");
    expect(() => core.pageAddSeat(1, id, "gemini", "Other", "", {})).toThrow("Pick who holds the seat");
  });
});

describe("around the seat", () => {
  it("a Grok chat's saved context says where it came from, and which apps can read it", () => {
    const ctx = { name: "Menu ideas", summary: "The made-up spring menu for Harbor Bakery: six best sellers, prices from the brief, allergy notes on each." };
    expect(core.saveContext("grok", ctx)).toMatch(/\(from Grok\)[\s\S]*any chat in Claude or ChatGPT/);
    expect(core.saveContext("claude", ctx)).toContain("any chat in ChatGPT or Grok");
    expect(core.listContexts("menu", "grok")).toContain("1 saved context(s)");
  });

  it("an agent key can't play the Grok side", async () => {
    await expect(core.makeAgentKey("OpenClaw", "grok")).rejects.toThrow("Claude or ChatGPT");
  });

  it("the pages name Grok", async () => {
    const id = idOf(core.openDebate("claude", { title: "Menu", brief: BRIEF, mode: "tasks", otherApp: "grok", otherLabel: "Menu checker" }));
    const panel = seatsPanel(core.debateView(id, 1)!);
    expect(panel).toContain("Grok chat, does the work");
    core.saveContext("grok", { name: "Menu ideas", summary: "The made-up spring menu for Harbor Bakery: six best sellers, prices from the brief, allergy notes on each." });
    expect(await contextsPage(core.contextsView()).text()).toContain("From Grok");
    const list = await listPage("https://board.example.test", [], "topic").text();
    expect(list).toContain("Grok: on grok.com/connectors");
    expect(list).toContain("Anthropic, OpenAI or xAI");
  });
});
