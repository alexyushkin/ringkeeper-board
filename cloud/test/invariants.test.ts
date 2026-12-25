// Handoff invariants on the cloud board, from shared/scenarios.json (the Python board runs the same file). After
// every scenario, on top of its own checks: each finished result reached each seat at most once and only seats
// of its own debate, the done notification went out at most once, and no status change ever went from paused,
// waiting or stopped to done (or out of stopped). The shared files live outside this folder; a copy deployed
// with the Deploy to Cloudflare button doesn't have them, so these tests are skipped there.
import { createHash } from "node:crypto";
import { existsSync, readFileSync } from "node:fs";
import { DatabaseSync } from "node:sqlite";
import { describe, expect, it } from "vitest";
import { BoardCore, NOTIFY } from "../src/core";
import { beforeTasks } from "./older";
import type { Message, Sql } from "../src/core";
import { BoardError } from "../src/rules";
import type { App } from "../src/rules";
import { neverPairs } from "../src/transitions";
import { boardPages } from "../src/pages";
import type { BoardApi } from "../src/pages";
import { asResult, asResultAsync } from "../src/result";
import { makeSession } from "../src/session";
import { OWNER_ID } from "../src/team";
import { approvedLine, envMismatch, revokedLine } from "../src/grants";

const SHARED = new URL("../../shared/", import.meta.url);
const present = existsSync(new URL("scenarios.json", SHARED));
type Step = Record<string, any>; // eslint-disable-line @typescript-eslint/no-explicit-any
const shared = present ? JSON.parse(readFileSync(new URL("scenarios.json", SHARED), "utf8")) : { texts: {}, scenarios: [] };
const TEXTS: Record<string, string> = shared.texts;
const CLIENT: { id: string; name: string } = shared.client ?? { id: "", name: "" };
const CONNECTIONS: Record<string, string> = shared.connections ?? {};
const SCENARIOS: { name: string; boards: string[]; repeat?: number; steps: Step[] }[] = shared.scenarios.filter((s: { boards: string[] }) => s.boards.includes("cloud"));
const WORKS = "## Tested\n- Opened it and tried every page.\n\n## Failed\nnone\n\n## Not tested\nnone\n";
const PASSWORD = "board-test-password";
const ORIGIN = "https://board.example.test";
const NEVER = neverPairs();

/** Canonical JSON (keys sorted, no spaces), as Ringkeeper Connect hashes a call's arguments. */
export function canonical(v: unknown): string {
  if (Array.isArray(v)) return `[${v.map(canonical).join(",")}]`;
  if (v && typeof v === "object") return `{${Object.keys(v).sort().map((k) => `${JSON.stringify(k)}:${canonical((v as Record<string, unknown>)[k])}`).join(",")}}`;
  return JSON.stringify(v);
}
const argsHash = (args: unknown) => createHash("sha256").update(canonical(args ?? {})).digest("hex");

const BRIEF = {
  summary: "A made-up garage door company wants more calls from its website. It gets 40 visits a day and 2 calls a week.",
  goal: "Pick one change to test first and say why.",
  decisions_so_far: ["none yet"],
  open_questions: ["Which change brings the most calls for the least work?"],
  constraints: ["Budget under $500"],
};

function memory(): Sql {
  const db = new DatabaseSync(":memory:");
  return (q, ...args) => db.prepare(q).all(...(args as never[])) as Record<string, never>[];
}

class Board {
  t = 1_000_000;
  core: BoardCore;
  sent: Message[] = [];
  changes: [string, string, string][] = [];
  seats: Record<string, { debate: string; app: App; handle: string }> = {};
  debates: Record<string, string> = {};
  private seed: number;
  /** Team rooms: web sessions ("owner", or a teammate's label), invite links, and every email that went out. */
  cookies: Record<string, string> = {};
  links: Record<string, string> = {};
  emails: { to: string; subject: string; body: string }[] = [];
  api: BoardApi;

  private sql: Sql;

