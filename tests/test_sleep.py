"""The board's PC going to sleep. Pass rule for every scenario: nothing lost, nothing duplicated, no false failures,
no false stand-ins, and no status that's out of the table.

A fake clock jumps the way a real sleep does. Which clocks jump differs by system, so each run picks one of:
- "windows": the wall clock and the monotonic clock both jump on wake (Windows, checked on the owner's PC: Python
  3.12 reads GetTickCount64, 3.13+ QueryPerformanceCounter, and both count time asleep);
- "linux": the wall clock jumps and the monotonic clock doesn't count the sleep (CLOCK_MONOTONIC on Linux);
- "wsl": the monotonic clock jumps and the wall clock lags, catching up a few minutes after waking (the WSL2
  time-sync problem Docker Desktop's board can meet).
Each scenario runs 20 times with its own seed. No real CLI anywhere: a scripted agent stands in for claude -p and
codex exec, and one test runs the fake CLI through the real wait."""

from __future__ import annotations

import asyncio
import os
import random
import sys
import threading
import time
from pathlib import Path

import pytest

from board import debates, live, tools, transitions
from board.agents import AgentResult, _run, wait_awake
from board.config import Settings
from board.notify import LogNotifier, Notifiers
from board.runner import Runner
from board.server import RunnerLoop
from board.sleep import NOTIFY_AFTER, WAKE_GRACE, SleepWatch
from board.store import Store
from conftest import FAKE, GOOD_BRIEF
from fakes.fake_cli import answer

RUNS = 20
MODELS = ("windows", "linux", "wsl")
MIN = 60
HOUR = 3600
NETWORK = "API Error: Connection error. (fetch failed: getaddrinfo ENOTFOUND api.anthropic.com)"


class SleepClock:
    """A wall clock and a monotonic clock that move together while the PC is awake. doze() moves them the way a
    sleep does on the chosen system."""

    def __init__(self, model: str):
        self.model = model
        self.t = 1_800_000_000.0
        self.m = 50_000.0
        self.behind = 0.0  # wsl: how far the wall clock lags after waking
        self.catch_up_at: float | None = None  # wsl: the monotonic time the wall clock catches up
        self.up = 0.0  # awake seconds so far (what the tests count by: a sleep moves the clocks, not this)

    def __call__(self) -> float:
        return self.t

    def mono(self) -> float:
        return self.m

    def awake(self, seconds: float) -> None:
        self.t += seconds
        self.m += seconds
        self.up += seconds
        if self.catch_up_at is not None and self.m >= self.catch_up_at:
            self.t += self.behind
            self.behind, self.catch_up_at = 0.0, None

    def sleep(self, seconds: float) -> None:  # the runner's own waits are awake time
        self.awake(max(seconds, 0.001))

    def doze(self, seconds: float, lag: float = 120) -> None:
        if self.model == "windows":
            self.t += seconds
            self.m += seconds
        elif self.model == "linux":
            self.t += seconds
        else:
            self.m += seconds
            self.behind += seconds
            self.catch_up_at = self.m + lag


class Phone:
    """The ntfy app. While `down`, every send fails, as it does while the network comes back after waking."""

    name = "phone"

    def __init__(self):
        self.down = False
        self.got: list[tuple[str, str]] = []

    def send(self, subject, body, link=None, urgent=False):
        if self.down:
            raise ConnectionError("the network is not back yet")
        self.got.append((subject, body))


class ScriptedAgent:
    """Stands in for claude -p / codex exec. Each run takes some awake time (the heartbeat keeps beating), may
    sleep halfway, and ends the way its plan says. `slept` is what the real wait measures: the time asleep."""

    def __init__(self, board: Board, name: str):
        self.board, self.name = board, name
        self.plan: list[dict] = []

    def run(self, workdir: Path, prompt: str, timeout: int, log_path: Path, effort=None, mcp=None) -> AgentResult:
        p = self.plan.pop(0) if self.plan else {}
        b = self.board
        b.runs.append((self.name, p))
        context = (workdir / "CONTEXT.md").read_text(encoding="utf-8")
        b.awake(p.get("work", 2 * MIN))
        slept = 0.0
        if p.get("doze"):
            b.doze(p["doze"])
            slept = p["doze"]
            b.awake(p.get("after", 10))
        do = p.get("do", "ok")
        if do == "ok":
            return AgentResult("ok", text=answer({"do": "turn", "agree": p.get("agree", True), "issues": []},
                                                 context), slept=slept)
        if do == "bad":
            return AgentResult("ok", text="Looks good to me.", slept=slept)
        if do == "limit":
            return AgentResult("limit", error="You've hit your usage limit.", reset_at=b.clock() + p.get("reset", HOUR),
                               slept=slept)
        if do == "timeout":
            return AgentResult("failed", error="Claude did not finish within 20 minutes.", slept=slept)
        return AgentResult("failed", error=NETWORK if do == "network" else "Claude exited with code 1 and wrote no "
                           "turn.", slept=slept)


