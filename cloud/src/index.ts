import { OAuthProvider } from "@cloudflare/workers-oauth-provider";
import type { OAuthHelpers } from "@cloudflare/workers-oauth-provider";
import { SCOPE, authorize } from "./signin";
import { APP_JS, html } from "./web";
import { sameOrigin } from "./session";
import { boardPages } from "./pages";
import type { BoardApi } from "./pages";
import { AGENT_PATH, agentMcp } from "./agent";
import type { AgentBoard } from "./agent";
import { workerCall } from "./worker";
import { RUNNER_PATHS, runnerCall } from "./runner";
import type { RunnerBoard } from "./runner";
import type { WorkerBoard } from "./worker";
import { APPLE_TOUCH_ICON, FAVICON_ICO, FAVICON_SVG } from "./icons";

export { Board } from "./board";

type Ctx = { env: Env & { OAUTH_PROVIDER: OAuthHelpers }; request: Request; url: URL };

// Tokens and links use the address the board is served at. That address is only known once Cloudflare
// serves the board, so the sign-in part and the tools are set up per address on first use.
const providers = new Map<string, OAuthProvider<Env>>();

function providerFor(origin: string): OAuthProvider<Env> {
  let provider = providers.get(origin);
  if (!provider) {
    provider = new OAuthProvider<Env>({
      apiRoute: "/mcp",
      apiHandler: {
        // The sign-in is checked here; the tools run in the board's storage (see Board.fetch).
        fetch: (request, env, ctx) => {
          const headers = new Headers(request.headers);
          headers.set("x-board-props", JSON.stringify((ctx as unknown as { props?: unknown }).props ?? {}));
          headers.set("x-board-origin", origin);
          return (env as Env).BOARD.getByName("main").fetch(new Request(request, { headers }));
        },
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
/** The board's icon, for browser tabs and phone home screens. */
const ICONS: Record<string, [() => string | Uint8Array, string]> = {
  "/favicon.svg": [() => FAVICON_SVG, "image/svg+xml"],
  "/favicon.ico": [FAVICON_ICO, "image/x-icon"],
  "/apple-touch-icon.png": [APPLE_TOUCH_ICON, "image/png"],
};
const passwordSet = (env: Env) => !!env.BOARD_PASSWORD && env.BOARD_PASSWORD.length >= 10;

/** Everything that isn't the chat tools: the sign-in page for apps, and the board page. */
async function site(request: Request, env: Ctx["env"]): Promise<Response> {
  const url = new URL(request.url);
  const path = url.pathname;
  if (path === "/authorize") return authorize(request, env);
  if (path === "/healthz") return new Response("ok", { headers: { "Content-Type": "text/plain" } });
  if (path === "/app.js") return new Response(APP_JS, { headers: { "Content-Type": "text/javascript; charset=utf-8", "Cache-Control": "max-age=300" } });
  const icon = ICONS[path];
  if (icon) return new Response(icon[0](), { headers: { "Content-Type": icon[1], "Cache-Control": "public, max-age=86400" } });
  if (path === "/robots.txt") return new Response("User-agent: *\nDisallow: /\n", { headers: { "Content-Type": "text/plain" } });

  if (!passwordSet(env)) {
    return html("Set a password", `<div class="card"><p class="error">This board has no password yet. In Cloudflare, open Workers &amp; Pages › your board (named when you deployed it) › Settings › Variables and Secrets, add a secret named BOARD_PASSWORD (at least 10 characters), then reload this page.</p></div>`, { status: 503 });
  }
  // Ringkeeper Connect's check before a write: its own key, not the page's cookie, and JSON both ways.
  if (path === "/grants/check") return checkWrite(request, env, url);
  const reported = /^\/grants\/checks\/([A-Za-z0-9_]{1,40})\/result$/.exec(path);
  if (reported) return reportResult(request, env, url, reported[1]);
  // The worker program on the user's computer: its own key, tied to one seat, and JSON both ways.
  if (path === "/worker/next" || path === "/worker/post") return workerCall(request, path, board(env) as unknown as WorkerBoard, url.origin);
  // The runner in the user's own account: its own key, tied to one project.
  if (RUNNER_PATHS.includes(path)) return runnerCall(request, path, board(env) as unknown as RunnerBoard, url.origin);
  if (request.method === "POST" && !sameOrigin(request)) return new Response("This form must be sent from the board page.", { status: 403 });

  const mail = env as unknown as { EMAIL?: unknown; EMAIL_FROM?: string };
  return boardPages(request, board(env) as unknown as BoardApi, env.BOARD_PASSWORD, url, !!mail.EMAIL && !!mail.EMAIL_FROM);
}

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store" } });

/** POST /grants/check from Ringkeeper Connect, before every write in board_grant mode. A wrong key or a broken
 * request is refused, so Connect blocks the write (it fails closed). */
const bearer = (request: Request) => (request.headers.get("Authorization") ?? "").replace(/^Bearer\s+/i, "").trim();
const WRONG_KEY = "The check key is wrong or was replaced. Make a new one on the board's Settings page and put it in Ringkeeper Connect.";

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
    const url = new URL(request.url);
    // Before the sign-in part: an agent signs in with its agent key, not the chat apps' sign-in.
    if (url.pathname === AGENT_PATH) return agentMcp(request, passwordSet(env), board(env) as unknown as AgentBoard, url.origin);
    return providerFor(url.origin).fetch(request, env, ctx);
  },
} satisfies ExportedHandler<Env>;
