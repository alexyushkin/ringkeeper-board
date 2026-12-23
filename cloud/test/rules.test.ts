// The debate rules: turn order, stop rules, brief checks and turn parsing (ported from the Python tests).
import { describe, expect, it } from "vitest";
import {
  BoardError, FormatError, agreed, briefFrom, briefProblems, converged, nextStep, outcomeLine, parseConclusion,
  parseSignoff, parseTurn, stopReason, validateBrief, checkReplies, mustAnswer, repliesIn, visibleTo,
} from "../src/rules";
import { readTags } from "../src/direct";
import type { App, DebateInfo, Kind, Status, Step, Turn } from "../src/rules";

function debate(origin: App = "claude", rounds = 3, status: Status = "running", hours: number | null = null, createdAt = 0): DebateInfo {
  return { status, origin, createdAt, settings: { maxRounds: rounds, timeLimitHours: hours, restartAtTurn: 0, restartedAt: null } };
}

let nextId = 1;
function turn(author: App, round: number, role: string, agree = false, issues: string[] = ["x"], kind: Kind = "turn", sections: Record<string, string> = {}): Turn {
  return { id: nextId++, round, author, role, kind, content: "c", agree, openIssues: issues, sections, startedAt: 0, finishedAt: 0 };
}

function play(d: DebateInfo, ts: Turn[]): Step {
  const st = nextStep(d, ts, 0)!;
  ts.push(turn(st.author, st.round, st.role, false, ["x"], st.kind));
  return st;
}

describe("turn order and stop rules", () => {
  it("the origin proposes first and roles swap each round", () => {
    const d = debate("gpt");
    const ts: Turn[] = [];
    const order = [0, 1, 2, 3].map(() => play(d, ts));
    expect(order).toEqual([
      { kind: "turn", author: "gpt", round: 1, role: "proposer" },
      { kind: "turn", author: "claude", round: 1, role: "critic" },
      { kind: "turn", author: "claude", round: 2, role: "proposer" },
      { kind: "turn", author: "gpt", round: 2, role: "critic" },
    ]);
  });

  it("stops only when both sides agree with no open issues in consecutive turns", () => {
    const ts = [turn("claude", 1, "proposer", true, []), turn("gpt", 1, "critic", true, ["y"])];
    expect(converged(ts)).toBe(false);
    ts.push(turn("gpt", 2, "proposer", true, []));
    expect(converged(ts)).toBe(false); // the same side twice in a row: the new proposal isn't reviewed yet
    ts.push(turn("claude", 2, "critic", true, []));
    expect(converged(ts)).toBe(true);
    expect(nextStep(debate(), ts, 0)).toEqual({ kind: "conclusion", author: "gpt", round: 2, role: "writer" });
    expect(stopReason(debate(), ts, 0)).toBe("both sides agreed with no open issues");
  });

  it("one side agreeing does not stop it", () => {
    const ts = [turn("claude", 1, "proposer", true, []), turn("gpt", 1, "critic", false, [])];
    expect(nextStep(debate(), ts, 0)?.kind).toBe("turn");
  });

  it("the round limit forces the conclusion", () => {
    const d = debate("claude", 2);
    const ts: Turn[] = [];
    for (let i = 0; i < 4; i++) play(d, ts);
    expect(nextStep(d, ts, 0)).toMatchObject({ kind: "conclusion", author: "gpt" });
    expect(stopReason(d, ts, 0)).toBe("the 2-round limit was reached");
  });

  it("a round boundary never stops the debate", () => {
    const ts = [turn("claude", 1, "proposer", true, []), turn("gpt", 1, "critic", true, []), turn("gpt", 2, "proposer", true, [])];
    expect(converged(ts.slice(0, 2))).toBe(true);
    expect(converged(ts)).toBe(false);
    expect(nextStep(debate(), ts, 0)).toEqual({ kind: "turn", author: "claude", round: 2, role: "critic" });
  });

  it("the other side signs off, then nothing is left", () => {
    const ts = [turn("claude", 1, "proposer"), turn("gpt", 1, "critic"), turn("claude", 1, "writer", false, [], "conclusion")];
    expect(nextStep(debate(), ts, 0)).toEqual({ kind: "signoff", author: "gpt", round: 1, role: "reviewer" });
    ts.push(turn("gpt", 1, "reviewer", false, [], "signoff"));
    expect(nextStep(debate(), ts, 0)).toBeNull();
  });

  it("finalizing goes to the conclusion; ended debates have no next step", () => {
    const ts = [turn("claude", 1, "proposer")];
    expect(nextStep(debate("claude", 3, "finalizing"), ts, 0)).toEqual({ kind: "conclusion", author: "gpt", round: 1, role: "writer" });
    for (const status of ["done", "failed"] as Status[]) expect(nextStep(debate("claude", 3, status), ts, 0)).toBeNull();
  });

  it("the time limit moves to the conclusion after the current turn, never before the first", () => {
    const d = debate("claude", 4, "running", 2, 1000);
    const ts = [turn("claude", 1, "proposer"), turn("gpt", 1, "critic")];
    const before = 1000 + 2 * 3600_000 - 1;
    const after = 1000 + 2 * 3600_000;
    expect(nextStep(d, ts, before)).toEqual({ kind: "turn", author: "gpt", round: 2, role: "proposer" });
    expect(nextStep(d, ts, after)).toEqual({ kind: "conclusion", author: "claude", round: 1, role: "writer" });
    expect(stopReason(d, ts, after)).toBe("the 2-hour time limit was reached");
    expect(nextStep(debate("claude", 3, "running", 1, 0), [], 10 * 3600_000)).toEqual({ kind: "turn", author: "claude", round: 1, role: "proposer" });
  });

  it("after an extension only later turns decide, but the round count continues", () => {
    const d = debate("claude", 1);
    const ts = [turn("claude", 1, "proposer", true, []), turn("gpt", 1, "critic", true, []),
      turn("claude", 1, "writer", false, [], "conclusion"), turn("gpt", 1, "reviewer", false, [], "signoff")];
    d.settings = { maxRounds: 2, timeLimitHours: null, restartAtTurn: 4, restartedAt: 0 };
    expect(nextStep(d, ts, 0)).toEqual({ kind: "turn", author: "gpt", round: 2, role: "proposer" });
  });
});