  /** rounds: the Python board has none yet, so these scenarios end with their last task. Without rounds a session here is
   * one from before them and must do exactly that. */
  constructor(seed: number, private rounds = true) {
    this.seed = seed * 7919 + 17;
    // The clock moves a millisecond every time it is read, so a write and a revocation are always ordered.
    this.sql = memory();
    this.core = new BoardCore(this.sql, () => ++this.t);
    this.core.useBase("https://board.example.test");
    this.core.onTransition = (id, from, to) => this.changes.push([id, from, to]);
    // The board page's view of the board: what the Durable Object exposes, on the core directly.
    const c = this.core;
    const mail = async (to: string, subject: string, body: string) => { this.emails.push({ to, subject, body }); return ""; };
    this.api = {
      signInLocked: () => c.signInLocked(), wrongPassword: () => c.wrongPassword(), rightPassword: () => c.rightPassword(),
      sessionOk: (u: number, at: number) => c.sessionOk(u, at), isTeammate: (u: number) => c.isTeammate(u), myClients: (u: number) => c.myClients(u),
      listView: (u: number) => c.listView(u), topic: () => c.topic(), sendTest: () => true, contextsView: (u: number) => c.contextsView(u),
      deleteContextAs: (u: number, id: number) => asResult(() => c.pageDeleteContext(u, id)), grantsViewAs: (u: number) => c.grantsView(u),
      newCheckKey: () => c.newCheckKey(),
      decideWriteAs: (u: number, id: number, a: boolean, sc: string, n: string) => asResult(() => c.pageDecideWrite(u, id, a, sc, n)),
      revokeAs: (u: number, id: number) => asResult(() => c.pageRevoke(u, id)), debateView: (id: string, u: number) => c.debateView(id, u),
      comment: (u: number, id: string, t: string) => asResult(() => c.pageComment(u, id, t)),
      control: (u: number, id: string, a: "stop") => asResult(() => c.pageControl(u, id, a)),
      decideSteps: (u: number, id: string, a: boolean, n: string) => asResult(() => c.pageDecide(u, id, a, n)),
      setDirectAs: (u: number, id: string, k: string, m: string, ps: number[]) => asResult(() => c.pageSetDirect(u, id, k, m, ps)),
      sendOnAs: (u: number, id: string, n: number, k: string) => asResult(() => c.pageSendOn(u, id, n, k)),
      person: (u: number) => c.person(u), clients: () => c.clients(), teamView: (id: number) => c.teamView(id),
      addClient: (by: number, n: string) => asResult(() => c.addClient(by, n)), renameClient: (by: number, id: number, n: string) => asResult(() => c.renameClient(by, id, n)),
      invite: (by: number, id: number, e: string, n: string, r: string) => asResultAsync(() => c.invite(by, id, e, n, r)),
      setRole: (by: number, id: number, u: number, r: string) => asResult(() => c.setRole(by, id, u, r)),
      remove: (by: number, id: number, u: number) => asResult(() => c.remove(by, id, u)),
      signInFor: (by: number, id: number, u: number) => asResultAsync(() => c.signInFor(by, id, u)),
      signInLink: (e: string) => c.signInLink(e), linkInfo: (t: string) => c.linkInfo(t),
      useLink: (t: string, k: "invite") => asResultAsync(() => c.useLink(t, k)),
      updatePerson: (u: number, f: Record<string, string>) => asResult(() => c.updatePerson(u, f)), email: mail,
    };
  }

