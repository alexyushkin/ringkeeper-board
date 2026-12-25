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
  return (await sessionUser(value, password, now))?.userId === 1;
}

/** A teammate's session (team rooms): who and when it was made, so a removal signs them out. */
export async function makeTeammateSession(password: string, userId: number, now = Date.now()): Promise<string> {
  const data = `t.${userId}.${now}.${now + DAYS * 86400_000}`;
  return `${data}.${b64(await crypto.subtle.sign("HMAC", await key(password), enc.encode(data)))}`;
}

/** Who a session cookie signs in: the Owner (user 1) or a teammate, with when it was made; null when it is missing,
 * forged or expired. */
export async function sessionUser(value: string | null, password: string, now = Date.now()): Promise<{ userId: number; issuedAt: number } | null> {
  if (!value || !password) return null;
  const parts = value.split(".");
  const sig = parts.pop() ?? "";
  const raw = unb64(sig);
  const data = parts.join(".");
  if (!raw) return null;
  let who: { userId: number; issuedAt: number; expires: string };
  if (parts.length === 1 && /^\d+$/.test(parts[0])) who = { userId: 1, issuedAt: 0, expires: parts[0] };
  else if (parts.length === 4 && parts[0] === "t" && parts.slice(1).every((x) => /^\d+$/.test(x))) {
    who = { userId: Number(parts[1]), issuedAt: Number(parts[2]), expires: parts[3] };
  } else return null;
  if (Number(who.expires) < now) return null;
  if (!(await crypto.subtle.verify("HMAC", await key(password), raw, enc.encode(data)))) return null;
  return { userId: who.userId, issuedAt: who.issuedAt };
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
  return /^\/(?:d\/d[0-9a-f]{8}|contexts|approvals|projects(?:\/\d{1,12})?|team(?:\/\d+)?|me)?$/.test(path) ? path : null;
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

/** The posted form, or an empty one when the request has no form body (a bare POST from a script or an old page). */
export async function formOf(request: Request): Promise<FormData> {
  try {
    return await request.formData();
  } catch {
    return new FormData();
  }
}