const TURN = `## Position
Option B is the better choice for this team right now.

## Evidence
- Pricing page, checked today.

## Objections
- It needs a phone number port, which takes a week.
- Spanish support costs extra.

## Alternatives
- Option A, if budget grows.

## Open issues
- Who answers emergencies after midnight?

## Agree
no
`;

describe("turn parsing", () => {
  it("reads a valid turn", () => {
    const p = parseTurn(TURN, "critic");
    expect(p.agree).toBe(false);
    expect(p.openIssues).toEqual(["Who answers emergencies after midnight?"]);
    expect(Object.keys(p.sections)).toEqual(expect.arrayContaining(["Position", "Evidence", "Objections", "Alternatives", "Open issues", "Agree"]));
  });

  it("accepts a fenced answer and bold headings", () => {
    expect(parseTurn("```markdown\n" + TURN.replace("## Agree", "## **Agree**") + "```", "proposer").agree).toBe(false);
  });

  it("empty or 'none' open issues mean no issues", () => {
    for (const body of ["", "none", "- none", "None."]) {
      const p = parseTurn(TURN.replace("- Who answers emergencies after midnight?", body).replace("\nno\n", "\nyes\n"), "critic");
      expect(p.openIssues).toEqual([]);
      expect(p.agree).toBe(true);
    }
  });

  it("reports missing sections and a bad Agree", () => {
    try {
      parseTurn("## Position\nSomething long enough to count.\n\n## Agree\nmaybe\n", "proposer");
      throw new Error("should have failed");
    } catch (e) {
      expect(e).toBeInstanceOf(FormatError);
      const problems = (e as FormatError).problems.join(" ");
      expect(problems).toContain("'Evidence' section is missing");
      expect(problems).toContain("'Agree' section must be just 'yes' or 'no'");
    }
  });

  it("'Looks good' is not a turn", () => {
    expect(() => parseTurn("Looks good to me.", "critic")).toThrow(FormatError);
  });

  it("the critic needs two concrete points; the proposer has no minimum", () => {
    const one = TURN.replace("- Spanish support costs extra.\n", "").replace("- Option A, if budget grows.", "- none");
    expect(() => parseTurn(one, "critic")).toThrow(/at least 2/);
    expect(parseTurn(one, "proposer").agree).toBe(false);
  });

  it("open issues must be a list", () => {
    expect(() => parseTurn(TURN.replace("- Who answers emergencies after midnight?", "Who answers emergencies?"), "critic")).toThrow(FormatError);
  });

  it("reads conclusions and sign-offs", () => {
    const c = parseConclusion("## Decision\nPick option B and review in a month.\n\n## Reasoning\nx\n\n## Tradeoffs\nx\n\n## Unresolved disagreements\nnone\n\n## Next steps\n- go\n");
    expect(c.sections.Decision.startsWith("Pick")).toBe(true);
    expect(parseSignoff("## Verdict\nSign-off\n\n## Notes\nok\n").verdict).toBe("sign-off");
    expect(parseSignoff("## Verdict\ndissent\n\n## Notes\nno\n").verdict).toBe("dissent");
    expect(() => parseSignoff("## Verdict\nmaybe\n\n## Notes\n")).toThrow(FormatError);
  });
});

