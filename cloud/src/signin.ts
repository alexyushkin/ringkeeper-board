import { AuthorizationError, CimdFetchError } from "@cloudflare/workers-oauth-provider";
import type { ConsentDescription, OAuthHelpers } from "@cloudflare/workers-oauth-provider";
import { formOf, samePassword } from "./session";
import { appOf } from "./tools";
import { ICON_LINKS } from "./web";

/** The only scope the board grants: use the board's tools. */
export const SCOPE = "board";

const escape = (value: string) => value.replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);

const STYLE = `body{font-family:system-ui,sans-serif;max-width:34rem;margin:3rem auto;padding:0 1rem;line-height:1.5;color:#222}
input{font-size:1rem;padding:.5rem;width:100%;box-sizing:border-box;margin:.25rem 0 1rem}
button{font-size:1rem;padding:.5rem 1.2rem;margin-right:.5rem;cursor:pointer}
.error{background:#fdecea;border:1px solid #f5c2c0;padding:.6rem .8rem;border-radius:6px}
.note{color:#555;font-size:.9rem}`;

export function page(title: string, body: string, status = 200, headers = new Headers()): Response {
  headers.set("Content-Type", "text/html; charset=utf-8");
  // No form-action rule: browsers apply it to the redirect after the form too, which would block
  // the hop back to the app (claude.ai, chatgpt.com) after a successful sign-in.
  headers.set("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; img-src 'self'; frame-ancestors 'none'");
  headers.set("X-Frame-Options", "DENY");
  return new Response(
    `<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">` +
      `<title>${escape(title)}</title>${ICON_LINKS}<style>${STYLE}</style>${body}`,
    { status, headers },
  );
}

function signInForm(details: ConsentDescription, handle: string, error = ""): string {
  const who = escape(details.clientName);
  const origin = details.clientDomain
    ? `It is published by <strong>${escape(details.clientDomain)}</strong>.`
    : "It named itself; the board can't check the name.";
  const local = details.redirectIsLoopback
    ? `<p class="error">This sends access to a program on your computer. Continue only if you just started connecting from it.</p>`
    : "";
  return `<h1>Connect ${who} to your online Ringkeeper Board?</h1>
<p><strong>${who}</strong> wants to use your board. ${origin} Access goes to <strong>${escape(details.redirectHost)}</strong>.</p>
${local}${error ? `<p class="error">${escape(error)}</p>` : ""}
<form method="post">
  <input type="hidden" name="handle" value="${escape(handle)}">
  <label for="password">Board password</label>
  <input id="password" name="password" type="password" autocomplete="current-password" autofocus required>
  <button name="decision" value="approve">Connect</button>
  <button name="decision" value="deny" formnovalidate>Cancel</button>
</form>
<p class="note">Only connect apps you use yourself. Anyone with the password can read and post on your board.</p>`;
}

const NO_PASSWORD =
  "This board has no password yet. In Cloudflare, open Workers & Pages › your board (named when you deployed it) › Settings › " +
  "Variables and Secrets, add a secret named BOARD_PASSWORD (at least 10 characters), then try connecting again.";

/** GET and POST /authorize: the board password stands in for an account sign-in. */
export async function authorize(request: Request, env: Env & { OAUTH_PROVIDER: OAuthHelpers }): Promise<Response> {
  const oauth = env.OAUTH_PROVIDER;
  const board = env.BOARD.getByName("main");
  try {
    if (request.method === "GET") {
      const authRequest = await oauth.parseAuthRequest(request);
      const details = await oauth.describeConsent(authRequest);
      if (!env.BOARD_PASSWORD || env.BOARD_PASSWORD.length < 10) return page("Set a password", `<p class="error">${escape(NO_PASSWORD)}</p>`, 503);
      const consent = await oauth.beginConsent(authRequest);
      return page(`Connect ${details.clientName}`, signInForm(details, consent.handle), 200, consent.headers);
    }
    if (request.method !== "POST") return new Response("Use GET or POST.", { status: 405 });

    const form = await formOf(request);
    const handle = String(form.get("handle") ?? "");
    if (form.get("decision") !== "approve") {
      const denied = await oauth.denyConsent(request, handle);
      return new Response(null, { status: 302, headers: denied.headers });
    }
    if (!env.BOARD_PASSWORD || env.BOARD_PASSWORD.length < 10) return page("Set a password", `<p class="error">${escape(NO_PASSWORD)}</p>`, 503);
    if (await board.signInLocked()) {
      return page("Try again later", `<p class="error">Too many wrong passwords. Wait 15 minutes, then connect again from the app.</p>`, 429);
    }
    if (!(await samePassword(String(form.get("password") ?? ""), env.BOARD_PASSWORD))) {
      await board.wrongPassword();
      // The form posts back to the same address, so the request can be read again; the handle is
      // still unused and stays bound to this browser.
      const details = await oauth.describeConsent(await oauth.parseAuthRequest(request));
      return page("Wrong password", signInForm(details, handle, "That password is wrong. Try again."), 400);
    }
    await board.rightPassword();
    const approved = await oauth.approveConsent(request, handle, { scope: [SCOPE] });
    const client = await oauth.lookupClient(approved.request.clientId);
    const said = { app: client?.clientName ?? "an app", clientId: approved.request.clientId };
    const { redirectTo } = await oauth.completeAuthorization({
      request: approved.request,
      userId: "owner",
      metadata: said,
      scope: [SCOPE],
      props: { ...said, key: appOf(said) ?? "" },
    });
    approved.headers.set("Location", redirectTo);
    return new Response(null, { status: 302, headers: approved.headers });
  } catch (error) {
    if (error instanceof AuthorizationError && error.redirectTo) return Response.redirect(error.redirectTo, 302);
    if (error instanceof AuthorizationError) {
      return page(
        "Couldn't connect",
        `<p class="error">This sign-in page was already used or has expired. Go back to the app and connect again.</p>`,
        400,
      );
    }
    if (error instanceof CimdFetchError) {
      return page("Couldn't connect", `<p class="error">The board couldn't check which app is connecting. Try again in a minute.</p>`, 400);
    }
    throw error;
  }
}
