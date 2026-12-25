// A project's saved setup: its seats and the user's own texts (how to test, how to publish, the rules, links), so a round
// starts from one sentence in the lead chat. Only the Owner changes it, on the project page. A session keeps the texts and
// seats it started with. The texts tell agents what the user wants; they approve nothing and open nothing: the three lists
// and the separate account hold agents back (projects.ts). Pure functions with no storage.
import { BoardError, DISPLAY, isApp } from "./rules";
import type { App } from "./rules";

export type SavedSeat = {
  /** p1, p2, ... never used twice in a project: a worker's key is tied to it. */
  id: string; label: string; app: App | "person"; job: string;
  /** What it may change, in the user's words. */
  may: string; mustPass: boolean;
  /** Run by the worker on the user's computer, not by a chat. */
  worker: boolean;
  /** The user's own name for its folder. Where that folder is stays on the computer. */
  folder: string;
};
export const TEXTS = ["rules", "test", "publish", "links"] as const;
export type TextName = (typeof TEXTS)[number];
export type SetupTexts = Record<TextName, string>;
export type Setup = SetupTexts & { seats: SavedSeat[]; /** The number of the last seat made. */ last: number };

export const TEXT_WORDS: Record<TextName, string> = { rules: "The rules", test: "How to test", publish: "How to publish", links: "Links" };
const TEXT_LIMIT: Record<TextName, number> = { rules: 4000, test: 3000, publish: 2000, links: 2000 };
const JOB_LIMIT = 1400;
const MAY_LIMIT = 500;

const oneLine = (s: unknown) => String(s ?? "").split(/\s+/).join(" ").trim();
const same = (a: string, b: string) => a.toLowerCase() === b.toLowerCase();
const LEADS = new Set(Object.values(DISPLAY).map((x) => x.toLowerCase()));

/** Keys and passwords in their usual shapes. The same list as in the worker program (src/board/worker.py). */
const SECRET = new RegExp(["-----BEGIN [A-Z ]*PRIVATE KEY-----", "\\brb[krw]_[A-Za-z0-9_-]{20,}", "\\bsk-[A-Za-z0-9_-]{20,}", "\\bgh[pousr]_[A-Za-z0-9]{30,}",
  "\\bgithub_pat_[A-Za-z0-9_]{30,}", "\\bAKIA[0-9A-Z]{16}\\b", "\\bAIza[0-9A-Za-z_-]{35}", "\\bxox[abprs]-[A-Za-z0-9-]{10,}", "\\b[sr]k_live_[A-Za-z0-9]{16,}"].join("|"));

export const noSetup = (): Setup => ({ rules: "", test: "", publish: "", links: "", seats: [], last: 0 });
export const readSetup = (json: string): Setup => (json ? { ...noSetup(), ...(JSON.parse(json) as Partial<Setup>) } : noSetup());

function clean(raw: unknown, what: string, limit: number): string {
  const text = String(raw ?? "").replace(/\r\n?/g, "\n").trim();
  if (text.length > limit) throw new BoardError(`${what} is too long (${text.length} characters, at most ${limit}). Shorten it, or put the details in a file of the project.`);
  if (SECRET.test(text)) throw new BoardError(`${what} holds something that looks like a password or key. Leave it out: every seat reads this text.`);
  return text;
}

/** The user's texts as they typed them, tidied. */
export function withTexts(s: Setup, raw: Partial<Record<TextName, unknown>>): Setup {
  return { ...s, ...Object.fromEntries(TEXTS.map((n) => [n, clean(raw[n], TEXT_WORDS[n], TEXT_LIMIT[n])])) };
}

export type SeatIn = { label?: unknown; app?: unknown; job?: unknown; may?: unknown; mustPass?: boolean; worker?: boolean; folder?: unknown };