describe("outcome", () => {
  const conclusion = (left: string) => turn("claude", 2, "writer", false, [], "conclusion", { "Unresolved disagreements": left });
  const signoff = (verdict: string, notes = "fine") => turn("gpt", 2, "reviewer", false, [], "signoff", { Verdict: verdict, Notes: notes });

  it("agreed only when signed off with nothing unresolved", () => {
    expect(agreed(conclusion("none"), signoff("sign-off"))).toBe(true);
    expect(agreed(conclusion("Pricing for Spanish support."), signoff("sign-off"))).toBe(false);
    expect(agreed(conclusion("none"), signoff("dissent"))).toBe(false);
  });

  it("a dissent can't be mistaken for agreement", () => {
    expect(outcomeLine([conclusion("none"), signoff("dissent", "The budget is wrong.")])).toMatch(/^OUTCOME: NOT FULLY AGREED\. ChatGPT DISSENTED/);
    expect(outcomeLine([conclusion("none"), signoff("sign-off")])).toBe("OUTCOME: AGREED. ChatGPT signed off on Claude's conclusion.");
    expect(outcomeLine([conclusion("Who pays for it."), signoff("sign-off")])).toMatch(/unresolved points: Who pays for it\./);
  });
});

describe("brief", () => {
  const good = {
    summary: "A garage door company wants more calls from its website. It gets 40 visits a day and 2 calls a week.",
    goal: "Pick one change to test first and say why.",
    decisions_so_far: ["none yet"],
    open_questions: ["Which change brings the most calls for the least work?"],
    constraints: ["Budget under $500"],
  };

  it("a full brief passes", () => {
    expect(briefProblems(briefFrom(good))).toEqual([]);
  });

  it("a thin brief lists every fix in plain words", () => {
    try {
      validateBrief(briefFrom({ summary: "Too short.", goal: "x" }));
      throw new Error("should have failed");
    } catch (e) {
      expect(e).toBeInstanceOf(BoardError);
      const text = (e as Error).message;
      expect(text).toContain("summary is too short");
      expect(text).toContain("goal is too vague");
      expect(text).toContain("open questions are missing");
      expect(text).toContain("decisions so far are missing");
      expect(text).toContain("constraints are missing");
    }
  });

  it("'none' is not an open question, and lists may come as text with other names", () => {
    expect(briefProblems(briefFrom({ ...good, open_questions: ["none"] }))).toEqual(["open questions are missing: list at least one question the debate should answer."]);
    const b = briefFrom({ background: good.summary, objective: good.goal, decisions: "none yet", questions: "- One?\n- Two?", limits: "none" });
    expect(b.open_questions).toEqual(["One?", "Two?"]);
    expect(briefProblems(b)).toEqual([]);
  });
});

describe("team comments", () => {
  const people = [{ userId: 2, name: "Dana Lee" }, { userId: 3, name: "Erin" }, { userId: 4, name: "Dan Ito" }];
  const sides = [{ key: "claude", label: "Claude" }, { key: "gpt", label: "ChatGPT" }];
  it("tags pick the side and the people, like the Python board", () => {
    expect(readTags("@gpt budget is $2k", people, sides)).toEqual({ to: "gpt", mentions: [], problem: "" });
    expect(readTags("@chatgpt and @erin, look", people, sides)).toEqual({ to: "gpt", mentions: [3], problem: "" });
    expect(readTags("@claude @gpt both of you", people, sides)).toEqual({ to: "both", mentions: [], problem: "" });
    expect(readTags("@bots and @danalee", people, sides)).toEqual({ to: "both", mentions: [2], problem: "" });
    expect(readTags("mail me at dana@example.com", people, sides)).toEqual({ to: "both", mentions: [], problem: "" });
    expect(readTags("@dan", people, sides)).toEqual({ to: "both", mentions: [4], problem: "" });
  });

  it("reads one reply line per comment and names what's missing", () => {
    const text = "## Position\nxx\n\n## Replies to comments\n- c12: we use the 2k budget now\n- **c13** \u2014 ok fine\n- c14: none";
    expect([...repliesIn(text)].sort()).toEqual([12, 13]);
    const c = (id: number, to: "claude" | "gpt" | "both") => ({ id, text: "x", createdAt: 0, authorId: 2, author: "Dana", authorRole: "Commenter", addressedTo: to,
      readBy: { claude: null, gpt: null }, answeredTurn: null, shown: { claude: null, gpt: null } });
    expect(checkReplies(text, [c(12, "gpt"), c(14, "gpt")])[0]).toContain("missing: c14 (from Dana)");
    // The worker in a task session sees only what is addressed to it; the lead sees everything.
    const d = { mode: "tasks" as const, origin: "gpt" as const };
    const cs = [c(1, "gpt"), c(2, "claude"), c(3, "both")];
    expect(visibleTo(d, "claude", cs).map((x) => x.id)).toEqual([2, 3]);
    expect(mustAnswer(d, "gpt", cs).map((x) => x.id)).toEqual([1, 3]);
    // Held for a seat: not shown and not to be answered there, until someone sends it on. The lead is no exception.
    const held = cs.map((x) => ({ ...x, held: { gpt: 5 } }));
    expect(visibleTo(d, "gpt", held)).toEqual([]);
    expect(mustAnswer(d, "claude", held).map((x) => x.id)).toEqual([2, 3]);
    expect(mustAnswer(d, "gpt", held.map((x) => ({ ...x, sentOn: { gpt: { by: 1, name: "Alexey", at: 6 } } }))).map((x) => x.id)).toEqual([1, 3]);
  });
});
