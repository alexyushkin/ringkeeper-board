import { DurableObject } from "cloudflare:workers";
import { BoardCore } from "./core";
import type { ContextArgs, Message, OpenArgs, Value } from "./core";
import type { App } from "./rules";

export { DEFAULT_ROUNDS, ROUNDS_CAP } from "./core";
export type { DebateView, SavedContext } from "./core";

const NTFY = "https://ntfy.sh";
const CHECK_EVERY = 60_000;

/** Pushes a message to the board's private ntfy topic. A message that fails is logged and never stops a debate. */
export async function push(topic: string, m: Message): Promise<void> {
  const body = {
    topic, title: m.subject.slice(0, 250), message: (m.body.trim() || m.subject).slice(0, 3500),
    tags: [m.urgent ? "warning" : "speech_balloon"], priority: m.urgent ? 4 : 3,
    ...(m.link ? { click: m.link, actions: [{ action: "view", label: "Open the board", url: m.link }] } : {}),
  };
  try {
    const r = await fetch(NTFY, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    if (!r.ok) console.log(`Could not send "${m.subject}" to the phone: ntfy answered ${r.status}.`);
  } catch (e) {
    console.log(`Could not send "${m.subject}" to the phone: ${e instanceof Error ? e.message : e}`);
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
    this.core = new BoardCore(sql);
  }

  /** Sends what the last call queued for the phone, and keeps the reminder timer running while debates go on. */
  private async after<T>(result: T): Promise<T> {
    const out = this.core.outbox.splice(0);
    if (out.length && (this.env as unknown as Record<string, string>).NTFY_OFF !== "1") {
      const topic = this.core.topic();
      await Promise.all(out.map((m) => push(topic, m)));
    }
    if (this.core.hasActive() && (await this.ctx.storage.getAlarm()) == null) await this.ctx.storage.setAlarm(Date.now() + CHECK_EVERY);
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
  join(caller: App, id: string, project: string, chat: string, base: string) { return this.run(base, () => this.core.join(caller, id, project, chat)); }
  waitForTurn(caller: App, id: string, base: string) { return this.run(base, () => this.core.waitForTurn(caller, id)); }
  postTurn(caller: App, id: string, content: string, base: string) { return this.run(base, () => this.core.postTurn(caller, id, content)); }
  getStatus(id: string, base: string) { return this.run(base, () => this.core.getStatus(id)); }
  getConclusion(id: string, base: string) { return this.run(base, () => this.core.getConclusion(id)); }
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
  decide(id: string, approve: boolean, note: string, base: string) { return this.run(base, () => this.core.decide(id, approve, note)); }
  deleteContext(id: number) { return this.core.deleteContext(id); }
  topic() { return this.core.topic(); }
  async sendTest(base: string): Promise<void> {
    this.core.useBase(base);
    await push(this.core.topic(), { subject: "Ringkeeper Board test", body: "Phone notifications work. You'll get a message when a debate finishes or needs you.", link: base, urgent: false });
  }

  // --- sign-in ---
  signInLocked() { return this.core.signInLocked(); }
  wrongPassword() { return this.core.wrongPassword(); }
  rightPassword() { return this.core.rightPassword(); }
}