class Board:
    """One board on a fresh file, run the way RunnerLoop runs it, one loop pass at a time and without threads."""

    def __init__(self, tmp: Path, seed: int, model: str | None = None):
        self.rng = random.Random(seed)
        self.clock = SleepClock(model or self.rng.choice(MODELS))
        self.s = Settings(data_dir=tmp / "data", public_url="https://board.example")  # real timers: 15 min etc.
        self.store = Store(self.s.db_path, clock=self.clock)
        self.log = LogNotifier(self.s.data_dir / "notifications.log", echo=False)
        self.phone = Phone()
        self.notifier = Notifiers(self.log, self.phone, log=self.log)
        self.agents = {"claude": ScriptedAgent(self, "claude"), "gpt": ScriptedAgent(self, "gpt")}
        self.runner = Runner(self.store, self.s, self.agents, self.notifier, clock=self.clock, sleep=self.clock.sleep)
        self.runner.watch.mono = self.clock.mono
        self.runner.watch.save_every = 15 * MIN  # the real board saves its last beat every 30 seconds
        self.runner.watch.arm()
        self.watches = [self.runner.watch]  # every board process's heartbeat, each beating on its own thread
        self.loop = RunnerLoop(self.runner, self.store, workers=1)
        self.runs: list[tuple[str, dict]] = []
        self.changes: list[tuple[str, str, str, str]] = []
        self.most_at_once = 0
        real = self.store.transition

        def transition(debate_id, trigger, to=None, **kw):
            before = self.store.status_of(debate_id, kw.get("c"))
            after = real(debate_id, trigger, to, **kw)
            self.changes.append((debate_id, trigger, before, after))
            return after

        self.store.transition = transition

    # --- time ------------------------------------------------------------------------------

    def awake(self, seconds: float) -> None:
        """Awake time passing, with the heartbeat beating as its thread does (every 5 seconds on a real board; every
        minute here, still well inside the 2 minutes that would mean a sleep, so the tests run in reasonable time)."""
        while seconds > 0:
            step = min(60.0, seconds)
            self.clock.awake(step)
            for watch in self.watches:
                watch.beat()
            seconds -= step

    def doze(self, seconds: float) -> None:
        self.clock.doze(seconds, lag=self.rng.uniform(30, 240))

    # --- the runner loop -------------------------------------------------------------------

    def tick(self) -> list[str]:
        """One pass of the loop: what it picks runs to the end before the next pass."""
        picked = self.loop.pick()
        if self.loop.catching_up:
            assert len(picked) <= 1, ("caught up all at once", picked)
        for debate_id in picked:
            try:
                self.runner.step(debate_id)
            finally:
                with self.loop.lock:
                    self.loop.active.discard(debate_id)
        self.runner.flush_outbox()
        return picked

    def run_for(self, seconds: float, every: float = 30) -> None:
        """Run the loop for this much awake time. Stretches where nothing can happen (no live debate, nothing
        due, nothing queued) pass without ticking, so 20 runs of hours each stay quick."""
        end = self.clock.up + seconds
        while self.clock.up < end:
            self.tick()
            if self.clock.up < end:
                self.awake(min(max(every, self.idle_for()), end - self.clock.up))

    def idle_for(self) -> float:
        if self.store.live_debates() or self.loop.catching_up or self.store.due_outbox(self.clock() + 1e9):
            return 0.0
        if self.clock.catch_up_at is not None:  # the WSL wall clock jumps then: a real loop would see it at once
            return max(self.clock.catch_up_at - self.clock.m, 0.0) + 1
        waiting = [d.next_run_at for d in self.store.list_debates()
                   if d.mode == "handoff" and d.status in ("open", "running", "finalizing", "waiting_limit")]
        return max(min(waiting) - self.clock(), 0.0) if waiting else 1e9

    # --- debates ---------------------------------------------------------------------------

    def handoff(self, rounds: int = 2, title: str = "Night calls for Birchwood Bakery"):
        return debates.start_debate(self.store, self.s, title=title, brief=GOOD_BRIEF, max_rounds=rounds)

    def live_debate(self):
        tools.open_debate(self.store, self.s, title="Weekend phones for Larkspur Dental", brief=GOOD_BRIEF,
                          documents=None, invite=None, focus="", max_rounds=2, mode="live", client=None,
                          caller_app="gpt", notifier=self.notifier)
        d = self.store.list_debates()[0]
        live.join(self.store, self.s, "claude", d.id)
        return d

    # --- the pass rule ---------------------------------------------------------------------

    def check(self, failures_ok: bool = False, stand_ins_ok: bool = False) -> None:
        statuses = set(transitions.TABLE["statuses"])
        for debate_id, trigger, before, after in self.changes:  # no status that's out of the table
            assert before in transitions.TRIGGERS[trigger]["from"] and after in statuses, (trigger, before, after)
        for d in self.store.list_debates():
            assert d.status in statuses
            turns = self.store.turns(d.id)
            keys = [(t.round, t.author, t.kind) for t in turns]
            assert len(keys) == len(set(keys)), ("a turn stored twice", keys)  # nothing duplicated
            if not failures_ok:  # no false failures
                assert d.failures == 0 and d.status != "paused", (d.status, d.failures, d.last_error)
            if not stand_ins_ok:  # no false stand-ins
                assert not any(seat.stand_in for seat in self.store.seats(d.id).values())
        # Nothing lost, nothing sent twice: with the network back, every queued notification has gone out, once
        # to the log and once to the phone.
        self.phone.down = False
        self.runner.flush_outbox()
        items = [i for d in self.store.list_debates() for i in self.store.outbox(d.id)]
        assert all(i["sent_at"] for i in items), [i["subject"] for i in items if not i["sent_at"]]
        logged = [x for x in self.log.sent if x[0] != "Notification not sent"]
        for i in items:
            assert sum(subject == i["subject"] and body.startswith(i["body"]) for subject, body in logged) == 1, i
            assert self.phone.got.count((i["subject"], i["body"])) == 1, i