  /** Fill in {A} (a debate), {pending:A} and {grant:A} (its newest waiting or granted write; {pending:} for one outside
   * any debate), {client:Name}, {user:label} and {context:Name}. */
  private path(raw: string): string {
    return raw.replace(/\{([^}]*)\}/g, (_, inner: string) => {
      const [kind, arg] = inner.includes(":") ? [inner.slice(0, inner.indexOf(":")), inner.slice(inner.indexOf(":") + 1)] : ["", inner];
      if (!kind) return this.debates[arg];
      if (kind === "pending" || kind === "grant") {
        const debateId = this.debates[arg] ?? "";
        const gs = this.core.allGrants().filter((g) => g.connection && g.debateId === debateId && g.state === (kind === "pending" ? "pending" : "granted"));
        if (!gs.length) throw new Error(`no ${kind} write for ${arg}`);
        return String(gs[gs.length - 1].id);
      }
      if (kind === "client") return String(this.core.clientForName(arg));
      if (kind === "user") return String(this.core.members(null, null, false).find((m) => m.email === `${arg}@example.com`)!.userId);
      if (kind === "context") return String(this.core.contextsView().find((x) => x.name === arg)!.id);
      throw new Error(raw);
    });
  }

  /** One request to the board's page routes as `who`, the way the browser sends it. */
  async web(who: string, method: string, path: string, form?: Record<string, string | string[]>): Promise<{ status: number; body: string }> {
    if (who === "owner" && !this.cookies.owner) this.cookies.owner = await makeSession(PASSWORD, this.t);
    const headers = new Headers({ "Content-Type": "application/x-www-form-urlencoded" });
    if (this.cookies[who]) headers.set("Cookie", `__Host-board=${this.cookies[who]}`);
    const request = new Request(ORIGIN + path, { method, headers, body: method === "POST" ? new URLSearchParams(Object.entries(form ?? {}).flatMap(([k, v]) => [v].flat().map((x) => [k, x]))).toString() : undefined });
    const res = await boardPages(request, this.api, PASSWORD, new URL(request.url), true, () => this.t);
    const cookie = res.headers.get("Set-Cookie")?.match(/__Host-board=([^;]*)/);
    if (cookie && cookie[1]) this.cookies[who] = cookie[1];
    return { status: res.status, body: await res.text() };
  }

  private workers: Record<string, { key: string; step: string }> = {};

  private async webStep(step: Step): Promise<string> {
    const who = step.web ?? step.comment ?? step.accept ?? step.send_on ?? step.by ?? "owner";
    let method = step.method ?? "GET";
    let path = step.path;
    let form = step.form;
    if (step.comment) [method, path, form] = ["POST", `/d/{${step.debate}}/comment`, { text: TEXTS[step.text] ?? step.text }];
    if (step.accept) [method, path, form] = ["POST", `/join/${this.links[who]}`, {}];
    if (step.direct) {
      // Who can direct a seat, and Send it on, as the page's buttons send them.
      const people = (step.people ?? []).map((p: string) => this.path(`{user:${p}}`));
      [method, path, form] = ["POST", `/d/{${step.direct}}/seat/${this.keyOf(step.direct, step.seat)}/direct`, { mode: step.mode, person: people }];
    }
    if (step.send_on) {
      const said = this.core.debateView(this.debates[step.debate])!.comments.find((c) => c.authorId != null && c.text.includes(step.text))!;
      [method, path, form] = ["POST", `/d/{${step.debate}}/comment/${said.id}/send`, { seat: this.keyOf(step.debate, step.seat) }];
    }
    const { status, body } = await this.web(who, method, this.path(path), form);
    const where = JSON.stringify(step);
    // Signed out (removed, or never signed in): this board shows the sign-in page in place of the page asked for.
    if (step.expect_signed_out) expect(status === 200 && body.includes('action="/signin"'), `${where} ${status}`).toBe(true);
    else if (step.expect_status !== undefined) expect(status, `${where} ${body.slice(0, 400)}`).toBe(step.expect_status);
    else if (status >= 400) throw new Error(`${where} answered ${status}: ${body.slice(0, 400)}`);
    for (const words of step.expect_text ?? []) expect(body, where).toContain(words);
    for (const words of step.expect_no_text ?? []) expect(body, where).not.toContain(words);
    return body;
  }

  private keyOf(debate: string, label: string): string {
    return this.core.debateView(this.debates[debate])!.seats.find((x) => x.label === label)!.key;
  }

  private async invite(step: Step): Promise<string> {
    const label: string = step.invite;
    const cid = this.core.clientForName(step.client);
    const { status, body } = await this.web("owner", "POST", `/team/${cid}/invite`, { name: step.name ?? label, email: `${label}@example.com`, role: step.role });
    expect(status, body.slice(0, 400)).toBe(200);
    this.links[label] = body.match(/\/join\/([0-9a-f]{64})/)![1];
    if (step.accept !== false) {
      const r = await this.web(label, "POST", `/join/${this.links[label]}`);
      expect(r.status, r.body.slice(0, 400)).toBe(303);
    }
    return body;
  }

  private random(): number {
    this.seed = (this.seed * 1103515245 + 12345) % 2147483648;
    return this.seed / 2147483648;
  }

  /** What the Durable Object does after every call: send what waits in the outbox. */
  private flush(): void {
    for (const item of this.core.dueOutbox()) {
      if (item.channel === "email") this.emails.push({ to: item.to, subject: item.subject, body: item.body });
      else this.sent.push(item);
      this.core.outboxSent(item);
    }
  }

  async do(step: Step): Promise<void> {
    if (step.parallel) {
      await Promise.all(step.parallel.map(async (sub: Step) => {
        await new Promise((r) => setTimeout(r, this.random() * 30 + (sub.delay_ms ?? 0)));
        await this.do(sub);
      }));
      return;
    }
    if (step.expect && typeof step.expect === "object") return this.check(step.expect);
    let text: string | null = null;
    let error: string | null = null;
    try {
      text = await this.act(step);
    } catch (e) {
      if (!(e instanceof BoardError)) throw e;
      error = e.message;
    }
    this.flush();
    if ("expect_error" in step) expect(error?.toLowerCase() ?? "", JSON.stringify({ step, text })).toContain(step.expect_error.toLowerCase());
    else if (error && !step.may_fail) throw new Error(`${JSON.stringify(step)} was refused: ${error}`);
    if (typeof step.expect === "string") expect(text ?? "", JSON.stringify(step)).toContain(step.expect);
    if (step.expect_not) expect(text ?? "", JSON.stringify(step)).not.toContain(step.expect_not);
    for (const words of step.expect_also ?? []) expect(text ?? "", JSON.stringify(step)).toContain(words);
  }

  private handleIn(text: string): string {
    const m = text.match(/handle for d[0-9a-f]{8}: (h-[0-9a-f]{10})/);
    if (!m) throw new Error(`no handle in: ${text}`);
    return m[1];
  }

  private async act(step: Step): Promise<string | null> {
    const c = this.core;
    if (step.invite) return this.invite(step);
    if (step.web || step.comment || step.accept || step.direct || step.send_on) return this.webStep(step);
    if (step.reads) {
      // Everything the board gives this seat: its turn or wait, the status, the files list, and the running sessions.
      const s = this.seats[step.reads];
      return [await c.waitForTurn(s.app, s.debate, 0, s.handle), c.getStatus(s.debate), c.listFiles(s.debate, undefined, s.app, s.handle), c.listDebates(undefined)].join("\n");
    }
    if (step.read_context) return c.readContext(step.read_context, undefined);
    if (step.as_me) {
      const s = this.seats[step.as_me];
      return c.postAsMe(s.app, s.debate, s.handle, step.words, step.to ?? "");
    }
    if (step.comments_burst) {
      for (let i = 0; i < step.comments_burst; i++) await this.webStep({ comment: step.by, debate: step.debate, text: `${step.text} ${i + 1}` });
      return null;
    }
    if (step.open) {
      const otherApp = step.other_app === "claude" ? "claude" : step.other_app === "chatgpt" ? "gpt" : undefined;
      const text = c.openDebate(step.app, { title: `Debate ${step.open}`, brief: BRIEF, mode: step.mode, maxRounds: step.rounds, project: step.project, chat: step.chat, client: step.client, otherApp, otherLabel: step.other_label });
      const id = text.match(/(d[0-9a-f]{8}) started/)![1];
      this.debates[step.open] = id;
      if (!this.rounds) {
        const { rounds: _, ...before } = c.debateView(id)!.debate.settings;
        this.sql("UPDATE debates SET settings_json = ? WHERE id = ?", JSON.stringify(before), id);
      }
      this.seats[step.open] = { debate: id, app: step.app, handle: this.handleIn(text) };
      return text;
    }
    if (step.join) {
      const id = this.debates[step.debate];
      const text = c.join(step.app, id, step.project ?? "", step.chat ?? "", "", step.seat ?? "");
      this.seats[step.join] = { debate: id, app: step.app, handle: this.handleIn(text) };
      return text;
    }
    const label = step.post ?? step.wait ?? step.get_conclusion;
    if (label) {
      const seat = this.seats[label];
      const id = step.debate ? this.debates[step.debate] : seat.debate;
      if (step.post) {
        const said = await c.postTurn(seat.app, id, TEXTS[step.text], seat.handle);
        // With rounds, the lead's test follows the last task and finds nothing wrong (rounds.test.ts covers the rest).
        return /next you test the real product/.test(said) ? c.postTurn(seat.app, id, WORKS, seat.handle) : said;
      }
      if (step.wait && !step.wait_seconds) return c.waitForTurn(seat.app, id, 0, seat.handle);
      if (step.wait) {
        // A wait that holds: the board sleeps in real time, so the test clock moves meanwhile, four times as fast,
        // so a slow machine can't hold the wait past the test's time limit (a comment 300 ms in still lands inside it).
        const moving = setInterval(() => { this.t += 20; }, 5);
        try {
          return await c.waitForTurn(seat.app, id, step.wait_seconds, seat.handle);
        } finally {
          clearInterval(moving);
        }
      }
      return c.getConclusion(id, seat.handle);
    }
    const id = (key: string) => this.debates[step[key]];
    if (step.pause) return (c.pause(id("pause")), null);
    if (step.resume) return (c.resume(id("resume")), null);
    if (step.stop) return (c.stop(id("stop")), null);
    if (step.finalize_now) return (c.finalizeNow(id("finalize_now")), null);
    if (step.approve) return (c.decide(id("approve"), true), null);
    if (step.decline) return (c.decide(id("decline"), false), null);
    if (step.extend) return c.extend(id("extend"), step.rounds ?? 1, step.note ?? "");
    // Multi-seat: the seat tools from the named chat, and the Owner's buttons on the session page.
    const sw = (x: Record<string, boolean> = {}) => ({ givesWork: x.gives_out_work, mustPass: x.must_pass_results, seesEveryVersion: x.sees_every_version, runsOnItsOwn: x.runs_on_its_own });
    if (step.add_seat) {
      const seat = this.seats[step.add_seat];
      const app = step.app === "chatgpt" ? "gpt" : step.app === "person" ? "person" : "claude";
      return c.addSeat(seat.app, seat.debate, seat.handle, { app, label: step.label, job: step.job, switches: sw(step.switches), person: step.person, usersWords: step.users_words });
    }
    if (step.set_seat_job) {
      const seat = this.seats[step.set_seat_job];
      return c.setSeatJob(seat.app, seat.debate, seat.handle, step.seat, step.job, sw(step.switches), step.users_words, step.who_can_direct ?? "");
    }
    if (step.set_my_job) {
      const seat = this.seats[step.set_my_job];
      return c.setMyJob(seat.app, seat.debate, seat.handle, step.job ?? "", step.who_can_direct ?? "");
    }
    if (step.worker_key) {
      const seat = c.debateView(this.debates[step.debate])!.seats.find((s) => s.label === step.seat)!;
      this.workers[step.worker_key] = { key: await c.makeWorkerKey(OWNER_ID, this.debates[step.debate], seat.key), step: "" };
      return null;
    }
    if (step.worker_next) {
      const w = this.workers[step.worker_next];
      const got = (await c.workerNext(w.key, step.pc, { state: step.state, have: step.have ? w.step : undefined }))!;
      if (got.step) w.step = got.step;
      return `${got.state}: ${got.reason ?? got.turn ?? ""}`;
    }
    if (step.worker_post) {
      const w = this.workers[step.worker_post];
      const got = (await c.workerPost(w.key, step.pc, w.step, TEXTS[step.text]))!;
      return `${got.status}: ${got.message}`;
    }
    if (step.share) {
      // share_file from the named chat: a text file, by name, into its session.
      const seat = this.seats[step.share];
      return c.shareFile(seat.app, { debateId: seat.debate, name: step.name, text: TEXTS[step.text] ?? step.text, handle: seat.handle }, { imageBytes: 5 * 1024 * 1024, totalBytes: 1024 * 1024 * 1024 });
    }
    if (step.accept_anyway) return (c.pageAcceptAnyway(OWNER_ID, id("accept_anyway"), step.note ?? ""), null);
    if (step.send_back) return (c.pageSendBack(OWNER_ID, id("send_back"), step.note ?? ""), null);
    if (step.page_check) return c.pageCheckAs(OWNER_ID, id("page_check"), step.verdict, step.notes, step.changes ?? "");
    // The cloud board never runs a seat on its own, like the desktop app: nothing to switch.
    if (step.board === "live_only") return null;
    if (step.migrate) return (this.backToV5(), null);
    if (step.write) {
      // A fake Ringkeeper Connect in board_grant mode: it asks the board, and an allowed check is a write that ran.
      const connection: Record<string, string> = { id: step.connection, name: CONNECTIONS[step.connection] ?? step.connection };
      if (step.env) connection.env = step.env;
      const answer = c.checkWrite({ client: step.client ?? CLIENT, connection, action: step.action, args_hash: argsHash(step.args), arguments_summary: canonical(step.args ?? {}),
        purpose: step.purpose, scope: step.scope, debate_id: step.debate ? this.debates[step.debate] : undefined });
      if (step.no_grant) expect([answer.allowed, answer.grant_id], JSON.stringify(step)).toEqual([false, null]);
      // After a write that ran, Connect reports how it went; a blocked one has nothing to report.
      if (answer.allowed) expect(c.reportResult(answer.check_id, step.fails ? "failed" : "ok", step.fails ?? "")).toBe("recorded");
      else expect(c.reportResult(answer.check_id, "ok", "")).toBe("not_allowed");
      return answer.message;
    }
    if (step.approve_write || step.decline_write) {
      const g = this.pendingWrite(this.debates[step.approve_write ?? step.decline_write] ?? "", step);
      return (c.decideWrite(g.id, !!step.approve_write, step.scope ?? "once", step.note ?? ""), null);
    }
    if (step.revoke) {
      const mine = c.allGrants().filter((x) => x.debateId === (this.debates[step.revoke] ?? "") && x.state === "granted" && x.connection === step.connection && x.environment === (step.env ?? "production") && x.action === step.action);
      // The approval still in force, when there is one (an older one-time approval may be used up).
      const g = mine.find((x) => x.revokedAt == null && !(x.scope === "once" && x.usedAt != null)) ?? mine[0];
      if (!g) throw new Error(`no approval to revoke: ${JSON.stringify(step)}`);
      return (c.revokeGrant(g.id), null);
    }
    if (step.save_context) return c.saveContext(this.seats[step.save_context].app, { name: step.name, summary: TEXTS[step.text], client: step.client });
    if (step.advance_minutes) return ((this.t += step.advance_minutes * 60_000), null);
    if (step.check) return (c.check(), null);
    throw new Error(`step not supported on the cloud board: ${JSON.stringify(step)}`);
  }

  /** Turn the board back into version 5 (one seat per app in seats, reads in the comments' own columns, no seat ids),
   * then start the board again: it moves to the current version. */
  private backToV5(): void {
    const sql = this.sql;
    beforeTasks(sql);
    sql(`CREATE TABLE IF NOT EXISTS seats (debate_id TEXT NOT NULL, app TEXT NOT NULL, joined_at INTEGER, last_seen INTEGER, project TEXT NOT NULL DEFAULT '',
         chat TEXT NOT NULL DEFAULT '', link TEXT NOT NULL DEFAULT '', nudged_for INTEGER, handle TEXT, openai_session TEXT NOT NULL DEFAULT '',
         session_mismatches INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (debate_id, app))`);
    sql("DELETE FROM seats");
    sql(`INSERT INTO seats (debate_id, app, joined_at, last_seen, project, chat, link, nudged_for, handle, openai_session, session_mismatches)
         SELECT debate_id, key, joined_at, last_seen, project, chat, link, nudged_for, handle, openai_session, session_mismatches FROM session_seats`);
    for (const side of ["claude", "gpt"]) {
      sql(`UPDATE comments SET read_by_${side}_turn = (SELECT read_turn FROM comment_reads r WHERE r.comment_id = comments.id AND r.seat_key = ?),
           shown_${side}_at = (SELECT shown_at FROM comment_reads r WHERE r.comment_id = comments.id AND r.seat_key = ?)`, side, side);
    }
    sql("DELETE FROM session_seats");
    sql("DELETE FROM comment_reads");
    sql("UPDATE turns SET seat_id = NULL");
    sql("UPDATE debates SET partner = ''");
    sql("UPDATE meta SET value = '5' WHERE key = 'schema_version'");
    const onTransition = this.core.onTransition;
    this.core = new BoardCore(sql, () => ++this.t);
    this.core.useBase("https://board.example.test");
    this.core.onTransition = onTransition;
    expect(this.core.migrationNote()?.from).toBe(5);
  }

  private pendingWrite(debateId: string, step: Step) {
    // The newest request waiting for this write.
    const g = this.core.allGrants().filter((x) => x.debateId === debateId && x.state === "pending" && x.connection === step.connection && x.environment === (step.env ?? "production") && x.action === step.action).at(-1);
    if (!g) throw new Error(`no blocked write waiting: ${JSON.stringify(step)}`);
    return g;
  }

  private target(label: string): string {
    return label === "notify" ? NOTIFY : this.seats[label].handle;
  }

  check(want: Step): void {
    const id = this.debates[want.debate];
    const view = this.core.debateView(id)!;
    const d = view.debate;
    const turns = view.turns;
    const where = JSON.stringify(want);
    if (want.status) expect(d.status, where).toBe(want.status);
    if (want.status_in) expect(want.status_in, where).toContain(d.status);
    if (want.outcome) expect(d.outcome, where).toBe(want.outcome);
    if (want.status_text) expect(this.core.getStatus(id), where).toContain(want.status_text);
    if (want.status_text_not) expect(this.core.getStatus(id), where).not.toContain(want.status_text_not);
    if (want.turns !== undefined) expect(turns.filter((x) => x.kind !== "test").length, where).toBe(want.turns);
    if (want.conclusions !== undefined) expect(turns.filter((t) => t.kind === "conclusion").length, where).toBe(want.conclusions);
    if (want.signoffs !== undefined) expect(turns.filter((t) => t.kind === "signoff").length, where).toBe(want.signoffs);
    if (want.superseded !== undefined) expect(turns.filter((t) => t.superseded).length, where).toBe(want.superseded);
    for (const [words, n] of Object.entries(want.notifications ?? {})) {
      expect(this.sent.filter((m) => m.subject.includes(words) && m.subject.includes(`Debate ${want.debate}`)).length, `${where} ${words}`).toBe(n);
    }
    const writes = this.core.allGrants().filter((g) => g.debateId === id && g.connection);
    const pending = writes.filter((g) => g.state === "pending");
    if (want.pending_writes !== undefined) expect(pending.length, where).toBe(want.pending_writes);
    if (want.pending_env !== undefined) expect(pending[pending.length - 1]?.environment, where).toBe(want.pending_env);
    if (want.approve_off !== undefined) expect(!!envMismatch(pending[pending.length - 1]), where).toBe(want.approve_off);
    if (want.grants_live !== undefined) expect(writes.filter((g) => g.state === "granted" && g.revokedAt == null && !(g.scope === "once" && g.usedAt != null)).length, where).toBe(want.grants_live);
    if (want.writes_ran !== undefined) expect(this.core.allChecks().filter((x) => x.debateId === id && x.allowed).length, where).toBe(want.writes_ran);
    for (const [result, n] of Object.entries(want.results ?? {})) {
      expect(this.core.allChecks().filter((x) => x.debateId === id && x.result === result).length, `${where} ${result}`).toBe(n);
    }
    const finals = this.core.deliveries(id).filter((x) => /^(conclusion|outcome):/.test(x.resultId));
    if (want.final_results !== undefined) expect(new Set(finals.map((x) => x.resultId)).size, where).toBe(want.final_results);
    for (const [label, n] of Object.entries(want.delivered ?? {})) {
      expect(finals.filter((x) => x.target === this.target(label)).length, `${where} ${label}`).toBe(n);
    }
    if (want.delivered_only_to) {
      const allowed = new Set((want.delivered_only_to as string[]).map((l) => this.target(l)));
      for (const x of finals) expect(allowed.has(x.target), where).toBe(true);
    }
    const label = new Map(view.seats.map((x) => [x.key, x.label]));
    if (want.pending_checks) expect(view.pendingChecks.map((k) => label.get(k) ?? k).sort(), where).toEqual([...want.pending_checks].sort());
    const verdicts = turns.filter((t) => t.kind === "check").map((t) => t.sections.Verdict);
    if (want.check_verdicts) expect(verdicts, where).toEqual(want.check_verdicts);
    if (want.check_verdicts_sorted) expect([...verdicts].sort(), where).toEqual(want.check_verdicts_sorted);
    if (want.wait_reason_has) expect(d.waitReason, where).toContain(want.wait_reason_has);
    for (const [name, job] of Object.entries(want.seat_job ?? {})) expect(view.seats.find((x) => x.label === name)?.job, where).toBe(job);
    if (want.comment_text) expect(view.comments.some((x) => x.text.includes(want.comment_text)), where).toBe(true);
    const comments = view.comments.filter((x) => x.authorId != null);
    if (want.comments !== undefined) expect(comments.length, where).toBe(want.comments);
    if (want.held !== undefined) expect(view.heldCount, where).toBe(want.held);
    if (want.unanswered !== undefined) expect(comments.filter((x) => x.answeredTurn == null).length, where).toBe(want.unanswered);
    if (want.last_comment) {
      const last = comments[comments.length - 1];
      const by = new Map(turns.map((t) => [t.id, t.author]));
      if (want.last_comment.to) expect(last.addressedTo, where).toBe(want.last_comment.to);
      if (want.last_comment.answered_by) expect(by.get(last.answeredTurn ?? -1), where).toBe(want.last_comment.answered_by);
      if (want.last_comment.read_by) expect(Object.entries(last.readBy).filter(([, v]) => v != null).map(([k]) => k).sort(), where).toEqual([...want.last_comment.read_by].sort());
    }
    for (const [author, n] of Object.entries(want.replies_from ?? {})) {
      expect(turns.filter((t) => t.author === author && "Replies to comments" in t.sections).length, `${where} ${author}`).toBe(n);
    }
    for (const [author, words] of Object.entries(want.turn_text ?? {})) expect(turns.some((t) => t.author === author && t.content.includes(words as string)), where).toBe(true);
    for (const [label, n] of Object.entries(want.emails ?? {})) {
      expect(this.emails.filter((m) => m.to === `${label}@example.com` && !m.subject.startsWith("You're invited")).length, `${where} ${label}`).toBe(n);
    }
    for (const [label, n] of Object.entries(want.results_delivered ?? {})) {
      for (const r of turns.filter((t) => t.kind === "result")) {
        expect(this.core.deliveries(id).filter((x) => x.resultId === `result:${r.id}` && x.target === this.target(label)).length, `${where} result ${r.id}`).toBe(n);
      }
    }
  }

  /** A seat was never handed a message its sender couldn't direct it with, unless someone sent it on: a message is
   * shown or read, or held, never both. */
  directInvariants(): void {
    for (const r of this.sql("SELECT * FROM comment_reads WHERE held_at IS NOT NULL AND sent_at IS NULL")) {
      expect([r.shown_at, r.read_turn], `held message ${r.comment_id} reached ${r.seat_key}`).toEqual([null, null]);
    }
  }

  grantInvariants(): void {
    checkGrants(this.core.allGrants(), this.core.allChecks());
  }

  /** Every decision on a grant came from the Owner or an Approver of that session's client; no email quotes a comment or
   * a turn. */
  teamInvariants(): void {
    const members = this.core.members(null, null, false);
    for (const g of this.core.allGrants()) {
      if (g.state === "pending" || g.grantedByUser == null || g.grantedByUser === OWNER_ID) continue;
      const clientId = this.core.debateView(g.debateId)?.debate.clientId;
      expect(clientId, `a teammate decided approval ${g.id}, which has no session`).not.toBeNull();
      expect(members.some((m) => m.userId === g.grantedByUser && m.clientId === clientId && m.role === "Approver"), `approval ${g.id} was decided by someone who isn't the client's Approver`).toBe(true);
    }
    const said = Object.values(this.debates).flatMap((id) => {
      const v = this.core.debateView(id)!;
      return [...v.comments.filter((x) => x.authorId != null).map((x) => x.text), ...v.turns.map((t) => t.content)];
    });
    for (const m of this.emails) for (const words of said) expect(m.body + m.subject, m.subject).not.toContain(words.slice(0, 20));
  }

  invariants(): void {
    for (const [label, id] of Object.entries(this.debates)) {
      const rows = this.core.deliveries(id);
      const keys = rows.map((x) => `${x.resultId}|${x.target}`);
      expect(new Set(keys).size, `${id}: a result was delivered twice`).toBe(keys.length);
      const mine = new Set([...Object.values(this.seats).filter((s) => s.debate === id).map((s) => s.handle), NOTIFY]);
      for (const x of rows) expect(mine.has(x.target), `${id}: a result went to another debate's chat`).toBe(true);
      const done = this.sent.filter((m) => m.subject.includes(`Debate ${label}`) && /^(Debate|Tasks) done/.test(m.subject));
      const notified = rows.filter((x) => x.target === NOTIFY && /^(conclusion|outcome):/.test(x.resultId)).length;
      expect(done.length, `${id}: the done notification went out more than once`).toBeLessThanOrEqual(Math.max(1, notified));
    }
    this.grantInvariants();
    this.directInvariants();
    this.teamInvariants();
    const bad = this.changes.filter(([, a, b]) => NEVER.has(`${a}>${b}`));
    expect(bad, "forbidden status changes").toEqual([]);
  }
}

