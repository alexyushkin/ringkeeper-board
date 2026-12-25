// Rounds: when every task is finished, the lead tests the real product and gives out what failed as the next round's
// tasks. The session ends when nothing fails. After the last round the user allowed, the board asks them: one more round,
// or finish. Only the user changes the number, on the board page. Pure functions with no storage.
//
// A test is a post of the lead like any other, and each task knows its round, so where a session stands is worked out from
// those. Sessions opened before this change have no number of rounds and end with their last task, as before.
import { FormatError, bullets, splitSections } from "./rules";
import type { Parsed, Turn } from "./rules";
import { cut, isOpen, parsePlan } from "./tasks";
import type { Plan, PlanFor, Task } from "./tasks";

export const ROUNDS_DEFAULT = 3;
export const ROUNDS_MOST = 10;

/** What the lead found when it tested a round. */
export type Test = { turnId: number; round: number; tested: string; failed: string[]; notTested: string[] };
/** work: tasks go on (or the first are to be given out). test: the lead tests the round. more: the user allowed another
 * round after a failed test, and the lead gives out its tasks. ask: the user decides, one more round or finish.
 * passed: nothing failed, so the session is over. */
export type Phase = { step: "work" | "test" | "more" | "ask" | "passed"; round: number };

export function lastTest(turns: Turn[]): Test | null {
  const t = [...turns].reverse().find((x) => x.kind === "test");
  return t ? { turnId: t.id, round: t.round, tested: t.sections.Tested ?? "", failed: t.openIssues, notTested: items(t.sections["Not tested"] ?? "") } : null;
}

export const roundOf = (all: Task[]) => Math.max(1, ...all.map((t) => t.round));
/** Whether something came out that can be tested: a session whose every task was given up just ends. */
export const canTest = (all: Task[]) => all.some((t) => t.outcome === "accepted" || t.outcome === "not_done");
/** The most tasks there may be by the end of a round: so many a round, and never more than a session can have. */
export const mostTasks = (all: Task[], round: number, perRound: number, cap: number) => Math.min(cap, all.filter((t) => t.round < round).length + perRound);

export function phase(all: Task[], test: Test | null, rounds: number, cap: number): Phase {
  const round = roundOf(all);
  if (!all.length || all.some(isOpen)) return { step: "work", round };
  if (!test || test.round < round) return { step: "test", round };
  if (!test.failed.length) return { step: "passed", round };
  return { step: round < rounds && all.length < cap ? "more" : "ask", round };
}

export const things = (n: number) => (n === 1 ? "1 thing" : `${n} things`);

// --- what the lead writes ----------------------------------------------------------------------------

const TEST_SECTIONS = ["Tested", "Failed", "Not tested"];
/** Only a plain "none" counts as nothing: "nothing loads" and "none of the links work" are failures. */
const NOTHING = /^[^\p{L}\p{N}]*$|^[^\p{L}\p{N}]*(?:none|n\/a|nothing|no failures?|nothing failed)\s*(?:$|[,.;:()–—-])/iu;

export const TEST_FORMAT = `## Tested
- (what you tried on the real product, and what you saw)

## Failed
- (what doesn't work or is missing, one line each; only "none" when everything works)

## Not tested
- (what you couldn't try, and why; only "none" when you tried it all)
`;

/** The points of a section: its bullets, or its lines when it has none. */
function items(text: string): string[] {
  const list = bullets(text);
  return (list.length ? list : text.split(/\n+/).map((x) => x.replace(/^\s*[-*+]\s*/, "").trim())).filter((x) => !NOTHING.test(x));
}

/** Whether the lead's post is a test of a round. */
export function isTest(text: string): boolean {
  const s = splitSections(text, ["Tested", "Failed", "Verdict"]);
  return "Tested" in s && "Failed" in s && !("Verdict" in s);
}

/** Reads a test and the tasks for what failed. `last`: the user allows no further round, so it gives out none. */
export function parseTest(text: string, f: PlanFor, last: boolean): Parsed & { plan: Plan } {
  const [head, rest] = cut(text);
  const sections = splitSections(head, TEST_SECTIONS);
  const problems: string[] = [];
  let plan: Plan = { tasks: [], drop: [], start: [] };
  const failed = items(sections.Failed ?? "");
  if (!items(sections.Tested ?? "").length) problems.push("the section 'Tested' is missing or empty: say what you tried on the real product and what you saw");
  if (!(sections.Failed ?? "").trim()) problems.push("the section 'Failed' is missing or empty: list what failed, or write only \"none\"");
  else if (!failed.length && rest) problems.push("nothing failed, so there is nothing to give out. If something is still missing for the goal, name it under 'Failed'");
  else if (failed.length && last && rest) problems.push("this was the last round the user allowed, so give out no tasks: post only the test, and the board asks the user about one more round");
  else if (failed.length && !last) {
    if (!rest) problems.push("something failed, so give out at least one task for it under 'Task': that starts the next round. If nothing failed, write only \"none\" under 'Failed'");
    else {
      try {
        plan = parsePlan(rest, f);
        if (!plan.tasks.length) problems.push("give out at least one task for what failed");
      } catch (e) {
        if (!(e instanceof FormatError)) throw e;
        problems.push(...e.problems);
      }
    }
  }
  if (problems.length) throw new FormatError(problems);
  return { sections, openIssues: failed, plan };
}
