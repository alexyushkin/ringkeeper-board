// The board page's sign-in: a cookie signed with a key made from the board password, so changing the
// password signs every browser out.

export const COOKIE = "__Host-board";
const DAYS = 30;
const enc = new TextEncoder();

async function key(password: string): Promise<CryptoKey> {
  const raw = await crypto.subtle.digest("SHA-256", enc.encode(`ringkeeper-board-session:${password}`));
  return crypto.subtle.importKey("raw", raw, { name: "HMAC", hash: "SHA-256" }, false, ["sign", "verify"]);
}

const b64 = (buf: ArrayBuffer) => btoa(String.fromCharCode(...new Uint8Array(buf))).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");

function unb64(s: string): Uint8Array | null {
  try {
    const bin = atob(s.replace(/-/g, "+").replace(/_/g, "/"));
    return Uint8Array.from(bin, (c) => c.charCodeAt(0));
  } catch {
    return null;
  }
}

export async function makeSession(password: string, now = Date.now()): Promise<string> {
  const expires = String(now + DAYS * 86400_000);
  return `${expires}.${b64(await crypto.subtle.sign("HMAC", await key(password), enc.encode(expires)))}`;
}

export async function validSession(value: string | null, password: string, now = Date.now()): Promise<boolean> {
  if (!value || !password) return false;
  const [expires, sig] = value.split(".");
  const raw = sig ? unb64(sig) : null;
  if (!raw || !/^\d+$/.test(expires ?? "") || Number(expires) < now) return false;
  return crypto.subtle.verify("HMAC", await key(password), raw, enc.encode(expires));
}

export function cookieValue(request: Request, name = COOKIE): string | null {
  for (const part of (request.headers.get("Cookie") ?? "").split(";")) {
    const [k, ...v] = part.trim().split("=");
    if (k === name) return v.join("=");
  }
  return null;
}

export const setCookie = (value: string) => `${COOKIE}=${value}; Path=/; Secure; HttpOnly; SameSite=Lax; Max-Age=${DAYS * 86400}`;
export const clearCookie = () => `${COOKIE}=; Path=/; Secure; HttpOnly; SameSite=Lax; Max-Age=0`;

/** Where to go after signing in: only the board's own pages, so a crafted link can't send the browser elsewhere. */
export function safeNext(raw: unknown): string | null {
  const path = typeof raw === "string" ? raw : "";
  return /^\/(?:d\/d[0-9a-f]{8}|contexts|approvals)?$/.test(path) ? path : null;
}

/** A form post must come from the board's own pages. */
export function sameOrigin(request: Request): boolean {
  // Browsers say where a form was sent from in Sec-Fetch-Site; older ones only send Origin.
  const site = request.headers.get("Sec-Fetch-Site");
  if (site) return site === "same-origin";
  const origin = request.headers.get("Origin");
  return !!origin && origin === new URL(request.url).origin;
}

export async function samePassword(typed: string, expected: string): Promise<boolean> {
  const [a, b] = await Promise.all([crypto.subtle.digest("SHA-256", enc.encode(typed)), crypto.subtle.digest("SHA-256", enc.encode(expected))]);
  return crypto.subtle.timingSafeEqual(a, b);
}