def boards(tmp_path):
    for run in range(RUNS):
        yield Board(tmp_path / f"run{run}", seed=run)


# --- 1. Sleep mid-CLI-turn -------------------------------------------------------------------------------------


def test_sleep_mid_cli_turn(tmp_path):
    for b in boards(tmp_path):
        d = b.handoff()
        cut_off = b.rng.random() < 0.5  # the CLI lost its connection, or finished once the network came back
        b.agents["claude"].plan = [{"doze": b.rng.uniform(5 * MIN, 8 * HOUR), "work": b.rng.uniform(10, 15 * MIN),
                                    "do": "network" if cut_off else "ok"}]
        b.tick()
        d = b.store.get_debate(d.id)
        if cut_off:
            assert d.status == "running" and d.failures == 0 and "cut off while the PC was asleep" in d.wait_reason
            assert d.next_run_at <= b.clock()  # tried again on the next tick
            b.tick()
        assert len(b.store.turns(d.id)) == 1 and b.store.get_debate(d.id).failures == 0
        assert [n[1] for n in b.store.sleep_notes(d.id)][0].startswith("Paused while the PC was asleep, ")
        b.run_for(2 * HOUR)
        assert b.store.get_debate(d.id).status == "done"
        b.check()


def test_the_real_wait_does_not_count_time_asleep(tmp_path, monkeypatch):
    """The fake CLI through the real wait: a 2-hour jump in the middle of a 1-second run neither times it out nor
    hides it; a run that really takes too long is still stopped."""
    for model in MODELS:
        offset = {"m": 0.0, "w": 0.0, "reads": 0}

        def mono():  # read first, at the start and at the end of each check; the PC sleeps during the 2nd
            offset["reads"] += 1
            if offset["reads"] == 4 and model in ("windows", "wsl"):
                offset["m"] += 2 * HOUR
            return time.monotonic() + offset["m"]

        def wall():
            if offset["reads"] >= 4 and model in ("windows", "linux"):
                offset["w"] = 2 * HOUR
            return time.time() + offset["w"]

        script = tmp_path / f"script-{model}.json"
        script.write_text('{"claude": [{"do": "hang", "seconds": 1}], "codex": []}')
        monkeypatch.setenv("FAKE_SCRIPT", str(script))
        monkeypatch.delenv("FAKE_CALLS", raising=False)
        import board.agents as agents

        monkeypatch.setattr(agents, "wait_awake", lambda p, t, stdin=None: wait_awake(p, t, stdin, step=0.2,
                                                                                    mono=mono, wall=wall))
        ran = _run([sys.executable, str(FAKE), "claude"], tmp_path, dict(os.environ), 10,
                   tmp_path / f"{model}.jsonl")
        assert ran.code == 0 and ran.slept > HOUR, (model, ran)
    monkeypatch.undo()
    script = tmp_path / "script-slow.json"
    script.write_text('{"claude": [{"do": "hang", "seconds": 30}], "codex": []}')
    monkeypatch.setenv("FAKE_SCRIPT", str(script))
    started = time.monotonic()
    ran = _run([sys.executable, str(FAKE), "claude"], tmp_path, dict(os.environ), 1,
               tmp_path / "slow.jsonl")
    assert ran.code is None and ran.slept == 0 and time.monotonic() - started < 20


