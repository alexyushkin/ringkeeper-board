// The one place that decides which status changes are allowed. transitions.json is an exact copy of
// shared/transitions.json, which the Python board uses too, so the two boards can't drift apart (a test on each
// side fails when a copy differs). Every status change goes through BoardCore.transition, which checks this
// table against the status stored at that moment, in the same transaction as the change.
import TABLE from "./transitions.json";
import { BoardError } from "./rules";

export type Trigger = { from: string[]; to: string[]; modes: string[]; guard?: string; effects?: string[]; why: string };

export const STATUS_WORDS: Record<string, string> = TABLE.statuses;
export const TRIGGERS: Record<string, Trigger> = TABLE.triggers as Record<string, Trigger>;
export const TASK_OUTCOMES: string[] = TABLE.outcomes.tasks;
export const ENDED = ["done", "stopped", "failed"];

const REFUSALS: Record<string, string> = {
  waiting_approval: "This task session is waiting for your approval. Approve or Decline it on the board page.",
  done: "This debate has already finished.",
  stopped: "You stopped this debate.",
  failed: "This debate failed.",
  paused: "This debate is paused. Resume it on the board page first.",
};

/** A status change the table doesn't allow. The message is plain language for the user or the chat. */
export class TransitionRefused extends BoardError {}

/** The status `trigger` leads to from `current`, or TransitionRefused with a plain reason. */
export function check(trigger: string, current: string, mode: string, to?: string): string {
  const t = TRIGGERS[trigger];
  if (!t) throw new TransitionRefused(`Unknown status change '${trigger}'.`);
  const target = to ?? t.to[0];
  if (!t.to.includes(target)) throw new TransitionRefused(`'${trigger}' can't lead to '${target}'.`);
  // The status comes first: "waiting for your approval" says more than "not for task sessions".
  if (!t.from.includes(current)) {
    throw new TransitionRefused(REFUSALS[current] ?? `Not possible while the debate is '${(STATUS_WORDS[current] ?? current).toLowerCase()}'.`);
  }
  if (!t.modes.includes(mode)) throw new TransitionRefused(`That doesn't apply to ${mode === "tasks" ? "task sessions" : "debates"}.`);
  return target;
}

export function neverPairs(): Set<string> {
  const out = new Set<string>();
  for (const [a, b] of TABLE.never as [string, string][]) {
    for (const x of b === "*" ? Object.keys(STATUS_WORDS) : [b]) out.add(`${a}>${x}`);
  }
  return out;
}

/** Whether the board page should offer a button for this trigger right now. */
export const offered = (trigger: string, status: string, mode: string) =>
  !!TRIGGERS[trigger] && TRIGGERS[trigger].from.includes(status) && TRIGGERS[trigger].modes.includes(mode);
