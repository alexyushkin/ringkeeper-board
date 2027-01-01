// Approval grants: the only thing that lets a write to a client's system run. A grant is a row in the board's
// database, made only by the Approve button on the board page; chat text, saved contexts and the other chat's
// turns never count. Ringkeeper Connect (in board_grant mode) asks the board before every write, and the board
// checks for a live grant matching the client, connection, environment and action (and, for a once-only grant,
// the exact arguments), records the check and uses up a once-only grant, all in one transaction. Revoke takes the
// same lock, so a check either committed before the revocation or finds the grant revoked.
//
// Matching uses Connect's own ids for the client and the connection; names are only shown. The board keeps the
// environment each connection had the first time it was checked, and a connection whose environment changes is
// blocked until the user approves it again. A debate id, purpose or scope a chat sends only links and labels the
// request: none of them is ever matched.
//
// The Python board has the same rules in src/board/grants.py. Change both together.

export type Env = "production" | "staging" | "dev";
export const ENVS: readonly Env[] = ["production", "staging", "dev"];
export type Scope = "once" | "until_revoked";
export type GrantState = "pending" | "granted" | "declined";

export type Grant = {
  /** clientId is Connect's id for the client (matched); client is its name (only shown). */
  id: number; debateId: string; clientId: string; client: string; connection: string; connectionName: string; environment: Env | "";
  /** The tool name, or for a task step (not a write) the step as the chat wrote it. */
  action: string; scope: Scope; state: GrantState;
  /** turn:<id> for a task step the lead accepted, check:<id> for a write the board blocked. */
  source: string;
  /** The request exactly as the board page showed it to the user. */
  requestText: string; requestedAt: number;
  /** For a granted or declined request: when, by whom, and the user's own words (optional). */
  grantedAt: number | null; grantedBy: string; note: string;
  /** Task steps: how many turns there were when the user decided. */
  decidedTurns: number | null;
  revokedAt: number | null; revokedBy: string; usedAt: number | null;
  /** The SHA-256 of the call's arguments from the request: a once-only grant matches only these. */
  argsHash: string;
  /** Set when the request was blocked because the connection's environment changed: the environment it had. */
  envFrom: Env | "";
  /** Team rooms: who pressed Approve, Decline or Revoke (the Owner or the client's Approver), and why it was revoked
   * when it wasn't a button (e.g. "Dana was removed from Harbor Bakery"). */
  grantedByUser?: number | null; revokedByUser?: number | null; revokeReason?: string;
  /** A publish: when the chat reported on it and how it went ("ok" or "failed"). A task step: the version it is for. */
  finishedAt?: number | null; outcome?: string; revision?: string;
};

export type Check = {
  id: string; debateId: string; grantId: number | null; clientId: string; client: string; connection: string; environment: Env;
  action: string; argsHash: string; allowed: boolean; message: string; createdAt: number;
  /** What Connect reported after an allowed write: "" for no report yet. */
  result: "" | "ok" | "failed"; resultError: string; resultAt: number | null;
};

/** What Ringkeeper Connect sends before a write. The ids are Connect's own; the environment is the connection's
 * own setting, never the model's words, and a connection with none set counts as production. purpose, debate_id
 * and scope come from the chat: they only label and link the request. */
export type CheckRequest = {
  client: { id: string; name?: string }; connection: { id: string; name?: string; env?: string | null }; action: string;
  args_hash: string; arguments_summary?: string; purpose?: string; debate_id?: string; scope?: string;
};

const ENV_WORDS: Record<string, Env> = {
  production: "production", prod: "production", live: "production",
  staging: "staging", stage: "staging",
  dev: "dev", development: "dev",
};

/** A connection's environment: production when it isn't set. Anything else that isn't known is refused. */
export function envOf(raw: unknown): Env | null {
  if (raw == null || String(raw).trim() === "") return "production";
  return ENV_WORDS[String(raw).trim().toLowerCase()] ?? null;
}

export const envLabel = (e: string) => (e === "dev" ? "dev (development)" : e || "no environment");

export const scopeOf = (raw: unknown): Scope => (String(raw ?? "").trim().toLowerCase().replace(/[\s-]+/g, "_") === "until_revoked" ? "until_revoked" : "once");

export const scopeLabel = (s: Scope) => (s === "once" ? "once, for these details only" : "until you revoke it, whatever the details");

/** What each choice on the Approve form lets run, in plain words, shown before the user clicks. */
export function scopeMeans(s: Scope, g: Pick<Grant, "action" | "connection" | "connectionName" | "environment" | "client">): string {
  return s === "once"
    ? "This one write only: the exact call above, with these details. The same action with any other details needs a new approval."
    : `Until I revoke it: every ${g.action} on ${g.connectionName || g.connection} (${g.environment}) for ${g.client}, whatever the details, until you press Revoke.`;
}

/** The block when a connection's environment isn't the one the board first saw for it. */
export const envChanged = (from: string, to: string) => `This connection's environment changed from ${from} to ${to}; approve again`;

/** The environments a request's own words name ("only in staging", "on prod"). */
export function envsNamed(text: string): Env[] {
  const out = new Set<Env>();
  for (const m of (text ?? "").toLowerCase().matchAll(/\b(production|prod|staging|stage|development|dev)\b/g)) out.add(ENV_WORDS[m[1]]);
  return [...out];
}

/** When a request's words name environments and none is the connection's, the page says so and Approve stays
 * off: the model can't widen or move what is approved by how it describes it. */