# --- 2. Sleep between ticks ------------------------------------------------------------------------------------


def test_sleep_between_ticks(tmp_path):
    for b in boards(tmp_path):
        d = b.handoff()
        b.tick()  # round 1 proposer; the next turn is due in 15 minutes
        b.awake(b.rng.uniform(0, 10 * MIN))
        nap = b.rng.uniform(3 * MIN, 12 * HOUR)
        b.doze(nap)
        b.awake(5)
        assert b.store.sleeps(), "the sleep was not noticed"
        b.run_for(3 * HOUR)
        d = b.store.get_debate(d.id)
        kinds = [t.kind for t in b.store.turns(d.id)]
        assert d.status == "done" and kinds.count("conclusion") == 1 and kinds.count("signoff") == 1
        notes = b.store.sleep_notes(d.id)
        assert len(notes) == 1 and notes[0][1].startswith("Paused while the PC was asleep, ")
        transcript = (b.s.debates_dir / d.id / "transcript.md").read_text(encoding="utf-8")
        assert "Paused while the PC was asleep" in transcript
        phone = [x for x in b.phone.got if x[0] == "Your board's PC was asleep"]
        assert len(phone) == (1 if nap >= NOTIFY_AFTER else 0)
        if phone:
            assert "1 debate picked up where it left off." in phone[0][1]
        b.check()


# --- 3. A 2-hour sleep in a live debate ------------------------------------------------------------------------


def test_two_hour_sleep_in_a_live_debate(tmp_path):
    for b in boards(tmp_path):
        d = b.live_debate()
        live.post_turn(b.store, b.s, b.runner, "gpt", d.id, answer({"do": "turn", "agree": False}, ""))
        asyncio.run(live.wait_for_turn(b.store, b.s, "claude", d.id, wait=0, poll=0.01))  # Claude's chat checks
        before = b.rng.uniform(0, 2 * MIN)  # how long the chat had been writing when the PC slept
        b.run_for(before)
        b.doze(2 * HOUR)
        b.tick()
        assert not b.store.seats(d.id)["claude"].stand_in  # no stand-in because the clock jumped
        assert not any("stopped" in s for s, _ in b.phone.got)  # no reminder either, yet
        if b.rng.random() < 0.5:
            # The user says "continue the board debate" within a few minutes: the chat posts its turn.
            b.run_for(b.rng.uniform(0, 2 * MIN))
            out = live.post_turn(b.store, b.s, b.runner, "claude", d.id, answer({"do": "turn", "agree": False}, ""))
            assert out.startswith("Posted")
            b.run_for(5 * MIN)
            assert len(b.store.turns(d.id)) == 2 and not b.runs
            b.check()
        else:
            # The chat never comes back: one reminder after 3 awake minutes, a stand-in after 15, never sooner.
            # (Under WSL the minutes before the wall clock catches up count as asleep, so it can come later.)
            b.run_for(15 * MIN - before - 20)
            assert not b.store.seats(d.id)["claude"].stand_in and not b.runs
            assert sum("Your Claude chat stopped" in s for s, _ in b.phone.got) == 1
            b.run_for(6 * MIN)
            # The stand-in took Claude's turn (and keeps Claude's side: round 2 opens with Claude again).
            assert [t.author for t in b.store.turns(d.id)][:2] == ["gpt", "claude"] and b.runs
            b.check(stand_ins_ok=True)
        assert sum(s == "Your board's PC was asleep" for s, _ in b.phone.got) == 1


