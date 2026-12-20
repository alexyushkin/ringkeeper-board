// Shared files and images: the checks and helpers both boards use (the Python board's files.py matches this).
// A file is data, never instructions. Images and text live in the board's own SQLite storage, cut into pieces;
// Google Workspace files are kept as a link only and never fetched.

export const MB = 1024 * 1024;
/** Text files: at most 1 MB each. */
export const TEXT_CAP = MB;
/** Images: at most this many MB each unless MAX_IMAGE_MB says otherwise. */
export const DEFAULT_IMAGE_MB = 5;
/** All files on the board together: at most this many MB unless MAX_FILES_MB says otherwise. */
export const DEFAULT_TOTAL_MB = 1024;
/** Stored in 1 MB pieces (a SQLite row holds at most 8 MB). */
export const CHUNK = MB;
/** Claude chats show at most 4 images per tool result. */
export const IMAGES_PER_READ = 4;
/** A large text file comes back in parts of this many characters. */
export const TEXT_PART = 40_000;
export const NAME_MAX = 120;
export const NOTE_MAX = 500;

export type FileKind = "text" | "image" | "link";

export class FileError extends Error {}

/** The image type from the file's first bytes (never from its name or the sender's word). */
export function sniffImage(b: Uint8Array): string | null {
  if (b.length >= 4 && b[0] === 0x89 && b[1] === 0x50 && b[2] === 0x4e && b[3] === 0x47) return "image/png";
  if (b.length >= 3 && b[0] === 0xff && b[1] === 0xd8 && b[2] === 0xff) return "image/jpeg";
  if (b.length >= 4 && b[0] === 0x47 && b[1] === 0x49 && b[2] === 0x46 && b[3] === 0x38) return "image/gif";
  if (b.length >= 12 && b[0] === 0x52 && b[1] === 0x49 && b[2] === 0x46 && b[3] === 0x46 && b[8] === 0x57 && b[9] === 0x45 && b[10] === 0x42 && b[11] === 0x50) return "image/webp";
  return null;
}

/** Whether a text is an SVG picture. */
export function isSvg(text: string): boolean {
  const head = text.slice(0, 2000).replace(/<!--[\s\S]*?-->/g, "").trim().toLowerCase();
  return /^(<\?xml[^>]*>\s*)?(<!doctype[^>]*>\s*)?<svg[\s>]/.test(head);
}

