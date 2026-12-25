// What each seat of a session is doing, for the project page: working, waiting for the user, waiting for another task,
// or quiet. Pure: core.ts gathers the facts, and every word here is for the user.

/** you: only the user can move it on. other: it waits for another task or seat, or for the runner. quiet: nothing to do,
 * or it has work and nobody hears from it. */
export type SeatState = "working" | "you" | "other" | "quiet" | "stopping" | "stopped";
export const STATE_WORDS: Record<SeatState, string> = {
  working: "Working", you: "Waiting for you", other: "Waiting for another task", quiet: "Quiet", stopping: "Stopping", stopped: "Stopped",
};

/** What the worker program last said about a seat, or that there is none. */
export type WorkerNow = { state: "none" | "new" | "away" | "idle" | "queued" | "working" | "limit" | "failed"; words: string };
export type SeatFacts = {
  kind: "chat" | "person" | "worker";
  /** Its app, for "open your Claude chat", and the session's id for what to say there. */
  app: string; session: string;
  /** A person's seat: whether it is the user's own. */
  mine: boolean;
  joined: boolean;
  /** Minutes since a chat last asked the board; null before it ever did. */
  silent: number | null;
  worker: WorkerNow | null;
  /** What it has to write now ("the result for task 2"); "" when nothing is its turn. */
  step: string;
  /** Its own task that has started: what that waits for now, when it isn't this seat's turn. */
  held: { by: "you" | "other"; words: string } | null;
  /** Its next task that hasn't started, and why ("Task 3 starts after task 1"). */
  next: string;
  /** It leads: with nothing to write, it waits for the others. */
  leads: boolean; othersBusy: boolean;
};
/** `ask`: the user has to do something to get this seat going, which no other card on the page shows. */
export type SeatNow = { state: SeatState; words: string; ask: boolean };

/** A chat that hasn't asked for this long may have stopped. The same as for the reminder to the phone. */
export const SILENT_AFTER = 5;

const cap = (s: string) => s.charAt(0).toUpperCase() + s.slice(1);
const ago = (min: number) => (min < 60 ? `${min} minutes` : min < 48 * 60 ? `${Math.round(min / 60)} hours` : `${Math.round(min / 1440)} days`);

export function seatNow(f: SeatFacts, paused: boolean): SeatNow {
  const say = (state: SeatState, words: string, ask = false): SeatNow => ({ state, words, ask });
  if (paused) {
    if (f.kind === "worker" && f.worker?.state === "working") return say("stopping", "Its run ends within about 15 seconds. Its work stays in its folder.");
    return say("stopped", f.kind === "chat" && f.joined ? "Its chat hears it the next time it asks the board." : "Nothing runs.");
  }
  if (f.step) {
    if (f.kind === "person") return f.mine ? say("you", `You have to write ${f.step}.`) : say("other", `A person on your team has to write ${f.step}.`);
    if (f.kind === "worker") {
      const w = f.worker!;
      if (w.state === "working") return say("working", `Working on ${f.step}.`);
      if (w.state === "idle") return say("working", `It picks up ${f.step} in a moment.`);
      if (w.state === "queued") return say("other", `Next is ${f.step}, once another seat's run on that computer is done.`);
      // A usage limit passes by itself; anything else needs a look at that computer.
      return say(["failed", "none", "new"].includes(w.state) ? "you" : "quiet", `${cap(w.words)}. Next is ${f.step}.`, w.state !== "limit");
    }
    if (!f.joined) return say("you", `Open a ${f.app} chat and say "join the board debate ${f.session}". It has to write ${f.step}.`, true);
    if (f.silent !== null && f.silent >= SILENT_AFTER) {
      return say("quiet", `It has to write ${f.step}, but it hasn't asked the board for ${ago(f.silent)}. If its chat stopped, open it and say "continue the board debate ${f.session}".`, true);
    }
    return say("working", `Working on ${f.step}.`);
  }
  if (f.held) return say(f.held.by, f.held.words);
  if (f.next) return say("other", `${cap(f.next)}.`);
  // Without work of its own a seat only matters when it can't take any.
  if (f.kind === "worker" && f.worker?.state === "failed") return say("you", `${cap(f.worker.words)}.`, true);
  if (f.leads && f.othersBusy) return say("other", "It waits for the others' results.");
  if (f.kind === "worker" && f.worker && ["none", "new", "away", "limit"].includes(f.worker.state)) return say("quiet", `No task now. ${cap(f.worker.words)}.`);
  return say("quiet", f.kind === "chat" && !f.joined ? "Not joined yet, and it has no task now." : "No task now.");
}
