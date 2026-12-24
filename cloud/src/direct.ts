// Who can direct a seat: whose messages the board hands to it. The Python board's direct.py has the same rules, and
// shared/direct_cases.json holds the cases both must agree on. The board checks this itself, before a message
// reaches a seat, and goes by who sent it, never by what it says. Directing is never approval.

import { handles } from "./rules";

export const OWNER = 1;
export type DirectMode = "everyone" | "approvers" | "owner" | "custom";
/** A seat's setting. `people` are user ids, for custom only. */
export type Direct = { mode: DirectMode; people: number[] };
/** A person and their role on this session's client right now (null: not on its team any more). */
export type Who = { userId: number; role: string | null };

/** The rule. The Owner directs every seat; a Viewer, or someone who left the team, directs none. */
export function canDirect(who: Who, seat: Direct): boolean {
  if (who.userId === OWNER) return true;
  if (who.role !== "Commenter" && who.role !== "Approver") return false;
  if (seat.mode === "everyone") return true;
  if (seat.mode === "approvers") return who.role === "Approver";
  return seat.mode === "custom" && seat.people.includes(who.userId);
}

/** What a new seat starts with. Seats from before this setting existed are "everyone" (the column's default). */
export const defaultDirect = (mode: string): Direct => ({ mode: mode === "tasks" ? "approvers" : "everyone", people: [] });

/** Whether `next` only narrows `now`: everyone it allows is already allowed. Besides the team as it is, this asks
 * about a Commenter and an Approver nobody has invited yet, so an empty team doesn't make every change look strict. */
export function isStricter(next: Direct, now: Direct, team: Who[]): boolean {
  const all = [...team, { userId: -1, role: "Commenter" }, { userId: -2, role: "Approver" }];
  return all.every((w) => !canDirect(w, next) || canDirect(w, now));
}

/** Stored settings, read safely: anything unknown is the strictest one. */
export function toDirect(mode: unknown, people: unknown): Direct {
  let ids: number[] = [];
  try {
    const got = JSON.parse(String(people ?? "[]")) as unknown;
    if (Array.isArray(got)) ids = got.map(Number).filter((n) => Number.isInteger(n) && n > OWNER);
  } catch {
    // unreadable: nobody picked
  }
  const m = ["everyone", "approvers", "owner", "custom"].includes(String(mode)) ? (String(mode) as DirectMode) : "owner";
  return m === "custom" && ids.length ? { mode: m, people: ids } : { mode: m === "custom" ? "owner" : m, people: [] };
}

const listed = (names: string[]) => (names.length < 2 ? names.join("") : `${names.slice(0, -1).join(", ")} and ${names[names.length - 1]}`);

/** The setting in words: "Everyone in the session", "Alexey and Approvers", "Only Alexey", "Only Alexey, Dana and Erin". */
export function directWords(seat: Direct, owner: string, picked: string[] = []): string {
  if (seat.mode === "everyone") return "Everyone in the session";
  if (seat.mode === "approvers") return `${owner} and Approvers`;
  return `Only ${listed([owner, ...(seat.mode === "custom" ? picked : [])])}`;
}

/** Why a message wasn't sent to a seat, for the people reading the session. */
export function heldWords(label: string, seat: Direct, owner: string, picked: string[], allowedNow: boolean): string {
  const head = `Not sent to ${label}.`;
  if (allowedNow) return `${head} It was held before the setting changed, so it still needs "Send it on".`;
  if (seat.mode === "everyone") return `${head} Only people who can comment on this client's sessions can direct this seat.`;
  const who = directWords(seat, owner, picked);
  return `${head} ${who.startsWith("Only ") ? who : `Only ${who}`} can direct this seat.`;
}

