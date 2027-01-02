// Several tasks at once in one task session: what the lead writes to give them out, which can start, and how the
// session as a whole stands. Pure functions with no storage; core.ts keeps the tasks and runs the rules of rules.ts on
// each one by itself (its own results, checks and approvals).
//
// A task names the seat that does it and, if needed, the tasks it waits for. It starts when each of those was accepted
// and what the user approved for it went well, and when its seat has no other task going. A task that waits for one that
// didn't end well never starts by itself: the lead decides.
//
// Sessions opened before this change have no tasks of their own and go on in one line, as before.
import { APPROVE, FormatError, parseReview, parseTask, splitSections } from "./rules";
import type { Parsed, SeatKey, Status, Turn } from "./rules";
import { REVISION_RE } from "./revision";

/** open: given out, not started. The states in between are the same words as a session's status. */
export type TaskState = "open" | "running" | "in_review" | "flagged" | "waiting_approval" | "done";
/** accepted: the lead accepted it and every step the user approved for it went well. not_done: accepted, but a step
 * was declined or didn't finish well. stopped and dropped: the lead gave it up, after a result or before one. */
export type TaskOutcome = "" | "accepted" | "not_done" | "stopped" | "dropped";
export type Task = {
  id: number; n: number; round: number; seat: SeatKey; waits: number[]; state: TaskState; outcome: TaskOutcome; text: string;
  /** What it waits for the user for, in words. */
  reason: string;
  /** The lead's post that gave it out. */
  turnId: number; createdAt: number; startedAt: number | null; endedAt: number | null;
};

export const isOpen = (t: Task) => t.state !== "done";
export const isStarted = (t: Task) => t.state !== "done" && t.state !== "open";
const byNumber = (all: Task[], ns: number[]) => ns.map((n) => all.find((t) => t.n === n)).filter((t): t is Task => !!t);
/** The tasks this one still waits for. */
export const waitsOn = (t: Task, all: Task[]) => byNumber(all, t.waits).filter(isOpen);
/** The tasks it waits for that ended, but not well: it won't start by itself. */
export const failedWaits = (t: Task, all: Task[]) => byNumber(all, t.waits).filter((x) => !isOpen(x) && x.outcome !== "accepted");
/** The tasks whose results are shown with this one: those it waited for, and those it was started without waiting for
 * ("Start anyway"), which are kept as a minus number so nothing waits for them any more. */
export const buildsOn = (t: Task) => t.waits.map(Math.abs);
/** Tasks the lead has to decide on, because one they wait for didn't end well. */
export const stuck = (all: Task[]) => all.filter((t) => t.state === "open" && failedWaits(t, all).length > 0);

/** The tasks that can start now: at most one per seat, the lowest number first. */
export function ready(all: Task[]): Task[] {
  const busy = new Set(all.filter(isStarted).map((t) => t.seat));
  const out: Task[] = [];
  for (const t of [...all].sort((a, b) => a.n - b.n)) {
    if (t.state !== "open" || busy.has(t.seat) || waitsOn(t, all).length || failedWaits(t, all).length) continue;
    busy.add(t.seat);
    out.push(t);
  }
  return out;
}

/** The session's status from its tasks: working while anything can go on without the user, otherwise what it waits for. */
export function overall(all: Task[]): Status {
  const states = new Set(all.filter(isStarted).map((t) => t.state));
  if (!states.size || states.has("running") || stuck(all).length) return "running";
  return states.has("in_review") ? "in_review" : states.has("waiting_approval") ? "waiting_approval" : "flagged";
}

/** The task as the first post of its own line of work, so the rules read it like a session with one task. */
export const asFirstPost = (t: Task, lead: SeatKey): Turn => ({
  id: 0, round: t.n, author: lead, role: "lead", kind: "task", content: t.text, agree: null, openIssues: [], sections: {},
  startedAt: t.createdAt, finishedAt: t.startedAt ?? t.createdAt,
});

export const taskList = (ts: { n: number }[]) => {
  const ns = ts.map((t) => String(t.n));
  return `task${ns.length > 1 ? "s" : ""} ${ns.length > 1 ? `${ns.slice(0, -1).join(", ")} and ${ns[ns.length - 1]}` : ns[0]}`;
};

// --- what the lead writes ----------------------------------------------------------------------------

export const PLAN_SECTIONS = ["Task", "For", "Waits for", "Context", "Acceptance criteria", "Limits", "Drop", "Start anyway", APPROVE];
const TASK_HEAD = /^\s*#{1,4}\s+\**\s*task(?:\s+#?(\d+))?\**\s*:?\s*$/i;
const PLAN_HEAD = /^\s*#{1,4}\s+\**\s*(?:task(?:\s+#?\d+)?|drop|start anyway)\**\s*:?\s*$/i;
// Letters of any alphabet count as words, so nothing written in another language is taken for "none".
const EMPTY = /^[^\p{L}\p{N}]*(none|n\/a)?[^\p{L}\p{N}]*$/iu;
const NONE = /^[^\p{L}\p{N}]*$|^[^\p{L}\p{N}]*(none|nothing|no|n\/a)\b(?!\s+of\b)/iu;

