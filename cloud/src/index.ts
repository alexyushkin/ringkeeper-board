import { OAuthProvider } from "@cloudflare/workers-oauth-provider";
import type { OAuthHelpers } from "@cloudflare/workers-oauth-provider";
import { createMcpHandler } from "agents/mcp/server";
import { SCOPE, authorize } from "./signin";
import { createServer } from "./tools";
import { requestInfo } from "./request";
import { APP_JS, approvalsPage, contextsPage, debatePage, html, listPage, signInPage, thread } from "./web";
import { COOKIE, clearCookie, cookieValue, makeSession, safeNext, sameOrigin, samePassword, setCookie, validSession } from "./session";

export { Board } from "./board";

type Ctx = { env: Env & { OAUTH_PROVIDER: OAuthHelpers }; request: Request; url: URL };

// Tokens and links use the address the board is served at. That address is only known once Cloudflare
// serves the board, so the sign-in part and the tools are set up per address on first use.
const providers = new Map<string, OAuthProvider<Env>>();

function providerFor(origin: string): OAuthProvider<Env> {
  let provider = providers.get(origin);
  if (!provider) {
    const mcp = createMcpHandler(() => createServer(origin));
    provider = new OAuthProvider<Env>({
      apiRoute: "/mcp",
      apiHandler: {
        fetch: (request, env, ctx) =>
          requestInfo.run({ openaiSession: (request.headers.get("x-openai-session") ?? "").slice(0, 200) }, () => mcp(request, env, ctx)),
      },
      defaultHandler: { fetch: (request, env) => site(request, env as Ctx["env"]) },
      authorizeEndpoint: "/authorize",
      tokenEndpoint: "/oauth/token",
      clientRegistrationEndpoint: "/oauth/register",
      clientIdMetadataDocumentEnabled: true,
      scopesSupported: [SCOPE],
      resourceMetadata: { resource: `${origin}/mcp`, authorization_servers: [origin] },
      refreshTokenIdleTTL: 90 * 24 * 3600,
    });
    providers.set(origin, provider);
  }
  return provider;
}

const board = (env: Env) => env.BOARD.getByName("main");
const redirect = (to: string, headers = new Headers()) => {
  headers.set("Location", to);
  return new Response(null, { status: 303, headers });
};
const passwordSet = (env: Env) => !!env.BOARD_PASSWORD && env.BOARD_PASSWORD.length >= 10;

/** Everything that isn't the chat tools: the sign-in page for apps, and the board page. */
async function site(request: Request, env: Ctx["env"]): Promise<Response> {
  const url = new URL(request.url);
  const path = url.pathname;
  if (path === "/authorize") return authorize(request, env);
  if (path === "/healthz") return new Response("ok", { headers: { "Content-Type": "text/plain" } });
  if (path === "/app.js") return new Response(APP_JS, { headers: { "Content-Type": "text/javascript; charset=utf-8", "Cache-Control": "max-age=300" } });
  if (path === "/robots.txt") return new Response("User-agent: *\nDisallow: /\n", { headers: { "Content-Type": "text/plain" } });

  if (!passwordSet(env)) {
    return html("Set a password", `<div class="card"><p class="error">This board has no password yet. In Cloudflare, open Workers &amp; Pages › your board (named when you deployed it) › Settings › Variables and Secrets, add a secret named BOARD_PASSWORD (at least 10 characters), then reload this page.</p></div>`, { status: 503 });
  }
  // Ringkeeper Connect's check before a write: its own key, not the page's cookie, and JSON both ways.
  if (path === "/grants/check") return checkWrite(request, env, url);
  const reported = /^\/grants\/checks\/([A-Za-z0-9_]{1,40})\/result$/.exec(path);
  if (reported) return reportResult(request, env, url, reported[1]);
  if (request.method === "POST" && !sameOrigin(request)) return new Response("This form must be sent from the board page.", { status: 403 });

  if (path === "/signin" && request.method === "POST") {
    const b = board(env);
    if (await b.signInLocked()) return signInPage("Too many wrong passwords. Wait 15 minutes, then try again.", 429);
    const form = await request.formData();
    const next = safeNext(form.get("next")) ?? "/";
    if (!(await samePassword(String(form.get("password") ?? ""), env.BOARD_PASSWORD))) {
      await b.wrongPassword();
      return signInPage("That password is wrong. Try again.", 400, next);
    }
    await b.rightPassword();
    return redirect(next, new Headers({ "Set-Cookie": setCookie(await makeSession(env.BOARD_PASSWORD)) }));
  }
  if (path === "/signout") return redirect("/", new Headers({ "Set-Cookie": clearCookie() }));

  const signedIn = await validSession(cookieValue(request, COOKIE), env.BOARD_PASSWORD);
  if (!signedIn) {
    // A phone message links straight to a debate: sign in right there, then open that page.
    const next = request.method === "GET" ? safeNext(path) : null;
    return next ? signInPage("", 200, next) : redirect("/");
  }

  const b = board(env);
  const notice = url.searchParams.get("done") === "test" ? "Test message sent. If your phone didn't get it, check the topic in the ntfy app." : url.searchParams.get("done") === "deleted" ? "Deleted." : "";
  if (path === "/" && request.method === "GET") return listPage(url.origin, await b.listView(), await b.topic(), notice);
  if (path === "/notify-test" && request.method === "POST") {
    await b.sendTest(url.origin);
    return redirect("/?done=test");
  }
  if (path === "/contexts" && request.method === "GET") return contextsPage(await b.contextsView(), notice);
  const del = path.match(/^\/contexts\/(\d+)\/delete$/);
  if (del && request.method === "POST") {
    await b.deleteContext(Number(del[1]));
    return redirect("/contexts?done=deleted");
  }

  if (path === "/approvals" && request.method === "GET") return approvalsPage(await b.grantsView(), notice);
  if (path === "/approvals/key" && request.method === "POST") return approvalsPage(await b.grantsView(), "", await b.newCheckKey());
  const g = path.match(/^\/grants\/(\d+)\/(approve|decline|revoke)$/);
  if (g && request.method === "POST") {
    const form = await request.formData();
    const back = safeNext(form.get("back")) ?? "/approvals";
    try {
      if (g[2] === "revoke") await b.revokeGrant(Number(g[1]), url.origin);
      else await b.decideWrite(Number(g[1]), g[2] === "approve", String(form.get("scope") ?? "once"), String(form.get("note") ?? ""), url.origin);
    } catch (e) {
      return approvalsPage(await b.grantsView(), "", "", e instanceof Error ? e.message : String(e));
    }
    return redirect(back);
  }

  const m = path.match(/^\/d\/(d[0-9a-f]{8})(\/live|\/stop|\/pause|\/resume|\/finalize|\/note|\/approve|\/decline)?$/);
  if (!m) return html("Not found", `<p>There is no such page. <a href="/">Back to your debates</a>.</p>`, { signedIn: true, status: 404 });
  const [, id, action] = m;
  if (request.method === "POST" && action && action !== "/live") {
    try {
      if (action === "/stop") await b.stop(id, url.origin);
      else if (action === "/pause") await b.pause(id, url.origin);
      else if (action === "/resume") await b.resume(id, url.origin);
      else if (action === "/finalize") await b.finalizeNow(id, url.origin);
      else if (action === "/note") await b.addComment(id, String((await request.formData()).get("text") ?? ""), url.origin);
      else await b.decide(id, action === "/approve", String((await request.formData()).get("note") ?? ""), url.origin);
    } catch (e) {
      const view = await b.debateView(id);
      if (!view) return redirect("/");
      return debatePage(view, e instanceof Error ? e.message : String(e));
    }
    return redirect(`/d/${id}`);
  }
  const view = await b.debateView(id);
  if (!view) return html("Not found", `<p>There is no debate with id ${id}. <a href="/">Back to your debates</a>.</p>`, { signedIn: true, status: 404 });
  if (action === "/live") return new Response(thread(view), { headers: { "Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-store" } });
  return debatePage(view);
}

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store" } });

