// Projects: what an agent may do by itself, what waits for the user, and what never happens. Three lists of actions,
// changed only by the Owner on the project page.
//
// An action is one exact command, typed on the user's own computer, or something a person or a chat does by hand
// (such as publishing on a website), named on the page. The board only sorts commands into lists: it never makes one up,
// so someone who gets into the board can't make the computer run anything new.
//
// An approval of an action is a grant with its exact command, commit and result version. It is used once, within a day,
// by the runner: a program in the user's own account that the agent can't reach. Text never approves anything, whoever
// wrote it. `whyNot` is the one check that decides whether an approval may be used; the page, the runner's question and
// the moment of use all call it.
//
// The Python board has the same rules in src/board/projects.py. Change both together.

export type Listed = "ahead" | "ask" | "never";
export const LISTS: readonly Listed[] = ["ahead", "ask", "never"];
export const LIST_WORDS: Record<Listed, string> = { ahead: "Goes ahead by itself", ask: "Waits for my approval", never: "Never" };

/** Where an action happens: a command in the agent's own account, a command the runner runs, or by hand. */
export type Place = "agent" | "runner" | "hand";
export const PLACE_WORDS: Record<Place, string> = {
  agent: "a command in the agent's own account", runner: "a command the runner runs in your account", hand: "done by hand",
};
/** The lists an action can be in. A runner command never goes ahead by itself: it runs with the user's own sign-ins. */
export const listsFor = (place: Place): readonly Listed[] => (place === "runner" ? ["ask", "never"] : LISTS);

export type Project = { id: number; name: string; clientId: number | null; createdAt: number };
export type Action = {
  id: number; projectId: number; name: string; place: Place;
  /** The exact command; "" for something done by hand. */
  command: string; list: Listed; changedBy: string; changedAt: number;
  /** When the computer stopped offering it. */
  removedAt: number | null;
};
/** An approval of one action (a row in grants with a project). */
export type ActionGrant = {
  id: number; debateId: string; projectId: number; actionId: number; action: string; place: Place; command: string; commit: string;
  revision: string; seat: string; state: "pending" | "granted" | "declined"; source: string;
  requestedAt: number; grantedAt: number | null; grantedBy: string; note: string; expiresAt: number | null;
  /** When it was used: a command, the moment before it ran. */
  usedAt: number | null; finishedAt: number | null; outcome: "" | Outcome; revokedAt: number | null; revokedBy: string; revokeReason: string;
};
/** How an approved action ended. "unknown": it was started, and nobody can say whether it finished. */
export type Outcome = "ok" | "failed" | "unknown" | "not_run";
export const OUTCOMES: readonly Outcome[] = ["ok", "failed", "unknown", "not_run"];

/** An unused approval ends after this long. */
export const APPROVAL_LASTS = 24 * 3600_000;
/** A command that was started and never reported back is called "not sure it finished" after this long. */
export const RUN_LOST = 2 * 3600_000;
export const MAX_ACTIONS = 40;
export const COMMAND_LIMIT = 300;

const oneLine = (s: string) => s.split(/\s+/).join(" ").trim();
/** An action's name: short, plain and the same however it is typed, so a result can ask for it. */
export const actionName = (raw: unknown): string => {
  const name = oneLine(String(raw ?? "")).toLowerCase();
  return /^[a-z0-9][a-z0-9 _.-]{0,59}$/.test(name) && !/ at commit /.test(` ${name} `) ? name : "";
};

/** What a program on the user's computer offers, cleaned up. A command in the agent's account is named by itself.
 * Null when it can't be read, so a broken call changes nothing. */
export function offered(raw: unknown, place: "agent" | "runner"): { name: string; command: string }[] | null {
  if (!Array.isArray(raw) || raw.length > MAX_ACTIONS) return null;
  const out = new Map<string, string>();
  for (const x of raw) {
    const o = (place === "agent" ? { name: x, command: x } : x) as { name?: unknown; command?: unknown } | null;
    if (!o || typeof o.command !== "string") return null;
    const command = oneLine(o.command);
    const name = place === "agent" ? command : actionName(o.name);
    if (!name || !command || command.length > COMMAND_LIMIT || out.has(name)) return null;
    out.set(name, command);
  }
  return [...out].map(([name, command]) => ({ name, command }));
}