/** The format of one task when the session has several seats that can do one; repeated for each task. */
export const PLAN_FORMAT = `## Task
(exactly what to do, in a few sentences)

## For
(the seat that does it, by its name)

## Waits for
(the tasks that must be finished first, like "task 1"; none if it can start now)

## Context
(what the worker needs to know that it may not have)

## Acceptance criteria
- (checkable bullets: what a finished result must contain)

## Limits
- (what not to do; spend, outreach and production changes always need the user's approval)
`;

/** The lead's review of one version, in a session with several tasks. `approve`: the part about publishing, when the user
 * lets the lead decide on it. */
export const reviewFormat = (revision: string, several: boolean, approve = "") => `${revision ? `## Reviewed\n${revision}\n\n` : ""}## Verdict
accept, revise or stop

## Notes
(for accept: a short assessment; for revise: exactly what to change; for stop: why)

${approve}## Task
(only if more work toward the goal is worth giving out now: the next task, then its ${several ? "For, Waits for, " : ""}Context,
Acceptance criteria and Limits sections as in the task format${several ? ". Repeat them all for each further task" : ""}. Leave them out otherwise.)
`;

export type NewTask = { n: number; seat: SeatKey; waits: number[]; text: string };
export type Plan = { tasks: NewTask[]; drop: number[]; start: number[] };
export type PlanFor = {
  all: Task[];
  /** The seats that can be given work, and the one that gets a task that names none. */
  seats: { key: SeatKey; label: string }[]; usual: SeatKey;
  /** Whether the limit is that of a round, not of the session. */
  perRound?: boolean;
  /** The most tasks this session may have. */
  most: number;
};

/** The task numbers in "task 1 and 3"; null when the words name none. */
function numbersIn(text: string): number[] | null {
  if (NONE.test(text)) return [];
  const out = new Set<number>();
  for (const m of text.matchAll(/\btasks?\s*#?\s*(\d+(?:\s*(?:,|and|&)+\s*(?:tasks?\s*)?#?\d+)*)/gi)) for (const d of m[1].match(/\d+/g)!) out.add(Number(d));
  if (!out.size && /^[\s\d,&#-]*(?:and[\s\d,&#-]*)*$/i.test(text)) for (const d of text.match(/\d+/g) ?? []) out.add(Number(d));
  return out.size ? [...out] : null;
}

/** Whether the lead's post gives out or drops tasks, and nothing else (no verdict on a result). */
export const isPlan = (text: string) => text.split(/\r?\n/).some((l) => PLAN_HEAD.test(l)) && !("Verdict" in splitSections(text, ["Verdict"]));

/** The lead's post up to its first new task, and the rest. */
export function cut(text: string): [string, string] {
  const lines = text.split(/\r?\n/);
  const at = lines.findIndex((l) => PLAN_HEAD.test(l));
  return at < 0 ? [text, ""] : [lines.slice(0, at).join("\n"), lines.slice(at).join("\n")];
}

function seatIn(words: string, f: PlanFor): SeatKey | null {
  const w = words.replace(/^[-*\s"'`]+|["'`.\s]+$/g, "").toLowerCase();
  const hit = f.seats.find((s) => s.label.toLowerCase() === w || s.key.toLowerCase() === w);
  return hit?.key ?? null;
}