# --- 4. Sleep while waiting for a usage limit ------------------------------------------------------------------


def test_sleep_while_waiting_limit(tmp_path):
    for b in boards(tmp_path):
        d = b.handoff()
        still_limited = b.rng.random() < 0.3
        b.agents["claude"].plan = [{"do": "limit", "reset": HOUR}] + ([{"do": "limit", "reset": 2 * HOUR}]
                                                                       if still_limited else [])
        b.tick()
        assert b.store.get_debate(d.id).status == "waiting_limit"
        b.doze(b.rng.uniform(HOUR + 5 * MIN, 6 * HOUR))  # the reset passes while asleep
        b.run_for(5 * MIN)  # (under WSL the reset is reached once the wall clock catches up)
        d = b.store.get_debate(d.id)
        if still_limited:
            assert d.status == "waiting_limit" and d.failures == 0 and not b.store.turns(d.id)
        else:
            assert d.status == "running" and len(b.store.turns(d.id)) == 1
        b.run_for(4 * HOUR)
        assert b.store.get_debate(d.id).status == "done"
        b.check()


# --- 5. A queued notification ----------------------------------------------------------------------------------


def test_queued_notification_goes_out_once(tmp_path):
    for b in boards(tmp_path):
        d = b.handoff()
        b.phone.down = True
        b.store.enqueue(d.id, f"note:{d.id}", "Debate paused: Night calls", "Check the board.")
        b.runner.flush_outbox()  # the log got it; the phone didn't
        b.awake(b.rng.uniform(0, 30))
        b.doze(b.rng.uniform(3 * MIN, 9 * HOUR))
        b.awake(5)
        b.runner.flush_outbox()  # the network is still coming back: fails again, the log isn't sent it twice
        b.phone.down = b.rng.random() < 0.5
        b.run_for(b.rng.uniform(1, 20) * MIN)
        b.phone.down = False
        b.run_for(2 * HOUR)
        assert b.phone.got.count(("Debate paused: Night calls", "Check the board.")) == 1
        b.check()


# --- 6. A held lease -------------------------------------------------------------------------------------------


def second_process(b: Board, check_off: bool = False) -> tuple[Store, Runner]:
    """Another board process on the same file (`board run`, or the board started again), with its own
    heartbeat."""
    store = Store(b.s.db_path, clock=b.clock)
    runner = Runner(store, b.s, b.agents, b.notifier, clock=b.clock, sleep=b.clock.sleep)
    runner.watch.mono = b.clock.mono
    runner.watch.save_every = 15 * MIN
    runner.watch.arm(check_off)
    b.watches.append(runner.watch)
    return store, runner


def test_a_held_lease_is_never_stolen(tmp_path):
    for b in boards(tmp_path):
        d = b.handoff()
        other_store, other = second_process(b)
        assert b.store.acquire_lease(d.id, "first-process:step", 45 * MIN)  # a turn is running in this process
        b.awake(b.rng.uniform(0, 30 * MIN))
        b.doze(b.rng.uniform(50 * MIN, 10 * HOUR))  # longer than the lease, by the wall clock
        b.clock.awake(5)  # the other process wakes first: its own beat notices the sleep
        assert other.step(d.id).status == "busy"
        assert not other_store.acquire_lease(d.id, "live:claude", 1)  # a chat's wait_for_turn can't take it either
        b.awake(b.rng.uniform(0, 10 * MIN))
        assert other.step(d.id).status == "busy"
        b.store.release_lease(d.id, "first-process:step")  # the turn finished
        assert other.step(d.id).status == "stored"
        b.check()