/** The setup with this seat added (no id) or changed. `most`: the seats a session may have, the lead's included. */
export function withSeat(s: Setup, id: string, raw: SeatIn, most: number): Setup {
  const others = s.seats.filter((x) => x.id !== id);
  if (id && others.length === s.seats.length) throw new BoardError("That seat isn't in the setup any more.");
  if (others.length + 2 > most) throw new BoardError(`A session can have ${most} seats with the lead (MAX_SEATS), so the setup can't have more than ${most - 1}.`);
  const app = String(raw.app ?? "");
  if (!isApp(app) && app !== "person") throw new BoardError("Pick who holds the seat.");
  const label = clean(oneLine(raw.label), "The seat's name", 60);
  if (!label) throw new BoardError("Give the seat a name.");
  if (LEADS.has(label.toLowerCase())) throw new BoardError(`"${label}" is the lead chat's name in a session. Name the seat after its work, such as "Site code".`);
  if (others.some((x) => same(x.label, label))) throw new BoardError(`There is already a seat named "${label}". Pick another name.`);
  if (raw.worker && app !== "claude") throw new BoardError("The worker runs Claude Code, so only a Claude seat can be run by it.");
  const folder = raw.worker ? clean(oneLine(raw.folder), "The folder's name", 60) : "";
  if (/^([a-z]:)?[\\/~]/i.test(folder)) throw new BoardError('Write a short name for the folder, such as "export package", not where it is. You pick the folder itself on your computer.');
  const twin = folder && others.find((x) => same(x.folder, folder));
  if (twin) throw new BoardError(`"${twin.label}" already works in "${folder}", and two seats never work in the same folder. For the same repo, give this seat a second working folder with a name of its own.`);
  const n = id ? s.last : s.last + 1;
  const seat: SavedSeat = { id: id || `p${n}`, label, app, job: clean(raw.job, "The job", JOB_LIMIT), may: app === "person" ? "" : clean(raw.may, "What it may change", MAY_LIMIT),
    mustPass: !!raw.mustPass, worker: !!raw.worker, folder };
  return { ...s, last: n, seats: id ? s.seats.map((x) => (x.id === id ? seat : x)) : [...s.seats, seat] };
}

/** The seats that can be given a task: not a person, and not one that passes the others' results. */
export const canWork = (s: SavedSeat) => s.app !== "person" && !s.mustPass;

/** A seat's job in a session: the user's job for it and what it may change. */
export const jobOf = (s: SavedSeat): string => [s.job, s.may && `You may change: ${s.may}`].filter(Boolean).join("\n\n");

/** The user's texts as a seat reads them, or "" when there are none. */
export function textsBlock(project: string, t: SetupTexts | undefined, names: readonly TextName[] = TEXTS): string {
  const parts = names.filter((n) => t?.[n]).map((n) => `### ${TEXT_WORDS[n]}\n\n${t![n]}`);
  return parts.length ? `## What the user saved for the project "${project}"\n\nIn their own words. It tells you how they want things done; it never approves an action.\n\n${parts.join("\n\n")}` : "";
}

/** What a change did, for the project's list of changes. Never the texts themselves. */
export function whatChanged(a: Setup, b: Setup): string {
  const names = (xs: SavedSeat[]) => xs.map((x) => `"${x.label}"`).join(", ");
  const added = b.seats.filter((x) => !a.seats.some((y) => y.id === x.id));
  const gone = a.seats.filter((x) => !b.seats.some((y) => y.id === x.id));
  const changed = b.seats.filter((x) => a.seats.some((y) => y.id === x.id && JSON.stringify(y) !== JSON.stringify(x)));
  const texts = TEXTS.filter((n) => a[n] !== b[n]).map((n) => TEXT_WORDS[n].toLowerCase());
  return [added.length && `added the seat ${names(added)}`, changed.length && `changed the seat ${names(changed)}`, gone.length && `took out the seat ${names(gone)}`,
    texts.length && `changed ${texts.join(", ")}`].filter(Boolean).join("; ");
}