/** POST /grants/check from Ringkeeper Connect, before every write in board_grant mode. A wrong key or a broken
 * request is refused, so Connect blocks the write (it fails closed). */
const bearer = (request: Request) => (request.headers.get("Authorization") ?? "").replace(/^Bearer\s+/i, "").trim();
const WRONG_KEY = "The check key is wrong or was replaced. Make a new one on the board's Approvals page and put it in Ringkeeper Connect.";

async function jsonBody(request: Request): Promise<Record<string, unknown> | null> {
  try {
    const body = await request.json();
    return body && typeof body === "object" && !Array.isArray(body) ? (body as Record<string, unknown>) : null;
  } catch {
    return null;
  }
}

async function checkWrite(request: Request, env: Ctx["env"], url: URL): Promise<Response> {
  if (request.method !== "POST") return json({ error: "Send the check as a POST with a JSON body." }, 405);
  const key = bearer(request);
  const req = await jsonBody(request);
  if (!req) return json({ error: "The body isn't a JSON object. Send client {id, name}, connection {id, name, env}, action, args_hash and, optionally, arguments_summary, purpose, debate_id and scope." }, 400);
  try {
    const answer = await board(env).checkWrite(key, req as never, url.origin);
    if (!answer) return json({ error: WRONG_KEY }, 401);
    return json(answer);
  } catch (e) {
    return json({ error: e instanceof Error ? e.message : String(e) }, 400);
  }
}

/** POST /grants/checks/<id>/result from Ringkeeper Connect after a write the board allowed: whether it ran. */
async function reportResult(request: Request, env: Ctx["env"], url: URL, checkId: string): Promise<Response> {
  if (request.method !== "POST") return json({ error: "Send the result as a POST with a JSON body." }, 405);
  const body = await jsonBody(request);
  if (!body) return json({ error: 'The body isn\'t a JSON object. Send {"ran": "ok"} or {"ran": "failed", "error": "what went wrong"}.' }, 400);
  try {
    const answer = await board(env).reportResult(bearer(request), checkId, body.ran, body.error, url.origin);
    if (answer === null) return json({ error: WRONG_KEY }, 401);
    if (answer === "unknown") return json({ error: "There is no check with that id." }, 404);
    if (answer === "not_allowed") return json({ error: "That check blocked the write, so there is nothing to report." }, 409);
    if (answer === "already") return json({ error: "That check's result was already reported." }, 409);
    return json({ recorded: true });
  } catch (e) {
    return json({ error: e instanceof Error ? e.message : String(e) }, 400);
  }
}

export default {
  fetch(request: Request, env: Env, ctx: ExecutionContext) {
    return providerFor(new URL(request.url).origin).fetch(request, env, ctx);
  },
} satisfies ExportedHandler<Env>;