def test_a_lease_of_a_process_that_died_while_off_runs_out(tmp_path):
    for b in boards(tmp_path):
        d = b.handoff()
        assert b.store.acquire_lease(d.id, "old-process:step", 45 * MIN)
        b.awake(b.rng.uniform(0, 10 * MIN))
        b.watches.remove(b.runner.watch)  # that process is gone; the board is off
        b.runner.watch.armed = False
        b.clock.t += b.rng.uniform(50 * MIN, 5 * HOUR)
        store, runner = second_process(b, check_off=True)  # the board starts again
        assert [x.kind for x in store.sleeps()] == ["off"]
        assert runner.step(d.id).status == "stored"  # the old lease ran out by the clock
        assert b.store.sleep_notes(d.id)[0][1].startswith("Paused while the board wasn't running, ")
        b.check()


# --- 7. Several debates overdue --------------------------------------------------------------------------------


def test_several_overdue_debates_catch_up_one_at_a_time(tmp_path):
    for b in boards(tmp_path):
        ids = [b.handoff(rounds=1, title=f"Debate {i} for Juniper Florists").id for i in range(b.rng.randint(3, 6))]
        for i in ids[: b.rng.randint(0, 2)]:
            b.agents["claude"].plan.append({"do": "limit", "reset": 20 * MIN})
        b.tick()
        b.run_for(b.rng.uniform(0, 4 * MIN))
        b.doze(b.rng.uniform(2 * HOUR, 10 * HOUR))  # everything comes due while asleep
        b.awake(5)
        assert b.loop.catching_up
        steps = 0
        for _ in range(40):  # 20 awake minutes; tick() fails if it ever runs two at once while catching up
            steps += len(b.tick())
            b.awake(30)
        assert not b.loop.catching_up and steps >= len(ids)
        b.run_for(6 * HOUR)
        assert all(b.store.get_debate(i).status == "done" for i in ids)
        b.check()


# --- 8. Sleep during finalizing --------------------------------------------------------------------------------


def test_sleep_during_finalizing(tmp_path):
    for b in boards(tmp_path):
        d = b.handoff(rounds=1)
        while b.store.get_debate(d.id).status != "finalizing":  # both turns of round 1
            b.tick()
            b.awake(5)
        from board.engine import next_step

        writer = next_step(b.store.get_debate(d.id), b.store.turns(d.id)).author
        b.agents[writer].plan = [{"doze": b.rng.uniform(5 * MIN, 8 * HOUR),
                                  "do": b.rng.choice(["ok", "network", "timeout"])}]
        b.run_for(HOUR)
        d = b.store.get_debate(d.id)
        kinds = [t.kind for t in b.store.turns(d.id)]
        assert d.status == "done" and kinds.count("conclusion") == 1 and kinds.count("signoff") == 1
        assert sum(s.startswith("Debate done:") for s, _ in b.phone.got) == 1
        b.check()


# --- 9. A real CLI error after a clean wake still counts -------------------------------------------------------


def test_a_real_error_after_a_clean_wake_still_counts(tmp_path):
    for b in boards(tmp_path):
        d = b.handoff()
        b.doze(b.rng.uniform(5 * MIN, 5 * HOUR))
        b.awake(WAKE_GRACE + 5 * MIN + b.rng.uniform(0, 25 * MIN))  # well awake (and the WSL clock caught up)
        b.agents["claude"].plan = [{"do": b.rng.choice(["crash", "network", "timeout"]), "work": 30}
                                   for _ in range(3)]
        b.tick()
        assert b.store.get_debate(d.id).failures == 1
        b.run_for(15 * MIN)
        d = b.store.get_debate(d.id)
        assert d.status == "paused" and d.failures == 3
        assert sum(s.startswith("Debate paused:") for s, _ in b.phone.got) == 1
        b.check(failures_ok=True)


def test_a_wrong_answer_format_right_after_waking_still_counts(tmp_path):
    for b in boards(tmp_path):
        d = b.handoff()
        b.agents["claude"].plan = [{"doze": b.rng.uniform(5 * MIN, 2 * HOUR), "do": "bad"}, {"do": "bad"}]
        b.tick()
        assert b.store.get_debate(d.id).failures == 1
        b.check(failures_ok=True)


# --- the pieces underneath -------------------------------------------------------------------------------------


