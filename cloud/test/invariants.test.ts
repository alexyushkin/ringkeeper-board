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
import type { Message, Sql } from "../src/core";
import { BoardError } from "../src/rules";
import type { App } from "../src/rules";
import { neverPairs } from "../src/transitions";
import { envMismatch, stamp } from "../src/grants";

const SHARED = new URL("../../shared/", import.meta.url);
const present = existsSync(new URL("scenarios.json", SHARED));
type Step = Record<string, any>; // eslint-disable-line @typescript-eslint/no-explicit-any
const shared = present ? JSON.parse(readFileSync(new URL("scenarios.json", SHARED), "utf8")) : { texts: {}, scenarios: [] };
const TEXTS: Record<string, string> = shared.texts;
const CLIENT: { id: string; name: string } = shared.client ?? { id: "", name: "" };
const CONNECTIONS: Record<string, string> = shared.connections ?? {};
const SCENARIOS: { name: string; boards: string[]; repeat?: number; steps: Step[] }[] = shared.scenarios.filter((s: { boards: string[] }) => s.boards.includes("cloud"));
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

  constructor(seed: number) {
    this.seed = seed * 7919 + 17;
    // The clock moves a millisecond every time it is read, so a write and a revocation are always ordered.
    this.core = new BoardCore(memory(), () => ++this.t);
    this.core.useBase("https://board.example.test");
    this.core.onTransition = (id, from, to) => this.changes.push([id, from, to]);
  }

  private random(): number {
    this.seed = (this.seed * 1103515245 + 12345) % 2147483648;
    return this.seed / 2147483648;
  }

  /** What the Durable Object does after every call: send what waits in the outbox. */
  private flush(): void {
    for (const item of this.core.dueOutbox()) {
      this.sent.push(item);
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
    if (step.open) {
      const text = c.openDebate(step.app, { title: `Debate ${step.open}`, brief: BRIEF, mode: step.mode, maxRounds: step.rounds, project: step.project, chat: step.chat });
      const id = text.match(/(d[0-9a-f]{8}) started/)![1];
      this.debates[step.open] = id;
      this.seats[step.open] = { debate: id, app: step.app, handle: this.handleIn(text) };
      return text;
    }
    if (step.join) {
      const id = this.debates[step.debate];
      const text = c.join(step.app, id, step.project ?? "", step.chat ?? "");
      this.seats[step.join] = { debate: id, app: step.app, handle: this.handleIn(text) };
      return text;
    }
    const label = step.post ?? step.wait ?? step.get_conclusion;
    if (label) {
      const seat = this.seats[label];
      const id = step.debate ? this.debates[step.debate] : seat.debate;
      if (step.post) return c.postTurn(seat.app, id, TEXTS[step.text], seat.handle);
      if (step.wait) return c.waitForTurn(seat.app, id, 0, seat.handle);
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
    if (step.save_context) return c.saveContext(this.seats[step.save_context].app, { name: step.name, summary: TEXTS[step.text] });
    if (step.advance_minutes) return ((this.t += step.advance_minutes * 60_000), null);
    if (step.check) return (c.check(), null);
    throw new Error(`step not supported on the cloud board: ${JSON.stringify(step)}`);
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
    if (want.turns !== undefined) expect(turns.length, where).toBe(want.turns);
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
    for (const [label, n] of Object.entries(want.results_delivered ?? {})) {
      for (const r of turns.filter((t) => t.kind === "result")) {
        expect(this.core.deliveries(id).filter((x) => x.resultId === `result:${r.id}` && x.target === this.target(label)).length, `${where} result ${r.id}`).toBe(n);
      }
    }
  }

  grantInvariants(): void {
    checkGrants(this.core.allGrants(), this.core.allChecks());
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
        expect(x.message, where).toContain(`Approved ${stamp(g.grantedAt!)}`);
        if (g.revokedAt != null && g.revokedAt < x.createdAt) expect(x.message, where).toContain(`Revoked ${stamp(g.revokedAt)}`);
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
        const board = new Board(run);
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