type GrantRow = { id: number; clientId: string; client: string; connection: string; environment: string; action: string; state: string; scope: string;
  grantedAt: number | null; revokedAt: number | null; argsHash: string; envFrom: string };
type CheckRow = { grantId: number | null; clientId: string; client: string; connection: string; environment: string; action: string; argsHash: string;
  allowed: boolean; message: string; createdAt: number };

export function checkGrants(grants: GrantRow[], checks: CheckRow[]): void {
  const byId = new Map(grants.map((g) => [g.id, g]));
  const uses = new Map<number, number>();
  // The environment the board first saw for each connection, moved only by approving a write blocked for the change.
  const events = [
    ...checks.map((x) => ({ at: x.createdAt, check: x })),
    ...grants.filter((g) => g.state === "granted" && g.envFrom).map((g) => ({ at: g.grantedAt!, repin: g })),
  ].sort((a, b) => a.at - b.at);
  const pins = new Map<string, string>();
  for (const e of events) {
    if ("repin" in e && e.repin) {
      pins.set(`${e.repin.clientId}|${e.repin.connection}`, e.repin.environment);
      continue;
    }
    const x = (e as { check: CheckRow }).check;
    const where = JSON.stringify(x);
    const key = `${x.clientId}|${x.connection}`;
    if (!pins.has(key)) pins.set(key, x.environment);
    if (x.allowed) {
      // No write ever runs without a live grant that matches client id, connection id, environment and action,
      // and for a once-only grant the arguments too; nor in another environment than the connection's pinned one.
      const g = byId.get(x.grantId ?? -1);
      expect(g, where).toBeTruthy();
      expect([g!.state, g!.clientId, g!.connection, g!.environment, g!.action], where).toEqual(["granted", x.clientId, x.connection, x.environment, x.action]);
      if (g!.scope === "once") expect(g!.argsHash, `${where} ran with other arguments than were approved`).toBe(x.argsHash);
      expect(x.environment, `${where} ran in an environment the board hadn't accepted for the connection`).toBe(pins.get(key));
      expect(g!.grantedAt! <= x.createdAt, `${where} ran before it was approved`).toBe(true);
      expect(g!.revokedAt == null || x.createdAt < g!.revokedAt, `${where} ran after the revocation`).toBe(true);
      if (g!.scope === "once") uses.set(g!.id, (uses.get(g!.id) ?? 0) + 1);
    } else {
      expect(x.grantId, where).toBeNull();
      // Every block quotes each approval of that action for the client, and its revocation.
      for (const g of grants.filter((y) => y.state === "granted" && y.clientId === x.clientId && y.action === x.action && (y.grantedAt ?? Infinity) < x.createdAt)) {
        expect(x.message, where).toContain(approvedLine(g));
        if (g.revokedAt != null && g.revokedAt < x.createdAt) expect(x.message, where).toContain(revokedLine(g));
      }
    }
  }
  for (const [id, n] of uses) expect(n, `once-only approval ${id} let ${n} writes run`).toBe(1);
}

describe.skipIf(!present)("shared handoff scenarios on the cloud board", () => {
  it("the board's copy of the status table matches shared/transitions.json", () => {
    expect(readFileSync(new URL("../src/transitions.json", import.meta.url), "utf8")).toBe(readFileSync(new URL("transitions.json", SHARED), "utf8"));
  });

  for (const scenario of SCENARIOS) {
    for (let run = 0; run < (scenario.repeat ?? 1); run++) {
      it(`${scenario.name} #${run}`, async () => {
        // Half of the runs have rounds. Ending at the task limit is only for sessions without them.
        const board = new Board(run, run % 2 === 0 && !scenario.steps.some((x) => x.expect?.outcome === "task_limit"));
        for (const [i, step] of scenario.steps.entries()) {
          try {
            await board.do(step);
          } catch (e) {
            throw new Error(`step ${i + 1} ${JSON.stringify(step)}: ${e instanceof Error ? e.message : e}`);
          }
        }
        board.invariants();
      });
    }
  }
});
