import { DurableObject } from "cloudflare:workers";
import { createMcpHandler } from "agents/mcp/server";
import { BoardCore } from "./core";
import type { ContextArgs, FileLimits, Message, OpenArgs, OutboxItem, RoundArgs, ShareArgs, Switches, Value, WorkerReport } from "./core";
import { DEFAULT_IMAGE_MB, DEFAULT_TOTAL_MB, MB } from "./files";
import { createServer } from "./tools";
import { isAgent, missingHandle, requestInfo } from "./request";
import { asResult, asResultAsync } from "./result";
import { WEBHOOK_GIVE_UP, sendWebhook, webhookSettings } from "./webhook";
export type { PageResult } from "./result";
import type { CheckRequest } from "./grants";
import { BoardError } from "./rules";
import type { App } from "./rules";
import type { SeatIn, SetupTexts } from "./setup";

export { DEFAULT_ROUNDS, ROUNDS_CAP } from "./core";
export type { CheckAnswer, DebateView, SavedContext } from "./core";

const NTFY = "https://ntfy.sh";
/** The chat tools take at most 4 MB per call (the MCP library's limit for today's apps). A bigger call gets a plain answer. */
const MCP_BODY_LIMIT = 4 * 1024 * 1024;
const TOO_BIG = "That call is more than 4 MB, so the board couldn't take it. An image sent as data_base64 can be up to about 3 MB. " +
  "For a bigger one: in ChatGPT pass the image itself as file, or ask the user to drop it into the Files panel on the session page (up to the board's image limit).";
const CHECK_EVERY = 60_000;

