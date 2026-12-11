// Handoff invariants on the cloud board, from shared/scenarios.json (the Python board runs the same file). After
// every scenario, on top of its own checks: each finished result reached each seat at most once and only seats
// of its own debate, the done notification went out at most once, and no status change ever went from paused,
// waiting or stopped to done (or out of stopped). The shared files live outside this folder; a copy deployed
// with the Deploy to Cloudflare button doesn't have them, so these tests are skipped there.
import { existsSync, readFileSync } from "node:fs";
import { DatabaseSync } from "node:sqlite";
import { describe, expect, it } from "vitest";
import { BoardCore, NOTIFY } from "../src/core";
import type { Message, Sql } from "../src/core";
import { BoardError } from "../src/rules";
import type { App } from "../src/rules";
import { neverPairs } from "../src/transitions";

const SHARED = new URL("../../shared/", import.meta.url);
const present = existsSync(new URL("scenarios.json", SHARED));
type Step = Record<string, any>; // eslint-disable-line @typescript-eslint/no-explicit-any
const shared = present ? JSON.parse(readFileSync(new URL("scenarios.json", SHARED), "utf8")) : { texts: {}, scenarios: [] };
const TEXTS: Record<string, string> = shared.texts;
const SCENARIOS: { name: string; boards: string[]; repeat?: number; steps: Step[] }[] = shared.scenarios.filter((s: { boards: string[] }) => s.boards.includes("cloud"));
const NEVER = neverPairs();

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
    this.core = new BoardCore(memory(), () => this.t);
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
    if (step.advance_minutes) return ((this.t += step.advance_minutes * 60_000), null);
    if (step.check) return (c.check(), null);
    throw new Error(`step not supported on the cloud board: ${JSON.stringify(step)}`);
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
    const bad = this.changes.filter(([, a, b]) => NEVER.has(`${a}>${b}`));
    expect(bad, "forbidden status changes").toEqual([]);
  }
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