export type Ask = { name: string; commit: string };
/** One line under "Needs approval" in a project session: an action's name, and for a command "at commit <40 characters>". */
export function parseAsk(line: string): Ask | null {
  const m = /^(.+?)(?:\s+at commit\s+([0-9a-f]{40}))?\.?$/i.exec(oneLine(line).replace(/[`*]/g, "").trim());
  const name = m ? actionName(m[1]) : "";
  return name ? { name, commit: (m![2] ?? "").toLowerCase() } : null;
}
export const askLine = (a: Ask) => (a.commit ? `${a.name} at commit ${a.commit}` : a.name);

/** Checks what a result asks for against the project's lists. Returns the asks, tidied, and what is wrong with them. */
export function checkAsks(lines: string[], actions: Action[]): { asks: string[]; problems: string[] } {
  const live = actions.filter((a) => a.removedAt == null && a.place !== "agent");
  const can = live.filter((a) => a.list === "ask").map((a) => `"${a.name}"`);
  const only = can.length ? `Only these can be asked for: ${can.join(", ")}.` : "Nothing in this project can be asked for yet.";
  const problems: string[] = [];
  const asks: string[] = [];
  for (const line of lines) {
    const ask = parseAsk(line);
    const action = ask && live.find((a) => a.name === ask.name);
    const said = oneLine(line).slice(0, 100);
    if (!ask || !action) problems.push(`"${said}" isn't an action of this project. ${only} Write just its name on the line; anything else you need goes under Blockers`);
    else if (action.list === "never") problems.push(`"${action.name}" is on the user's Never list, so it can't be asked for`);
    else if (action.list === "ahead") problems.push(`"${action.name}" goes ahead without an approval: do it, and leave it out of "Needs approval"`);
    else if (action.place === "runner" && !ask.commit) problems.push(`"${action.name}" needs the exact commit: write "${action.name} at commit <all 40 characters>"`);
    else {
      const tidy = askLine({ name: ask.name, commit: action.place === "runner" ? ask.commit : "" });
      if (!asks.includes(tidy)) asks.push(tidy);
    }
  }
  return { asks, problems };
}

/** Why an approval can't be used right now, in plain words, or "" when it can. `revision` is the session's current
 * result version, `action` the action as it stands now, `waiting` whether the session waits for approvals. */
export function whyNot(g: ActionGrant, now: { action: Action | null; revision: string; waiting: boolean; paused?: boolean; at: number }): string {
  if (g.state === "pending") return "It waits for your approval";
  if (g.state === "declined") return "It was declined";
  if (g.revokedAt != null) return g.revokeReason || "It was taken back";
  if (g.usedAt != null) return "It was already used";
  return changed(g, now) || (g.expiresAt != null && now.at >= g.expiresAt ? "It wasn't used within 24 hours" : "") || (now.waiting ? "" : now.paused ? "The session is paused" : "The session isn't waiting for it");
}

/** What changed since it was asked for: the action, its list, its command or the result. "" when nothing did. */
export function changed(g: ActionGrant, now: { action: Action | null; revision: string }): string {
  if (!now.action || now.action.removedAt != null) return "The action isn't set up any more";
  if (now.action.command !== g.command || now.action.place !== g.place) return "Its command changed since it was asked for";
  if (now.action.list !== "ask") return `The action was moved to "${LIST_WORDS[now.action.list]}"`;
  if (!g.revision || g.revision !== now.revision) return "The result changed since it was asked for";
  return "";
}

/** Whether the session still waits for this one: the user's decision, or the computer. */
export const unsettled = (g: ActionGrant) =>
  g.state === "pending" || (g.state === "granted" && g.revokedAt == null && g.place === "runner" && g.finishedAt == null);

/** How it went, for the page, the agent and the log. */
export function outcomeWords(g: ActionGrant): string {
  if (g.state === "pending") return "waiting for the user";
  if (g.state === "declined") return "declined";
  if (g.outcome === "ok") return g.place === "hand" ? "reported as done" : "ran and finished without an error";
  if (g.outcome === "failed") return "ran and failed";
  if (g.outcome === "unknown") return "was started, and nobody can say whether it finished. It won't be run again by itself; the user has to look";
  if (g.outcome === "not_run") return "didn't run";
  if (g.revokedAt != null) return "ended before it was used";
  if (g.usedAt != null) return "running now";
  return g.place === "hand" ? "approved, to be done once by hand" : "approved, waiting for the runner on the user's computer";
}