const plain = (s: string) => s.toLowerCase().replace(/[“”"'‘’.!]/g, "").split(/\s+/).join(" ").trim();

/** The setting a chat asks for in words: "only me", "me and approvers", "everyone", or people's names. */
export function parseDirect(text: string, owner: string, team: { userId: number; name: string; role: string }[]): { direct?: Direct; problem?: string } {
  const t = plain(text).replace(/\bthe owner\b/g, "me").replace(/\bthe approvers\b/g, "approvers");
  const own = plain(owner);
  if (["everyone", "everyone in the session", "anyone", "everybody"].includes(t)) return { direct: { mode: "everyone", people: [] } };
  const parts = t.replace(/^only /, "").replace(/ only$/, "").split(/\s*(?:,|&|\band\b)\s*/).map((p) => p.trim()).filter((p) => p && p !== "me" && p !== own);
  if (!t) return { problem: "Say who can direct the seat." };
  if (!parts.length) return { direct: { mode: "owner", people: [] } };
  if (parts.length === 1 && ["approvers", "approver"].includes(parts[0])) return { direct: { mode: "approvers", people: [] } };
  const people: number[] = [];
  for (const p of parts) {
    const hits = team.filter((m) => (m.role === "Commenter" || m.role === "Approver") && (plain(m.name) === p || handles(m.name).has(p.replace(/ /g, ""))));
    if (hits.length !== 1) {
      return { problem: hits.length ? `Several people match "${p}". Use the full name.` : `No Commenter or Approver of this client is named "${p}". Say "only me", "me and approvers", "everyone", or people's names.` };
    }
    if (!people.includes(hits[0].userId)) people.push(hits[0].userId);
  }
  return { direct: { mode: "custom", people } };
}

// --- tags: which seat a message is for ----------------------------------------------------------------------

const APPS: Record<string, string> = { claude: "claude", gpt: "gpt", chatgpt: "gpt", grok: "grok" };
const ALL = ["bots", "both", "all", "everyone"];
const TAG = /(?<![\w@])@([A-Za-z][\w.-]{0,40})/g;
const squash = (s: string) => s.toLowerCase().replace(/[^a-z0-9]/g, "");

/** What a tag matches among the seats: the name without spaces ("claudecode"), the app's own seat (claude, gpt, grok), or
 * one word only one seat's name has ("code"). */
function seatsTagged(tag: string, seats: { key: string; label: string }[], strict: boolean): string[] {
  const t = squash(tag);
  const app = APPS[t];
  if (app && seats.some((s) => s.key === app)) return [app];
  const whole = seats.filter((s) => squash(s.label) === t || s.key === t);
  if (whole.length || strict) return whole.map((s) => s.key);
  return seats.filter((s) => (s.label.toLowerCase().match(/[a-z0-9]+/g) ?? ([] as string[])).includes(t)).map((s) => s.key);
}

/** Where a message goes: one seat's key or "both" (every seat), who it mentions, and what's wrong with its tags. */
export function readTags(text: string, people: { userId: number; name: string }[], seats: { key: string; label: string }[]): { to: string; mentions: number[]; problem: string } {
  const to = new Set<string>();
  const mentions: number[] = [];
  let every = false;
  const short = (label: string) => `@${label.replace(/[^A-Za-z0-9]/g, "")}`;
  const valid = `Seats here: ${seats.map((s) => short(s.label)).join(", ")}, or @bots for all of them.` + (people.length ? ` People: ${people.map((p) => short(p.name)).filter((x) => x !== "@").join(", ")}.` : "");
  const bad = (why: string) => ({ to: "both", mentions: [], problem: `${why} ${valid} Your comment wasn't posted.` });
  for (const m of (text || "").matchAll(TAG)) {
    const raw = m[1].replace(/[.-]+$/, "");
    if (ALL.includes(raw.toLowerCase())) { every = true; continue; }
    const exact = seatsTagged(raw, seats, true);
    if (exact.length === 1) { to.add(exact[0]); continue; }
    const hits = people.filter((p) => handles(p.name).has(raw.toLowerCase()));
    if (hits.length === 1) { if (!mentions.includes(hits[0].userId)) mentions.push(hits[0].userId); continue; }
    if (hits.length > 1) return bad(`Several people match @${raw}. Use the full name without spaces.`);
    const some = exact.length ? exact : seatsTagged(raw, seats, false);
    if (some.length !== 1) return bad(some.length ? `Several seats match @${raw}.` : `Nobody here is called @${raw}.`);
    to.add(some[0]);
  }
  if (every || !to.size || to.size === seats.length) return { to: "both", mentions, problem: "" };
  if (to.size > 1) return bad("A comment goes to one seat or to all of them.");
  return { to: [...to][0], mentions, problem: "" };
}
