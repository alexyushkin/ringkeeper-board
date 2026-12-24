// The runner, a program in the user's own account on their computer, runs the commands they approved. It signs in with
// a runner key (made on the project page), which works for one project: it can't approve, read sessions or change a
// list. The board tells it what is approved; it never gets a command it didn't offer itself. The Python board answers
// the same calls the same way (src/board/server.py).
//
//   POST /runner/next   {"actions": [{"name", "command"}]}
//     -> {"state": "run|wait", "project", "reason", "id", "action", "command", "commit", "revision", "session", "title", "approved_by", "approved_at"}
//   POST /runner/start  {"id", "command", "commit", "revision"}  -> {"state": "go|no", "reason"}; "go" uses the approval up
//   POST /runner/done   {"id", "outcome": "ok|failed|unknown|not_run|refused", "code", "reason"}  -> {"state": "recorded|already|not_started|unknown"}
import type { RunnerAnswer } from "./core";

export type RunnerBoard = {
  runnerNext(key: string, actions: unknown, base: string): Promise<RunnerAnswer | null>;
  runnerStart(key: string, id: number, command: string, commit: string, revision: string, base: string): Promise<{ state: string; reason?: string } | null>;
  runnerDone(key: string, id: number, outcome: string, code: number | null, reason: string, base: string): Promise<{ state: string } | null>;
};

export const RUNNER_PATHS = ["/runner/next", "/runner/start", "/runner/done"];
const BODY_LIMIT = 50_000;
const WRONG_KEY = "This runner key is wrong or was replaced. Make a new one on the project page and add it to the runner again.";
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), {
  status, headers: { "Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store" },
});

export async function runnerCall(request: Request, path: string, board: RunnerBoard, base: string): Promise<Response> {
  if (request.method !== "POST") return json({ error: "Send this as a POST with a JSON body." }, 405);
  const key = (request.headers.get("Authorization") ?? "").replace(/^Bearer\s+/i, "").trim();
  if (Number(request.headers.get("content-length") ?? 0) > BODY_LIMIT) return json({ error: "That is too long for the board." }, 413);
  let body: Record<string, unknown>;
  try {
    const got = await request.json();
    if (!got || typeof got !== "object" || Array.isArray(got)) throw new Error("not an object");
    body = got as Record<string, unknown>;
  } catch {
    return json({ error: "The body isn't a JSON object." }, 400);
  }
  const text = (name: string) => (typeof body[name] === "string" ? (body[name] as string) : "");
  const id = Number.isInteger(body.id) ? (body.id as number) : 0;
  try {
    const answer = path === "/runner/next" ? await board.runnerNext(key, body.actions, base)
      : path === "/runner/start" ? await board.runnerStart(key, id, text("command"), text("commit"), text("revision"), base)
        : await board.runnerDone(key, id, text("outcome"), Number.isInteger(body.code) ? (body.code as number) : null, text("reason"), base);
    return answer ? json(answer) : json({ error: WRONG_KEY }, 401);
  } catch (e) {
    return json({ error: e instanceof Error ? e.message : String(e) }, 400);
  }
}