/** Pushes a message to the board's private ntfy topic. Returns false when it didn't go through. */
export async function push(topic: string, m: Message): Promise<boolean> {
  const body = {
    topic, title: m.subject.slice(0, 250), message: (m.body.trim() || m.subject).slice(0, 3500),
    tags: [m.urgent ? "warning" : "speech_balloon"], priority: m.urgent ? 4 : 3,
    ...(m.link ? { click: m.link, actions: [{ action: "view", label: "Open the board", url: m.link }] } : {}),
  };
  try {
    const r = await fetch(NTFY, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    if (!r.ok) console.log(`Could not send "${m.subject}" to the phone: ntfy answered ${r.status}.`);
    return r.ok;
  } catch (e) {
    console.log(`Could not send "${m.subject}" to the phone: ${e instanceof Error ? e.message : e}`);
    return false;
  }
}

type Mail = { send(message: unknown): Promise<void> };
type Mailer = { EMAIL?: Mail; EMAIL_FROM?: string };

/** One email through Cloudflare's Email Sending (the send_email binding). On the free plan it reaches only addresses
 * verified in Email Routing; to anyone else it fails, and the board page shows the link to copy instead. Returns ""
 * when it went, or the problem in plain words. */
export async function sendEmail(env: Mailer, to: string, subject: string, body: string, link: string): Promise<string> {
  if (!env.EMAIL || !env.EMAIL_FROM) return "This board has no email set up, so copy the link and send it yourself.";
  try {
    const { EmailMessage } = await import("cloudflare:email");
    const id = `<${crypto.randomUUID()}@${env.EMAIL_FROM.split("@")[1] ?? "board"}>`;
    const raw = [`From: Ringkeeper Board <${env.EMAIL_FROM}>`, `To: ${to}`, `Subject: ${subject.replace(/[\r\n]+/g, " ").slice(0, 200)}`,
      `Message-ID: ${id}`, `Date: ${new Date().toUTCString()}`, "MIME-Version: 1.0", "Content-Type: text/plain; charset=utf-8", "", `${body}\n\n${link}\n`].join("\r\n");
    await env.EMAIL.send(new EmailMessage(env.EMAIL_FROM, to, raw));
    return "";
  } catch (e) {
    console.log(`Could not email "${subject}": ${e instanceof Error ? e.message : e}`);
    return "The email didn't go out. On the free plan Cloudflare only sends to addresses verified in Email Routing. Copy the link and send it yourself.";
  }
}

/**
 * The board's storage: one instance per board, so every change is in one place and a chat waiting for its
 * turn is woken the moment the other side posts. The logic lives in BoardCore.
 */
export class Board extends DurableObject<Env> {
  private core: BoardCore;

  constructor(ctx: DurableObjectState, env: Env) {
    super(ctx, env);
    // Bytes go to SQLite as an ArrayBuffer of their own length.
    const sql = (q: string, ...args: Value[]) => ctx.storage.sql.exec(q, ...(args.map((a) => (a instanceof Uint8Array ? a.slice().buffer : a)) as SqlStorageValue[])).toArray() as Record<string, Value>[];
    this.core = new BoardCore(sql, Date.now, (fn) => ctx.storage.transactionSync(fn));
    const most = Number((env as unknown as Record<string, string | undefined>).MAX_SEATS);
    if (most >= 2) this.core.maxSeats = Math.min(most, 12);
    // Queued whenever a URL is set, even a wrong one, so the Settings page can say what's wrong with it.
    this.core.webhookOn = webhookSettings(env) !== null;
  }

  /** A queued done webhook: sent, retried with the outbox's back-off, or dropped with the reason. */
  private async sendHook(item: OutboxItem, off: boolean): Promise<void> {
    const s = webhookSettings(this.env);
    if (off) return this.core.outboxSkipped(item, "Not sent (NTFY_OFF).");
    if (!s) return this.core.outboxSkipped(item, "No webhook sent: BOARD_WEBHOOK_URL isn't set any more.");
    if ("problem" in s) return this.core.outboxSkipped(item, s.problem);
    const problem = await sendWebhook(s, item);
    if (!problem) this.core.outboxSent(item);
    else if (item.attempts + 1 >= WEBHOOK_GIVE_UP) this.core.outboxSkipped(item, `Gave up on the webhook after ${WEBHOOK_GIVE_UP} tries: ${problem}`);
    else {
      console.log(`The done webhook for ${item.debateId} didn't go out: ${problem}`);
      this.core.outboxFailed(item, problem);
    }
  }

  private mcp?: { origin: string; handle: (request: Request, env: Env, ctx: ExecutionContext) => Promise<Response> };

  /** The chat tools, run here rather than in the Worker: showing images takes more computing time than the free plan
   * gives a Worker request (10 ms), and a Durable Object request may use much more. The Worker has already checked the
   * app's sign-in and passes what it said about itself in x-board-props; only the Worker can reach this. */
  async fetch(request: Request): Promise<Response> {
    let props: Record<string, unknown> = {};
    try { props = JSON.parse(request.headers.get("x-board-props") || "{}"); } catch { /* none */ }
    const origin = request.headers.get("x-board-origin") || new URL(request.url).origin;
    if (!this.mcp || this.mcp.origin !== origin) this.mcp = { origin, handle: createMcpHandler(() => createServer(origin, () => this)) };
    const ctx = { waitUntil: (p: Promise<unknown>) => this.ctx.waitUntil(p), passThroughOnException() {}, props } as unknown as ExecutionContext;
    const session = (request.headers.get("x-openai-session") ?? "").slice(0, 200);
    if (request.method === "POST" && Number(request.headers.get("content-length") ?? 0) > MCP_BODY_LIMIT) {
      let id: unknown = null;
      try { id = ((await request.json()) as { id?: unknown }).id ?? null; } catch { /* not JSON */ }
      return Response.json({ jsonrpc: "2.0", id, result: { content: [{ type: "text", text: TOO_BIG }], isError: true } });
    }
    return requestInfo.run({ openaiSession: session, agent: typeof props.agent === "string" }, () => this.mcp!.handle(request, this.env, ctx));
  }

  /** The file size limits: MAX_IMAGE_MB per image (default 5) and MAX_FILES_MB for all files together (default 1024). */
  limits(): FileLimits {
    const e = this.env as unknown as Record<string, string | undefined>;
    const n = (v: string | undefined, d: number) => (Number(v) > 0 ? Number(v) : d);
    return { imageBytes: n(e.MAX_IMAGE_MB, DEFAULT_IMAGE_MB) * MB, totalBytes: n(e.MAX_FILES_MB, DEFAULT_TOTAL_MB) * MB };
  }

  /** Sends what's waiting in the outbox (a failed one stays and is tried again later), and keeps the timer
   * running while debates go on or anything is still unsent. */
  private async after<T>(result: T): Promise<T> {
    const off = (this.env as unknown as Record<string, string>).NTFY_OFF === "1";
    const due = this.core.dueOutbox();
    if (due.length) {
      const topic = this.core.topic();
      for (const item of due) {
        if (item.channel === "email") {
          await this.sendQueued(item, off);
          continue;
        }
        if (item.channel === "webhook") {
          await this.sendHook(item, off);
          continue;
        }
        if (off || (await push(topic, item))) this.core.outboxSent(item);
        else this.core.outboxFailed(item, "ntfy did not accept it");
      }
    }
    if ((this.core.hasActive() || this.core.hasUnsent()) && (await this.ctx.storage.getAlarm()) == null) {
      await this.ctx.storage.setAlarm(Date.now() + CHECK_EVERY);
    }
    return result;
  }

  private async run<T>(base: string, fn: () => T | Promise<T>): Promise<T> {
    this.core.useBase(base);
    this.cleanUp();
    try {
      return await this.after(await fn());
    } catch (e) {
      await this.after(null);
      throw e;
    }
  }

  /** A queued team email: sent once, or kept with the reason (an unverified address won't start working by itself). */
  private async sendQueued(item: OutboxItem, off: boolean): Promise<void> {
    if (off || !item.to) {
      this.core.outboxSkipped(item, off ? "Not sent (NTFY_OFF)." : "No email address.");
      return;
    }
    const problem = await sendEmail(this.env as unknown as Mailer, item.to, item.subject, item.body, item.link);
    if (problem) this.core.outboxSkipped(item, problem);
    else this.core.outboxSent(item);
  }

  async alarm(): Promise<void> {
    this.core.check();
    this.cleanUp();
    await this.after(null);
  }

  /** The daily clean-up (core.dailyRetention): checked on every call, runs at most once a day. */
  private cleanUp(): void {
    try {
      this.core.dailyRetention(Number((this.env as unknown as Record<string, string>).RETENTION_DAYS ?? "") || undefined);
    } catch (e) {
      console.log(`The daily clean-up failed: ${e instanceof Error ? e.message : e}`);
    }
  }

  // --- chat tools ---
  openDebate(caller: App, a: OpenArgs, base: string) { return this.run(base, () => this.core.openDebate(caller, a)); }
  startRound(caller: App, a: RoundArgs, base: string) { return this.run(base, () => this.core.startRound(caller, a, isAgent())); }
  join(caller: App, id: string, project: string, chat: string, session: string, base: string, seat = "") { return this.run(base, () => this.core.join(caller, id, project, chat, session, seat)); }
  /** For calls that act as a seat: an agent has to say which one (missingHandle). */
  private asSeat<T>(handle: string, base: string, fn: () => T | Promise<T>): Promise<T> {
    const refuse = missingHandle(handle);
    return this.run(base, () => {
      if (refuse) throw new BoardError(refuse);
      return fn();
    });
  }
  waitForTurn(caller: App, id: string, handle: string, session: string, base: string) { return this.asSeat(handle, base, () => this.core.waitForTurn(caller, id, undefined, handle, session)); }
  postTurn(caller: App, id: string, content: string, handle: string, session: string, base: string) { return this.asSeat(handle, base, () => this.core.postTurn(caller, id, content, handle, session)); }
  getStatus(id: string, base: string) { return this.run(base, () => this.core.getStatus(id)); }
  getConclusion(id: string, handle: string, base: string) { return this.run(base, () => this.core.getConclusion(id, handle)); }
  addComment(id: string, text: string, base: string) { return this.run(base, () => this.core.addComment(id, text)); }
  extend(id: string, rounds: number, note: string, base: string) { return this.run(base, () => this.core.extend(id, rounds, note)); }
  listDebates(status: string | undefined, base: string) { return this.run(base, () => this.core.listDebates(status)); }
  saveContext(app: App | null, a: ContextArgs, base: string) { return this.run(base, () => this.core.saveContext(app, a)); }
  listContexts(search: string, app: App | undefined, base: string) { return this.run(base, () => this.core.listContexts(search, app)); }
  readContext(name: string, app: App | undefined, base: string) { return this.run(base, () => this.core.readContext(name, app)); }
  setMyJob(app: App, id: string, handle: string, job: string, base: string, direct = "") { return this.asSeat(handle, base, () => this.core.setMyJob(app, id, handle, job, direct)); }
  setSeatJob(app: App, id: string, handle: string, seat: string, job: string | undefined, sw: Switches, words: string, base: string, direct = "") {
    return this.asSeat(handle, base, () => this.core.setSeatJob(app, id, handle, seat, job, sw, words, direct));
  }
  addSeat(app: App, id: string, handle: string, a: Parameters<BoardCore["addSeat"]>[3], base: string) { return this.asSeat(handle, base, () => this.core.addSeat(app, id, handle, a)); }
  postAsMe(app: App, id: string, handle: string, words: string, to: string, base: string) { return this.asSeat(handle, base, () => this.core.postAsMe(app, id, handle, words, to)); }
  shareFile(app: App | null, a: ShareArgs, base: string) { return this.run(base, () => this.core.shareFile(app, a, this.limits())); }
  listFiles(debateId: string | undefined, context: string | undefined, base: string, app: App | null = null, handle = "") { return this.run(base, () => this.core.listFiles(debateId, context, app, handle)); }
  readFile(debateId: string | undefined, context: string | undefined, name: string, version: number, offset: number, part: number, base: string, app: App | null = null, handle = "") {
    return this.run(base, () => this.core.readFile(debateId, context, name, version, offset, part, app, handle));
  }
  compareVersions(debateId: string | undefined, context: string | undefined, name: string, from: number, to: number, base: string, app: App | null = null, handle = "") {
    return this.run(base, () => this.core.compareVersions(debateId, context, name, from, to, app, handle));
  }

  // --- board page, as a person (the Owner is user 1) ---
  listView(userId: number) { return this.core.listView(userId); }
  debateView(id: string, userId: number) { return this.core.debateView(id, userId); }
  contextsView(userId: number) { return this.core.contextsView(userId); }
  contextView(userId: number, id: number) { return asResult(() => this.core.pageContext(userId, id)); }
  comment(userId: number, id: string, text: string, base: string) { return this.run(base, () => asResult(() => this.core.pageComment(userId, id, text))); }
  control(userId: number, id: string, action: "stop" | "pause" | "resume" | "finalize", base: string) { return this.run(base, () => asResult(() => this.core.pageControl(userId, id, action))); }
  decideSteps(userId: number, id: string, approve: boolean, note: string, base: string, task = 0) { return this.run(base, () => asResult(() => this.core.pageDecide(userId, id, approve, note, task))); }
  decideWriteAs(userId: number, id: number, approve: boolean, scope: string, note: string, base: string) { return this.run(base, () => asResult(() => this.core.pageDecideWrite(userId, id, approve, scope, note))); }
  revokeAs(userId: number, id: number, base: string) { return this.run(base, () => asResult(() => this.core.pageRevoke(userId, id))); }
  deleteContextAs(userId: number, id: number) { return asResult(() => this.core.pageDeleteContext(userId, id)); }
  fileForPage(userId: number, fileId: number) { return asResult(() => this.core.fileForPage(userId, fileId)); }
  /** A file dropped on the session page: the form is read here, not in the Worker (a few MB of form takes more than its 10 ms). */
  async shareFileFromForm(userId: number, id: string, request: Request, base: string) {
    let form: FormData;
    try { form = await request.formData(); } catch { return { ok: false as const, kind: "invalid" as const, message: "Pick a file to add." }; }
    const file = form.get("file");
    if (!file || typeof file === "string") return { ok: false as const, kind: "invalid" as const, message: "Pick a file to add." };
    const name = String(form.get("name") ?? "").trim() || (file as File).name || "file";
    return this.shareFileAs(userId, id, name, new Uint8Array(await (file as File).arrayBuffer()), String(form.get("note") ?? ""), base);
  }
  shareFileAs(userId: number, id: string, name: string, bytes: Uint8Array, note: string, base: string) {
    return this.run(base, () => asResult(() => this.core.pageShareFile(userId, id, name, bytes, note, this.limits())));
  }
  deleteDebateAs(userId: number, id: string) { return asResult(() => this.core.pageDeleteDebate(userId, id)); }
  setSeatAs(userId: number, id: string, key: string, job: string, sw: Switches, base: string) { return this.run(base, () => asResult(() => this.core.pageSetSeat(userId, id, key, job, sw))); }
  setDirectAs(userId: number, id: string, key: string, mode: string, people: number[], base: string) { return this.run(base, () => asResult(() => this.core.pageSetDirect(userId, id, key, mode, people))); }
  sendOnAs(userId: number, id: string, commentId: number, key: string, base: string) { return this.run(base, () => asResult(() => this.core.pageSendOn(userId, id, commentId, key))); }
  undoJobAs(userId: number, id: string, key: string, base: string) { return this.run(base, () => asResult(() => this.core.pageUndoJob(userId, id, key))); }
  makeWorkerKeyAs(userId: number, id: string, key: string, base: string) { return this.run(base, () => asResultAsync(() => this.core.makeWorkerKey(userId, id, key))); }
  freeSeatAs(userId: number, id: string, key: string, base: string) { return this.run(base, () => asResult(() => this.core.pageFreeSeat(userId, id, key))); }
  removeWorkerAs(userId: number, id: string, key: string, base: string) { return this.run(base, () => asResult(() => this.core.pageRemoveWorker(userId, id, key))); }
  // --- the worker program on the user's computer (worker.ts) ---
  workerNext(key: string, instance: string, report: WorkerReport, base: string) { return this.run(base, () => this.core.workerNext(key, instance, report)); }
  workerPost(key: string, instance: string, step: string, content: string, base: string) { return this.run(base, () => this.core.workerPost(key, instance, step, content)); }
  // --- projects, and the runner on the user's computer (runner.ts) ---
  projectsAs(userId: number) { return asResult(() => this.core.pageProjects(userId)); }
  addProjectAs(userId: number, name: string, clientId: number | null) { return asResult(() => this.core.pageAddProject(userId, name, clientId)); }
  projectNowAs(userId: number, id: number) { return asResult(() => this.core.projectNow(userId, id)); }
  stopAllAs(userId: number, id: number, base: string) { return this.run(base, () => asResult(() => this.core.pageStopAll(userId, id))); }
  goOnAs(userId: number, id: number, session: string, base: string) { return this.run(base, () => asResult(() => this.core.pageGoOn(userId, id, session))); }
  projectViewAs(userId: number, id: number) { return asResult(() => this.core.projectView(userId, id)); }
  setListAs(userId: number, id: number, actionId: number, list: string, base: string) { return this.run(base, () => asResult(() => this.core.pageSetList(userId, id, actionId, list))); }
  addHandAs(userId: number, id: number, name: string) { return asResult(() => this.core.pageAddHand(userId, id, name)); }
  removeActionAs(userId: number, id: number, actionId: number, base: string) { return this.run(base, () => asResult(() => this.core.pageRemoveAction(userId, id, actionId))); }
  setProjectAs(userId: number, id: string, projectId: number, base: string) { return this.run(base, () => asResult(() => this.core.pageSetProject(userId, id, projectId))); }
  addSeatAs(userId: number, id: string, app: string, label: string, job: string, sw: Switches, base: string) { return this.run(base, () => asResult(() => this.core.pageAddSeat(userId, id, app, label, job, sw))); }
  saveTextsAs(userId: number, id: number, texts: Partial<SetupTexts>) { return asResult(() => this.core.pageSaveTexts(userId, id, texts)); }
  saveSeatAs(userId: number, id: number, seatId: string, seat: SeatIn, base: string) { return this.run(base, () => asResult(() => this.core.pageSaveSeat(userId, id, seatId, seat))); }
  dropSeatAs(userId: number, id: number, seatId: string, base: string) { return this.run(base, () => asResult(() => this.core.pageDropSeat(userId, id, seatId))); }
  makeSeatKeyAs(userId: number, id: number, seatId: string, base: string) { return this.run(base, () => asResultAsync(() => this.core.makeSeatKey(userId, id, seatId))); }
  removeSeatKeyAs(userId: number, id: number, seatId: string, base: string) { return this.run(base, () => asResult(() => this.core.pageRemoveSeatKey(userId, id, seatId))); }
  saveFromSessionAs(userId: number, id: string, base: string) { return this.run(base, () => asResult(() => this.core.pageSaveFromSession(userId, id))); }
  makeRunnerKeyAs(userId: number, id: number) { return asResultAsync(() => this.core.makeRunnerKey(userId, id)); }
  removeRunnerAs(userId: number, id: number) { return asResult(() => this.core.pageRemoveRunner(userId, id)); }
  runnerNext(key: string, actions: unknown, base: string) { return this.run(base, () => this.core.runnerNext(key, actions)); }
  runnerStart(key: string, id: number, command: string, commit: string, revision: string, base: string) { return this.run(base, () => this.core.runnerStart(key, id, command, commit, revision)); }
  runnerDone(key: string, id: number, outcome: string, code: number | null, reason: string, base: string) { return this.run(base, () => this.core.runnerDone(key, id, outcome, code, reason)); }
  acceptAnywayAs(userId: number, id: string, note: string, base: string, revision = "") { return this.run(base, () => asResult(() => this.core.pageAcceptAnyway(userId, id, note, revision))); }
  setRoundsAs(userId: number, id: string, rounds: number, base: string) { return this.run(base, () => asResult(() => this.core.pageSetRounds(userId, id, rounds))); }
  decideRoundAs(userId: number, id: string, more: boolean, round: number, base: string) { return this.run(base, () => asResult(() => this.core.pageDecideRound(userId, id, more, round))); }
  answerAs(userId: number, id: string, task: number, n: number, text: string, base: string) { return this.run(base, () => asResult(() => this.core.pageAnswer(userId, id, task, n, text))); }
  sendBackAs(userId: number, id: string, note: string, base: string, revision = "") { return this.run(base, () => asResult(() => this.core.pageSendBack(userId, id, note, revision))); }
  checkAs(userId: number, id: string, verdict: string, notes: string, changes: string, base: string, revision = "") { return this.run(base, () => asResult(() => this.core.pageCheckAs(userId, id, verdict, notes, changes, revision))); }
  leadPublishesAs(userId: number, id: string, on: boolean, base: string) { return this.run(base, () => asResult(() => this.core.pageLeadPublishes(userId, id, on))); }
  newSessionsPublish() { return this.core.newSessionsPublish(); }
  setNewSessionsPublish(userId: number, on: boolean) { return asResult(() => this.core.pageNewSessionsPublish(userId, on)); }
  grantsViewAs(userId: number) { return this.core.grantsView(userId); }

  // --- team rooms ---
  sessionOk(userId: number, issuedAt: number) { return this.core.sessionOk(userId, issuedAt); }
  isTeammate(userId: number) { return this.core.isTeammate(userId); }
  myClients(userId: number) { return this.core.myClients(userId); }
  person(userId: number) { return this.core.person(userId); }
  clients() { return this.core.clients(); }
  teamView(clientId: number) { return this.core.teamView(clientId); }
  addClient(by: number, name: string) { return asResult(() => this.core.addClient(by, name)); }
  renameClient(by: number, clientId: number, name: string) { return asResult(() => this.core.renameClient(by, clientId, name)); }
  invite(by: number, clientId: number, email: string, name: string, role: string) { return asResultAsync(() => this.core.invite(by, clientId, email, name, role)); }
  setRole(by: number, clientId: number, userId: number, role: string) { return asResult(() => this.core.setRole(by, clientId, userId, role)); }
  remove(by: number, clientId: number, userId: number) { return asResult(() => this.core.remove(by, clientId, userId)); }
  signInFor(by: number, clientId: number, userId: number) { return asResultAsync(() => this.core.signInFor(by, clientId, userId)); }
  signInLink(email: string) { return this.core.signInLink(email); }
  linkInfo(token: string) { return this.core.linkInfo(token); }
  useLink(token: string, kind: "invite" | "sign_in") { return asResultAsync(() => this.core.useLink(token, kind)); }
  updatePerson(userId: number, f: { name?: string; email?: string | null; notify?: string }) { return asResult(() => this.core.updatePerson(userId, f)); }
  email(to: string, subject: string, body: string, link: string) { return sendEmail(this.env as unknown as Mailer, to, subject, body, link); }
  stop(id: string, base: string) { return this.run(base, () => this.core.stop(id)); }
  pause(id: string, base: string) { return this.run(base, () => this.core.pause(id)); }
  resume(id: string, base: string) { return this.run(base, () => this.core.resume(id)); }
  finalizeNow(id: string, base: string) { return this.run(base, () => this.core.finalizeNow(id)); }
  decide(id: string, approve: boolean, note: string, base: string) { return this.run(base, () => this.core.decide(id, approve, note)); }
  deleteContext(id: number) { return this.core.deleteContext(id); }

  // --- approvals of writes ---
  /** Ringkeeper Connect's check before a write; refused (null) when the key is wrong. */
  async checkWrite(key: string, req: CheckRequest, base: string) {
    if (!(await this.core.checkKeyMatches(key))) return null;
    return this.run(base, () => this.core.checkWrite(req));
  }
  /** Connect's report of whether an allowed write ran; refused (null) when the key is wrong. */
  async reportResult(key: string, checkId: string, ran: unknown, error: unknown, base: string) {
    if (!(await this.core.checkKeyMatches(key))) return null;
    return this.run(base, () => this.core.reportResult(checkId, ran, error));
  }
  grantsView() { return this.core.grantsView(); }
  newCheckKey() { return this.core.newCheckKey(); }
  checkKeyMade() { return this.core.checkKeyMade(); }
  decideWrite(id: number, approve: boolean, scope: string, note: string, base: string) { return this.run(base, () => this.core.decideWrite(id, approve, scope, note)); }
  revokeGrant(id: number, base: string) { return this.run(base, () => this.core.revokeGrant(id)); }
  topic() { return this.core.topic(); }
  async sendTest(base: string): Promise<boolean> {
    this.core.useBase(base);
    return push(this.core.topic(), { subject: "Ringkeeper Board test", body: "Phone notifications work. You'll get a message when a debate finishes or needs you.", link: base, urgent: false });
  }

  // --- always-on agents (the Owner's Settings page, and /agent/mcp) ---
  /** The Settings page's agent keys card: the keys, and how the done webhook stands (never its token). */
  agentsView() {
    const s = webhookSettings(this.env);
    const webhook = !s ? { on: false, host: "", problem: "" } : "problem" in s ? { on: true, host: "", problem: s.problem } : { on: true, host: new URL(s.url).host, problem: "" };
    return { keys: this.core.agentKeys(), webhook, last: this.core.lastWebhook() };
  }
  makeAgentKey(name: string, side: string) { return asResultAsync(() => this.core.makeAgentKey(name, side)); }
  revokeAgentKey(id: number) { return this.core.revokeAgentKey(id); }
  agentKeyFor(key: string) { return this.core.agentKeyFor(key); }

  // --- sign-in ---
  signInLocked() { return this.core.signInLocked(); }
  wrongPassword() { return this.core.wrongPassword(); }
  rightPassword() { return this.core.rightPassword(); }
}
