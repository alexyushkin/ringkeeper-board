// Revision ids: each version of a result gets "v3-1a2b3c4d5e6f", its version number in the task plus a short hash of
// its text and the files it covers. The Python board computes the same id in src/board/revision.py; the shared test
// cases in shared/revision_vectors.json keep the two the same. Change both together.
import { createHash } from "node:crypto";

/** One file a result version covers: the file's key (its name in lower case), name, version and content hash. */
export type FileRef = { key: string; name: string; version: number; sha256: string };

const TAG = "rk-rev-1";
const enc = new TextEncoder();

export const sha256Hex = (data: string | Uint8Array): string => createHash("sha256").update(typeof data === "string" ? enc.encode(data) : data).digest("hex");

/** The result text as it is hashed: line endings as \n, and spaces, tabs and line breaks trimmed from both ends. */
export function normalizeText(text: string): string {
  return text.replace(/\r\n?/g, "\n").replace(/^[ \t\n]+|[ \t\n]+$/g, "");
}

/** Each field is written as its length in UTF-8 bytes, a colon, the field and a line break, so no two inputs read the same. */
const field = (s: string): string => `${enc.encode(s).length}:${s}\n`;

/** The exact text that is hashed (exported for the shared test cases). */
export function revisionPayload(text: string, files: FileRef[]): string {
  const sorted = [...files].sort((a, b) => (a.key < b.key ? -1 : a.key > b.key ? 1 : a.version - b.version));
  return `${TAG}\n` + field(normalizeText(text)) + sorted.map((f) => field(f.key) + field(f.name) + field(String(f.version)) + field(f.sha256)).join("");
}

export const revisionHash = (text: string, files: FileRef[]): string => sha256Hex(revisionPayload(text, files));
export const revisionId = (version: number, hash: string): string => `v${version}-${hash.slice(0, 12)}`;
/** A revision id anywhere in a text, such as a checker's "Checked" section. */
export const REVISION_RE = /\bv(\d+)-([0-9a-f]{12})\b/;
/** The version number in a revision id ("v3-..." gives 3). */
export const versionOf = (id: string): number => Number(REVISION_RE.exec(id)?.[1] ?? 0);
/** The content part of a revision id: two versions with the same one have the same text and files. */
export const contentOf = (id: string): string => REVISION_RE.exec(id)?.[2] ?? "";
/** "v3" for texts. */
export const shortRev = (id: string): string => (versionOf(id) ? `v${versionOf(id)}` : id);
