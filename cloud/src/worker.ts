// The worker program on the user's own computer asks the board for work here and posts the answer. It signs in with a
// worker key, which is tied to one seat of one session (made on the session page) or to one seat of a project's saved setup
// (made on the project page; it goes on from session to session): it can't lead, approve, or read anything else. The Python board answers the same calls the same way (src/board/server.py).
//
//   POST /worker/next  {"instance", "state": "idle|working|queued|limit|failed", "until": <unix seconds>, "have": "<step>",
//                       "commands": ["npm test"],  (what the owner allowed on that computer; needed in a project)
//                       "knows": "<session>"}  (the session its Claude Code conversation was last told about)
//     -> {"state": "work|wait|busy|over", "session", "title", "seat", "reason", "step", "turn", "context", "files",
//         "project", "commands", "approvals", "lasting"}  (the last four only in a project)
//   POST /worker/post  {"instance", "step", "content"}
//     -> {"status": "posted|already|rejected|moved|busy", "message"}
import type { WorkerAnswer, WorkerPosted, WorkerReport } from "./core";

export type WorkerBoard = {
  workerNext(key: string, instance: string, report: WorkerReport, base: string): Promise<WorkerAnswer | null>;
  workerPost(key: string, instance: string, step: string, content: string, base: string): Promise<WorkerPosted | null>;
};

const BODY_LIMIT = 300_000;
const WRONG_KEY = "This worker key is wrong or was replaced. Make a new one on the project page (Setup) or the session page (Seats), and add it to the worker again.";
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), {
  status, headers: { "Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store" },
});

export async function workerCall(request: Request, path: string, board: WorkerBoard, base: string): Promise<Response> {
  if (request.method !== "POST") return json({ error: "Send this as a POST with a JSON body." }, 405);
  const key = (request.headers.get("Authorization") ?? "").replace(/^Bearer\s+/i, "").trim();
  if (Number(request.headers.get("content-length") ?? 0) > BODY_LIMIT) return json({ error: "That answer is too long for the board." }, 413);
  let body: Record<string, unknown>;
  try {
    const got = await request.json();
    if (!got || typeof got !== "object" || Array.isArray(got)) throw new Error("not an object");
    body = got as Record<string, unknown>;
  } catch {
    return json({ error: "The body isn't a JSON object." }, 400);
  }
  const text = (name: string) => (typeof body[name] === "string" ? (body[name] as string) : "");
  const answer = path === "/worker/next"
    ? await board.workerNext(key, text("instance"), { state: text("state"), until: Number(body.until) > 0 ? Number(body.until) * 1000 : undefined, have: text("have") || undefined, commands: body.commands, knows: typeof body.knows === "string" ? body.knows : undefined }, base)
    : await board.workerPost(key, text("instance"), text("step"), text("content"), base);
  return answer ? json(answer) : json({ error: WRONG_KEY }, 401);
}