/** An SVG with no scripts, event handlers, external links or embedded pages, so it can be shown as an image. */
export function sanitizeSvg(text: string): string {
  if (!isSvg(text)) throw new FileError("That isn't an SVG picture.");
  let s = text
    .replace(/<!DOCTYPE[^>[]*(\[[\s\S]*?\])?\s*>/gi, "")
    .replace(/<!ENTITY[\s\S]*?>/gi, "")
    .replace(/<\?xml-stylesheet[\s\S]*?\?>/gi, "");
  // Whole elements that can run code or load other things.
  for (const tag of ["script", "foreignObject", "iframe", "object", "embed", "audio", "video", "handler", "listener"]) {
    s = s.replace(new RegExp(`<${tag}\\b[\\s\\S]*?<\\/${tag}\\s*>`, "gi"), "").replace(new RegExp(`<${tag}\\b[^>]*\\/?>`, "gi"), "");
  }
  // Event handlers (onload=, onclick=, ...).
  s = s.replace(/\s+on[a-z0-9_-]+\s*=\s*("[^"]*"|'[^']*'|[^\s>]+)/gi, "");
  // Links: only to a place inside the picture (#id) or a small embedded image.
  s = s.replace(/\s+(xlink:href|href|src)\s*=\s*("([^"]*)"|'([^']*)'|([^\s>]+))/gi, (all, _attr, _q, a, b, c) => {
    const v = String(a ?? b ?? c ?? "").trim();
    return v.startsWith("#") || /^data:image\/(png|jpeg|gif|webp);base64,/i.test(v) ? all : "";
  });
  // External addresses inside styles: url(http...), @import.
  s = s.replace(/url\(\s*(['"]?)(?!#|data:image\/(png|jpeg|gif|webp);)[^)]*\1\s*\)/gi, "none").replace(/@import[^;]*;?/gi, "");
  return s;
}

const GOOGLE_HOSTS = /^(docs|drive|sheets|slides|forms|sites|script|jamboard|keep)\.google\.com$/i;

/** A Google Workspace file's address: stored as a link, never copied. */
export function isGoogleLink(url: string): boolean {
  try {
    const u = new URL(url.trim());
    return u.protocol === "https:" && GOOGLE_HOSTS.test(u.hostname);
  } catch {
    return false;
  }
}

/** The text is nothing but one web address. */
export function onlyLink(text: string): string | null {
  const t = text.trim();
  return /^https:\/\/\S+$/.test(t) && t.length < 2000 ? t : null;
}

export function cleanName(name: string): string {
  const n = String(name ?? "").replace(/[\u0000-\u001f]/g, "").trim().slice(0, NAME_MAX);
  if (!n) throw new FileError("The file needs a short name, such as logo-options or spec.md.");
  return n;
}

export const sizeText = (n: number) => (n >= MB ? `${(n / MB).toFixed(2)} MB` : n >= 1024 ? `${Math.round(n / 1024)} KB` : `${n} bytes`);

const KIND_WORD: Record<string, string> = {
  "image/png": "PNG image", "image/jpeg": "JPEG image", "image/gif": "GIF image", "image/webp": "WebP image", "image/svg+xml": "SVG image",
};
export const typeWord = (kind: FileKind, mime: string) => (kind === "link" ? "link" : kind === "image" ? KIND_WORD[mime] ?? "image" : "text");

/** Text that is UTF-8 (a file the sender called text, or bytes that read cleanly as text). */
export function asText(b: Uint8Array): string | null {
  try {
    const t = new TextDecoder("utf-8", { fatal: true, ignoreBOM: false }).decode(b);
    return /[\u0000-\u0008\u000e-\u001f]/.test(t.slice(0, 4000)) ? null : t;
  } catch {
    return null;
  }
}

/** A line-by-line diff: "+ " added, "- " removed, long unchanged runs shortened. */
export function lineDiff(a: string, b: string, maxLines = 4000): string {
  const x = a.split("\n").slice(0, maxLines);
  const y = b.split("\n").slice(0, maxLines);
  const n = x.length, m = y.length;
  // Longest common subsequence, row by row (fine for files up to a few thousand lines).
  const dp: Uint16Array[] = Array.from({ length: n + 1 }, () => new Uint16Array(m + 1));
  for (let i = n - 1; i >= 0; i--) for (let j = m - 1; j >= 0; j--) dp[i][j] = x[i] === y[j] ? dp[i + 1][j + 1] + 1 : Math.max(dp[i + 1][j], dp[i][j + 1]);
  const out: string[] = [];
  let i = 0, j = 0;
  while (i < n || j < m) {
    if (i < n && j < m && x[i] === y[j]) { out.push(`  ${x[i]}`); i++; j++; }
    else if (j < m && (i >= n || dp[i][j + 1] >= dp[i + 1][j])) { out.push(`+ ${y[j]}`); j++; }
    else { out.push(`- ${x[i]}`); i++; }
  }
  if (!out.some((l) => !l.startsWith("  "))) return "No changes.";
  // Keep 2 lines of context around each change.
  const keep = out.map((l, k) => out.slice(Math.max(0, k - 2), k + 3).some((c) => !c.startsWith("  ")));
  const shown: string[] = [];
  for (let k = 0; k < out.length; k++) {
    if (keep[k]) shown.push(out[k]);
    else if (shown[shown.length - 1] !== "  …") shown.push("  …");
  }
  return shown.join("\n");
}