/** Reads the tasks a post gives out, drops or starts anyway; throws FormatError with every problem in plain words. */
export function parsePlan(text: string, f: PlanFor): Plan {
  const problems: string[] = [];
  const blocks: { said: string; lines: string[] }[] = [];
  for (const line of text.replace(/^\s*```[a-z]*\s*$/gim, "").split(/\r?\n/)) {
    const m = TASK_HEAD.exec(line);
    if (m) blocks.push({ said: m[1] ?? "", lines: ["## Task"] });
    else (blocks[blocks.length - 1] ?? blocks[blocks.push({ said: "", lines: [] }) - 1]).lines.push(line);
  }
  const names = f.seats.map((s) => `"${s.label}"`).join(", ");
  const known = new Map(f.all.map((t) => [t.n, t]));
  const plan: Plan = { tasks: [], drop: [], start: [] };
  const lists = (what: "Drop" | "Start anyway", words: string | undefined): number[] => {
    if (words === undefined) return [];
    const ns = numbersIn(words);
    if (!ns) problems.push(`'${what}' must name the tasks by number, like "task 2"`);
    return ns ?? [];
  };
  let next = f.all.length;
  for (const b of blocks) {
    const s = splitSections(b.lines.join("\n"), PLAN_SECTIONS);
    plan.drop.push(...lists("Drop", s.Drop));
    plan.start.push(...lists("Start anyway", s["Start anyway"]));
    if (!("Task" in s)) continue;
    const n = ++next;
    const at = (p: string) => problems.push(blocks.length > 1 || f.all.length ? `task ${n}: ${p}` : p);
    if (b.said && Number(b.said) !== n) at(`you called it task ${b.said}, but its number here is ${n}. The new tasks are numbered in the order you write them, from ${f.all.length + 1}`);
    const own = ["Task", "Context", "Acceptance criteria", "Limits"].filter((x) => s[x]).map((x) => `## ${x}\n${s[x]}`).join("\n\n");
    try {
      parseTask(own);
    } catch (e) {
      if (!(e instanceof FormatError)) throw e;
      e.problems.forEach(at);
    }
    const seat = EMPTY.test(s.For ?? "") ? f.usual : seatIn(s.For, f);
    if (!seat) at(`no seat named "${s.For.split(/\s+/).join(" ").trim().slice(0, 60)}" can take a task. These can: ${names}`);
    const waits = numbersIn(s["Waits for"] ?? "");
    if (!waits) at(`'Waits for' must name tasks by number, like "task 1", or say none`);
    plan.tasks.push({ n, seat: seat ?? f.usual, waits: waits ?? [], text: own });
  }
  if (f.all.length + plan.tasks.length > f.most) {
    const what = f.perRound ? "round" : "session";
    problems.push(f.most > f.all.length ? `this ${what} can have only ${f.most - f.all.length} more task(s)` : `this ${what} already has all the tasks it can have, so no more can be given out`);
  }
  for (const n of plan.drop) {
    const t = known.get(n);
    if (!t) problems.push(`there is no task ${n} to drop`);
    else if (!isOpen(t)) problems.push(`task ${n} is already finished, so it can't be dropped`);
    else if (t.state === "flagged" || t.state === "waiting_approval") problems.push(`task ${n} waits for the user, so only they can decide on it`);
  }
  for (const n of plan.start) {
    const t = known.get(n);
    if (!t || !failedWaits(t, f.all).length || t.state !== "open") problems.push(`task ${n} doesn't wait for a task that ended without finishing, so there is nothing to start anyway`);
    else if (plan.drop.includes(n)) problems.push(`task ${n} is under both 'Drop' and 'Start anyway'`);
  }
  const fresh = new Map(plan.tasks.map((t) => [t.n, t]));
  for (const t of plan.tasks) {
    for (const w of t.waits) {
      const old = known.get(w);
      if (w === t.n) problems.push(`task ${t.n} can't wait for itself`);
      else if (!old && !fresh.has(w)) problems.push(`task ${t.n} waits for task ${w}, which doesn't exist`);
      else if (old && (plan.drop.includes(w) || (!isOpen(old) && old.outcome !== "accepted"))) problems.push(`task ${t.n} waits for task ${w}, which ended without finishing`);
    }
  }
  if (!problems.length) {
    // Only new tasks can form a circle: an earlier task never waits for a later post's.
    const seen = new Map<number, "on" | "ok">();
    const loops = (n: number): boolean => {
      const t = fresh.get(n);
      if (!t || seen.get(n) === "ok") return false;
      if (seen.get(n) === "on") return true;
      seen.set(n, "on");
      const bad = t.waits.some(loops);
      seen.set(n, "ok");
      return bad;
    };
    const bad = plan.tasks.find((t) => loops(t.n));
    if (bad) problems.push(`task ${bad.n} waits for itself through other tasks, so none of them could start`);
  }
  if (problems.length) throw new FormatError(problems);
  return plan;
}

/** The lead's review of a result, and what it gives out or drops in the same post. `revision`: the version it names. */
export function parseLeadReview(text: string, f: PlanFor): Parsed & { revision: string; plan: Plan } {
  const [head, rest] = cut(text);
  const problems: string[] = [];
  let parsed: Parsed = { sections: {}, openIssues: [] };
  let plan: Plan = { tasks: [], drop: [], start: [] };
  const take = (fn: () => void, as = "") => {
    try {
      fn();
    } catch (e) {
      if (!(e instanceof FormatError)) throw e;
      problems.push(...e.problems.map((p) => (/^task \d/.test(p) ? p : as + p)));
    }
  };
  take(() => { parsed = parseReview(head); });
  if (rest) take(() => { plan = parsePlan(rest, f); }, "next task: ");
  if (problems.length) throw new FormatError(problems);
  const { Task, Context, "Acceptance criteria": criteria, Limits } = splitSections(rest, PLAN_SECTIONS);
  const more = Object.fromEntries(Object.entries({ Task, Context, "Acceptance criteria": criteria, Limits }).filter(([, v]) => v));
  return { ...parsed, sections: { ...parsed.sections, ...more }, revision: reviewedIn(text), plan };
}

/** The version a review names under "Reviewed" ("" when it names none). */
export const reviewedIn = (text: string) => REVISION_RE.exec(splitSections(text, ["Reviewed", "Verdict", "Notes", ...PLAN_SECTIONS]).Reviewed ?? "")?.[0] ?? "";