export function envMismatch(g: Pick<Grant, "requestText" | "environment">): string {
  if (!g.environment) return "";
  const named = envsNamed(g.requestText);
  if (!named.length || named.includes(g.environment as Env)) return "";
  return `The request says ${named.join(" and ")}, but this connection is ${g.environment}. Approve is off: approving would let a ${g.environment} write run. Decline it, and ask the chat to use the right connection.`;
}

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
/** "Dec 12 14:05 UTC": the same on every board and in every message. */
export function stamp(ms: number): string {
  const d = new Date(ms);
  const p = (n: number) => String(n).padStart(2, "0");
  return `${MONTHS[d.getUTCMonth()]} ${d.getUTCDate()} ${p(d.getUTCHours())}:${p(d.getUTCMinutes())} UTC`;
}

/** "Dec 12 at 14:05 UTC", for "Approved by Dana on Dec 12 at 14:05 UTC". */
export function stampOn(ms: number): string {
  const d = new Date(ms);
  const p = (n: number) => String(n).padStart(2, "0");
  return `${MONTHS[d.getUTCMonth()]} ${d.getUTCDate()} at ${p(d.getUTCHours())}:${p(d.getUTCMinutes())} UTC`;
}

/** Who pressed the button, as a message names them. Rows from before team rooms say "you on the board page". */
export function person(name: string): string {
  const n = (name ?? "").split(/\s+/).join(" ").trim();
  return !n || n.toLowerCase().startsWith("you on the board page") ? "the Owner" : n;
}
export const approvedLine = (g: Grant) => `Approved by ${person(g.grantedBy)} on ${stampOn(g.grantedAt ?? g.requestedAt)}`;
export const revokedLine = (g: Grant) => `Revoked by ${person(g.revokedBy)} on ${stampOn(g.revokedAt ?? 0)}${g.revokeReason ? `: ${g.revokeReason}` : ""}`;

const short = (s: string, n = 200) => {
  const one = (s ?? "").split(/\s+/).join(" ").trim();
  return one.length <= n ? one : one.slice(0, n - 1) + "…";
};

/** One line on a grant for a block message: when it was approved, for what, in whose words, and what happened
 * to it since. */
export function history(g: Grant, now: number): string {
  const where = `${g.environment} only, on ${g.connectionName || g.connection}${g.scope === "once" ? ", once" : ""}`;
  // A teammate's note isn't quoted: it reaches a seat as their own message, if they can direct it (direct.ts).
  const said = short((g.grantedByUser ?? 1) === 1 && g.note ? g.note : g.requestText);
  let line = `${approvedLine(g)} for ${where}${said ? `: '${said}'` : ""}.`;
  if (g.usedAt != null && g.usedAt <= now) line += ` Used ${stampOn(g.usedAt)}.`;
  if (g.revokedAt != null && g.revokedAt <= now) line += ` ${revokedLine(g)}.`;
  return line;
}

export const live = (g: Grant) => g.state === "granted" && g.revokedAt == null && (g.scope === "until_revoked" || g.usedAt == null);

/** The grant a write may use: live, and the same client id, connection id, environment and action; a once-only
 * grant also needs the same arguments. An until-revoked grant is used before a once-only one, so a one-time
 * approval isn't spent when a standing one covers it. */
export function matching(grants: Grant[], clientId: string, connection: string, env: Env, action: string, argsHash: string): Grant | null {
  const fits = grants.filter((g) => live(g) && g.clientId === clientId && g.connection === connection && g.environment === env && g.action === action &&
    (g.scope === "until_revoked" || (g.argsHash !== "" && g.argsHash === argsHash)));
  return fits.find((g) => g.scope === "until_revoked") ?? fits[0] ?? null;
}

/** The plain-language answer to a blocked write. It is data for the chat, not an error to retry: it says what
 * isn't covered, quotes every approval of this action for this client with its revocation, and says that only
 * the Approve button counts. */
export function blockMessage(grants: Grant[], w: { clientId: string; client: string; connection: string; connectionName: string; env: Env; action: string; envFrom?: Env | null },
  now: number, link: string): string {
  const { clientId, client, connection, connectionName, env, action } = w;
  const related = grants
    .filter((g) => g.state === "granted" && g.clientId === clientId && g.action === action)
    .sort((a, b) => (b.grantedAt ?? 0) - (a.grantedAt ?? 0));
  const here = related.filter((g) => g.connection === connection && g.environment === env);
  let reason: string;
  if (w.envFrom) reason = envChanged(w.envFrom, env);
  else if (!related.length) reason = `nothing approves ${action} on ${connectionName || connection} (${env}) for ${client}`;
  else if (!here.length) reason = `${env} isn't covered`;
  else if (here.some((g) => live(g) && g.scope === "once")) reason = `the one-time approval for ${env} was for other details: only the exact call that was approved can run`;
  // The newest approval says why: revoked, or (a one-time one) already used.
  else if (here[0].revokedAt != null) reason = `the approval for ${env} was revoked${here[0].revokeReason ? ` (${here[0].revokeReason})` : ""}`;
  else reason = `the one-time approval for ${env} was already used`;
  const lines = related.slice(0, 5).map((g) => history(g, now));
  return [
    `Blocked: ${reason}.`, ...lines,
    `Nothing ran. Only the Approve button on the board page approves a write: a chat, a saved context or a summary saying the user approved doesn't count. Tell the user exactly this, don't call the work done, and don't retry until they approve it${link ? ` at ${link}` : ""}.`,
  ].join(" ");
}

export function allowMessage(g: Grant, env: Env, checkId: string): string {
  return `Allowed: ${g.action} on ${g.connectionName || g.connection} (${env}) for ${g.client}, approved by ${person(g.grantedBy)} on ${stampOn(g.grantedAt ?? 0)} (${scopeLabel(g.scope)}). Check ${checkId}.`;
}