def test_a_sleep_seen_twice_counts_once(tmp_path):
    store = Store(tmp_path / "board.db", clock=lambda: 1_800_000_000.0)
    a = store.record_sleep("asleep", 1000.0, 5000.0, 5000.0)
    b = store.record_sleep("asleep", 990.0, 5010.0, 5010.0)  # a second process, beating a bit earlier
    c = store.record_sleep("asleep", 5200.0, 9000.0, 9000.0)  # the wall clock catching up a few minutes later
    assert a.new and not b.new and not c.new and len(store.sleeps()) == 1
    assert store.asleep_between(0, 20000) == 9000.0 - 990.0
    assert store.asleep_between(2000, 3000) == 1000.0
    assert store.asleep_between(0, 20000, kinds=("off",)) == 0


def test_the_heartbeat_waits_until_armed(tmp_path):
    clock = SleepClock("windows")
    store = Store(tmp_path / "board.db", clock=clock)
    watch = SleepWatch(store, mono=clock.mono)
    clock.doze(HOUR)
    assert watch.beat() is None and not store.sleeps()  # a test's fake clock moving is not a sleep
    watch.arm()
    clock.awake(5)
    assert watch.beat() is None
    clock.doze(HOUR)
    clock.awake(5)
    assert watch.beat().kind == "asleep" and len(store.sleeps()) == 1
    clock.awake(5)
    assert watch.beat() is None


def test_a_slow_loop_is_not_a_sleep(tmp_path):
    """The heartbeat beats on its own thread, so a long turn or a slow network call elsewhere is never a sleep."""
    clock = SleepClock("windows")
    store = Store(tmp_path / "board.db", clock=clock)
    watch = SleepWatch(store, mono=clock.mono)
    watch.arm()
    for _ in range(24 * 60):  # a 2-hour turn, with the heartbeat beating throughout
        clock.awake(5)
        watch.beat()
    assert not store.sleeps()


def test_the_board_starting_after_being_off_records_it(tmp_path):
    clock = SleepClock("windows")
    store = Store(tmp_path / "board.db", clock=clock)
    SleepWatch(store, mono=clock.mono).arm()
    clock.t += 30  # a restart for an update: too short to matter
    assert SleepWatch(store, mono=clock.mono).arm(check_off=True) is None
    clock.t += 3 * HOUR
    gap = SleepWatch(store, mono=clock.mono).arm(check_off=True)
    assert gap.kind == "off" and gap.woke_at - gap.started_at >= 3 * HOUR


@pytest.mark.parametrize("model", MODELS)
def test_live_timers_and_the_time_limit_count_awake_time(tmp_path, model):
    b = Board(tmp_path, seed=7, model=model)
    d = debates.start_debate(b.store, b.s, title="Short one for Hollow Creek Farm", brief=GOOD_BRIEF, max_rounds=4)
    s = d.settings
    s.time_limit_hours = 1
    b.store.update_debate(d.id, settings=s)
    b.tick()
    b.doze(3 * HOUR)
    b.awake(5 * MIN)  # under WSL, the wall clock catches up in this time
    d = b.store.get_debate(d.id)
    assert d.asleep >= 3 * HOUR - 1
    from board.engine import out_of_time

    assert not out_of_time(d, b.clock())  # 3 hours asleep did not use up a 1-hour limit
    b.run_for(HOUR)
    assert out_of_time(b.store.get_debate(d.id), b.clock())


def test_messages_read_plainly():
    from board.sleep import note_text, phone_text, span_text

    start = time.mktime((2026, 12, 17, 14, 5, 0, 0, 0, -1))
    end = time.mktime((2026, 12, 17, 16, 20, 0, 0, 0, -1))
    assert span_text(start, end) == "14:05 to 16:20"
    assert note_text("asleep", start, end) == "Paused while the PC was asleep, 14:05 to 16:20."
    assert phone_text("asleep", start, end, 2) == (
        "Your board's PC was asleep",
        "Your board's PC was asleep from 14:05 to 16:20. 2 debates picked up where they left off.")
    late = time.mktime((2026, 12, 18, 7, 45, 0, 0, 0, -1))
    assert span_text(start, late) == "14:05 on Dec 17 to 7:45 on Dec 18"


def test_flush_from_many_threads_sends_once(tmp_path):
    b = Board(tmp_path, seed=1, model="windows")
    d = b.handoff()
    for i in range(20):
        b.store.enqueue(d.id, f"k{i}", f"Subject {i}", "Body")
    threads = [threading.Thread(target=b.runner.flush_outbox) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(b.phone.got) == sorted((f"Subject {i}", "Body") for i in range(20))
