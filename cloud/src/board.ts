import { DurableObject } from "cloudflare:workers";
import { BoardCore } from "./core";
import type { ContextArgs, Message, OpenArgs, Value } from "./core";
import type { CheckRequest } from "./grants";
import type { App } from "./rules";

export { DEFAULT_ROUNDS, ROUNDS_CAP } from "./core";
export type { CheckAnswer, DebateView, SavedContext } from "./core";

const NTFY = "https://ntfy.sh";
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

/**
 * The board's storage: one instance per board, so every change is in one place and a chat waiting for its
 * turn is woken the moment the other side posts. The logic lives in BoardCore.
 */
export class Board extends DurableObject<Env> {
  private core: BoardCore;

  constructor(ctx: DurableObjectState, env: Env) {
    super(ctx, env);
    const sql = (q: string, ...args: Value[]) => ctx.storage.sql.exec(q, ...(args as SqlStorageValue[])).toArray() as Record<string, Value>[];
    this.core = new BoardCore(sql, Date.now, (fn) => ctx.storage.transactionSync(fn));
  }

  /** Sends what's waiting in the outbox (a failed one stays and is tried again later), and keeps the timer
   * running while debates go on or anything is still unsent. */
  private async after<T>(result: T): Promise<T> {
    const off = (this.env as unknown as Record<string, string>).NTFY_OFF === "1";
    const due = this.core.dueOutbox();
    if (due.length) {
      const topic = this.core.topic();
      for (const item of due) {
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
    try {
      return await this.after(await fn());
    } catch (e) {
      await this.after(null);
      throw e;
    }
  }

  async alarm(): Promise<void> {
    this.core.check();
    await this.after(null);
  }

  // --- chat tools ---
  openDebate(caller: App, a: OpenArgs, base: string) { return this.run(base, () => this.core.openDebate(caller, a)); }
  join(caller: App, id: string, project: string, chat: string, session: string, base: string) { return this.run(base, () => this.core.join(caller, id, project, chat, session)); }
  waitForTurn(caller: App, id: string, handle: string, session: string, base: string) { return this.run(base, () => this.core.waitForTurn(caller, id, undefined, handle, session)); }
  postTurn(caller: App, id: string, content: string, handle: string, session: string, base: string) { return this.run(base, () => this.core.postTurn(caller, id, content, handle, session)); }
  getStatus(id: string, base: string) { return this.run(base, () => this.core.getStatus(id)); }
  getConclusion(id: string, handle: string, base: string) { return this.run(base, () => this.core.getConclusion(id, handle)); }
  addComment(id: string, text: string, base: string) { return this.run(base, () => this.core.addComment(id, text)); }
  extend(id: string, rounds: number, note: string, base: string) { return this.run(base, () => this.core.extend(id, rounds, note)); }
  listDebates(status: string | undefined, base: string) { return this.run(base, () => this.core.listDebates(status)); }
  saveContext(app: App | null, a: ContextArgs, base: string) { return this.run(base, () => this.core.saveContext(app, a)); }
  listContexts(search: string, app: App | undefined, base: string) { return this.run(base, () => this.core.listContexts(search, app)); }
  readContext(name: string, app: App | undefined, base: string) { return this.run(base, () => this.core.readContext(name, app)); }

  // --- board page ---
  listView() { return this.core.listView(); }
  debateView(id: string) { return this.core.debateView(id); }
  contextsView() { return this.core.contextsView(); }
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
  decideWrite(id: number, approve: boolean, scope: string, note: string, base: string) { return this.run(base, () => this.core.decideWrite(id, approve, scope, note)); }
  revokeGrant(id: number, base: string) { return this.run(base, () => this.core.revokeGrant(id)); }
  topic() { return this.core.topic(); }
  async sendTest(base: string): Promise<boolean> {
    this.core.useBase(base);
    return push(this.core.topic(), { subject: "Ringkeeper Board test", body: "Phone notifications work. You'll get a message when a debate finishes or needs you.", link: base, urgent: false });
  }

  // --- sign-in ---
  signInLocked() { return this.core.signInLocked(); }
  wrongPassword() { return this.core.wrongPassword(); }
  rightPassword() { return this.core.rightPassword(); }
}
