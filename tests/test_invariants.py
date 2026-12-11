"""Handoff invariants on the Python board, from the shared scenarios in shared/scenarios.json (the cloud board
runs the same file). Fake CLIs only: no test ever spends subscription usage.

After every scenario, on top of its own checks:
- each finished result reached each seat at most once, and only seats of its own debate;
- the "done" notification went out at most once per debate;
- no status change ever went straight from paused, waiting or stopped to done (or out of stopped).
"""

from __future__ import annotations

import asyncio
import json
import random
import re
import sys
import threading
import time
from pathlib import Path

import pytest

from board import debates, live, tasks, tools, transitions
from board.agents import ClaudeAgent, CodexAgent
from board.config import Settings
from board.notify import LogNotifier
from board.runner import Runner
from board.store import DELIVERY_NOTIFY, Store
from conftest import FAKE, GOOD_BRIEF, Clock

ROOT = Path(__file__).resolve().parent.parent
SHARED = json.loads((ROOT / "shared" / "scenarios.json").read_text(encoding="utf-8"))
TEXTS = SHARED["texts"]
CASES = [(sc, run) for sc in SHARED["scenarios"] if "python" in sc["boards"] for run in range(sc.get("repeat", 1))]

NEVER = transitions.never_pairs()


class Board:
    """One board on a fresh database, driven the way the chats, the web page and the runner loop drive it."""

    def __init__(self, tmp: Path, seed: int):
        self.tmp, self.rng = tmp, random.Random(seed)
        self.clock = Clock()
        self.script_file, self.calls = tmp / "script.json", tmp / "calls.jsonl"
        self.script_file.write_text(json.dumps({"claude": [], "codex": []}))
        self.settings = Settings(data_dir=tmp / "data", turn_interval=0, turn_timeout=30,
                                 claude_bin=[sys.executable, str(FAKE), "claude"],
                                 codex_bin=[sys.executable, str(FAKE), "codex"], public_url="https://board.example")
        self.sent: list[tuple[str, str]] = []  # every notification that went out, across restarts
        self.status_changes: list[tuple[str, str, str]] = []
        self.seats: dict[str, dict] = {}
        self.debates: dict[str, str] = {}  # opening seat label -> debate id
        self.down = False
        self.transcript_failures = 0
        self.start()

    def start(self) -> None:
        self.store = Store(self.settings.db_path, clock=self.clock)
        notifier = LogNotifier(self.settings.data_dir / "notifications.log", echo=False)
        board = self

        class Recording:
            def send(self, subject, body, link=None, urgent=False):
                if board.down:
                    raise ConnectionError("the phone service is down")
                notifier.send(subject, body, link, urgent)
                board.sent.append((subject, body))

        self.runner = Runner(self.store, self.settings,
                             {"claude": ClaudeAgent(self.settings, clock=self.clock),
                              "gpt": CodexAgent(self.settings, clock=self.clock)},
                             Recording(), clock=self.clock, sleep=self.clock.sleep)
        real_write = self.runner.write_transcript

        def write(debate_id):
            if self.transcript_failures > 0:
                self.transcript_failures -= 1
                raise OSError("the disk is full")
            return real_write(debate_id)

        self.runner.write_transcript = write
        real_transition = self.store.transition

        def transition(debate_id, trigger, to=None, **kw):
            before = self.store.status_of(debate_id, kw.get("c"))
            after = real_transition(debate_id, trigger, to, **kw)
            self.status_changes.append((debate_id, before, after))
            return after

        self.store.transition = transition
        self.runner.on_start()  # what the board does when it starts

    # --- one step of a scenario -----------------------------------------------------------------

    def do(self, step: dict) -> None:
        if "parallel" in step:
            errors: list[BaseException] = []

            def run(sub):
                time.sleep(self.rng.uniform(0, 0.05) + sub.get("delay_ms", 0) / 1000)
                try:
                    self.do(sub)
                except BaseException as e:  # noqa: BLE001  (reported below)
                    errors.append(e)

            threads = [threading.Thread(target=run, args=(sub,)) for sub in step["parallel"]]
            for t in threads:
                t.start()
            for t in threads:
                t.join(60)
            if errors:
                raise errors[0]
            return
        if "expect" in step and isinstance(step["expect"], dict):
            return self.check(step["expect"])
        text, error = None, None
        try:
            text = self.act(step)
        except (debates.DebateError, transitions.TransitionRefused) as e:
            error = str(e)
        self.runner.flush_outbox()  # what the runner loop does every few seconds
        if "expect_error" in step:
            assert error and step["expect_error"].lower() in error.lower(), (step, error, text)
        elif error and not step.get("may_fail"):
            raise AssertionError(f"{step} was refused: {error}")
        if "expect" in step and isinstance(step["expect"], str):
            assert text and step["expect"] in text, (step, text)
        if "expect_not" in step:
            assert text is not None and step["expect_not"] not in text, (step, text)

    def act(self, step: dict) -> str | None:
        s, store = self.settings, self.store
        if "cli" in step:
            self.script_file.write_text(json.dumps({"claude": step["cli"].get("claude", []),
                                                    "codex": step["cli"].get("codex", [])}))
            return None
        if "open" in step:
            label = step["open"]
            text = tools.open_debate(store, s, title=f"Debate {label}", brief=GOOD_BRIEF, documents=None, invite=None,
                                     focus="", max_rounds=step.get("rounds"), mode=step["mode"], client=None,
                                     caller_app=step["app"], project=step.get("project", ""),
                                     chat=step.get("chat", ""), notifier=self.runner.notifier)
            debate_id = re.search(r"(d[0-9a-f]{8}) started", text).group(1)
            self.debates[label] = debate_id
            self.seats[label] = {"debate": debate_id, "app": step["app"], "handle": self.handle_in(text)}
            return text
        if "join" in step:
            label = step["join"]
            debate_id = self.debates[step["debate"]]
            text = live.join(store, s, step["app"], debate_id, step.get("project", ""), step.get("chat", ""))
            self.seats[label] = {"debate": debate_id, "app": step["app"], "handle": self.handle_in(text)}
            return text
        if "post" in step or "wait" in step or "get_conclusion" in step:
            label = step.get("post") or step.get("wait") or step.get("get_conclusion")
            seat = self.seats[label]
            debate_id = self.debates[step["debate"]] if "debate" in step else seat["debate"]
            if "post" in step:
                return live.post_turn(store, s, self.runner, seat["app"], debate_id, TEXTS[step["text"]],
                                      handle=seat["handle"])
            if "wait" in step:
                return asyncio.run(live.wait_for_turn(store, s, seat["app"], debate_id, wait=0, poll=0.01,
                                                      handle=seat["handle"]))
            return tools.get_conclusion(store, s, debate_id, seat["handle"])
        if "extend" in step:
            return tools.extend_debate(store, s, self.debates[step["extend"]], step.get("rounds", 1), step.get("note", ""))
        for name, fn in (("pause", debates.pause), ("resume", debates.resume), ("stop", debates.stop),
                         ("finalize_now", debates.finalize_now)):
            if name in step:
                fn(store, self.debates[step[name]])
                return None
        if "approve" in step or "decline" in step:
            tasks.decide(store, self.debates[step.get("approve") or step.get("decline")], "approve" in step)
            return None
        if "tick" in step:
            for _ in range(step["tick"]):
                self.runner.tick()
            return None
        if "advance_minutes" in step:
            self.clock.t += step["advance_minutes"] * 60
            return None
        if "advance_to_next_try" in step:
            self.clock.t = max(store.get_debate(i).next_run_at for i in self.debates.values()) + 1
            return None
        if "check" in step:
            for debate_id in self.debates.values():
                live.check(store, s, self.runner.notifier, debate_id)
            return None
        if "fail_transcript_writes" in step:
            self.transcript_failures = step["fail_transcript_writes"]
            return None
        if "notifier_down" in step:
            self.down = True
            return None
        if "restart" in step:
            self.down = False
            self.start()
            return None
        raise AssertionError(f"unknown step {step}")

    @staticmethod
    def handle_in(text: str) -> str:
        m = re.search(r"handle for d[0-9a-f]{8}: (h-[0-9a-f]{10})", text)
        assert m, text
        return m.group(1)

    # --- checks -----------------------------------------------------------------------------------

    def finals(self, debate_id: str) -> list[dict]:
        return [x for x in self.store.deliveries(debate_id) if x["result_id"].startswith(("conclusion:", "outcome:"))]

    def target(self, label: str) -> str:
        return DELIVERY_NOTIFY if label == "notify" else self.seats[label]["handle"]

    def check(self, want: dict) -> None:
        debate_id = self.debates[want["debate"]]
        d = self.store.get_debate(debate_id)
        turns = self.store.turns(debate_id)
        if "status" in want:
            assert d.status == want["status"], (want, d.status, d.wait_reason)
        if "status_in" in want:
            assert d.status in want["status_in"], (want, d.status)
        if "outcome" in want:
            assert d.outcome == want["outcome"], (want, d.outcome)
        if "status_text" in want:
            assert want["status_text"] in tools.get_status(self.store, self.settings, debate_id), want
        if "status_text_not" in want:
            assert want["status_text_not"] not in tools.get_status(self.store, self.settings, debate_id), want
        if "superseded" in want:
            assert sum(t.superseded for t in turns) == want["superseded"], (want, [(t.kind, t.superseded) for t in turns])
        if "turns" in want:
            assert len(turns) == want["turns"], (want, [t.kind for t in turns])
        for kind in ("conclusions", "signoffs"):
            if kind in want:
                assert sum(t.kind == kind[:-1] for t in turns) == want[kind], (want, [t.kind for t in turns])
        for words, n in want.get("notifications", {}).items():
            got = sum(words in subject and f"Debate {want['debate']}" in subject for subject, _ in self.sent)
            assert got == n, (want, words, self.sent)
        finals = self.finals(debate_id)
        if "final_results" in want:
            assert len({x["result_id"] for x in finals}) == want["final_results"], (want, finals)
        for label, n in want.get("delivered", {}).items():
            got = sum(x["target"] == self.target(label) for x in finals)
            assert got == n, (want, label, finals)
        if "delivered_only_to" in want:
            allowed = {self.target(label) for label in want["delivered_only_to"]}
            assert {x["target"] for x in finals} <= allowed, (want, finals)
        for label, n in want.get("results_delivered", {}).items():
            results = [t for t in turns if t.kind == "result"]
            for r in results:
                got = sum(x["result_id"] == f"result:{r.id}" and x["target"] == self.target(label)
                          for x in self.store.deliveries(debate_id))
                assert got == n, (want, label, r.id)

    def invariants(self) -> None:
        for label, debate_id in self.debates.items():
            mine = {s["handle"] for s in self.seats.values() if s["debate"] == debate_id} | {DELIVERY_NOTIFY}
            rows = self.store.deliveries(debate_id)
            keys = [(x["result_id"], x["target"]) for x in rows]
            assert len(keys) == len(set(keys)), f"{debate_id}: a result was delivered twice"
            assert {x["target"] for x in rows} <= mine | {s.handle for s in self.store.seats(debate_id).values()}, \
                f"{debate_id}: a result went to another debate's chat"
            done = [subject for subject, _ in self.sent
                    if f"Debate {label}" in subject and subject.startswith(("Debate done", "Tasks done"))]
            assert len(done) <= max(1, len([x for x in rows if x["target"] == DELIVERY_NOTIFY])), \
                f"{debate_id}: the done notification went out more than once"
        bad = [(i, a, b) for i, a, b in self.status_changes if (a, b) in NEVER]
        assert not bad, f"forbidden status changes: {bad}"


@pytest.mark.parametrize("scenario,run", CASES, ids=[f"{sc['name'][:60]}#{run}" for sc, run in CASES])
def test_scenario(tmp_path, monkeypatch, scenario, run):
    board = Board(tmp_path, seed=run)
    monkeypatch.setenv("FAKE_SCRIPT", str(board.script_file))
    monkeypatch.setenv("FAKE_CALLS", str(board.calls))
    for i, step in enumerate(scenario["steps"]):
        try:
            board.do(step)
        except AssertionError as e:
            raise AssertionError(f"step {i + 1} {json.dumps(step)}: {e}") from None
    board.invariants()
