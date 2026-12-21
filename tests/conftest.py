import json
import sqlite3
import sys
from pathlib import Path

import pytest

from board.agents import ClaudeAgent, CodexAgent
from board.config import Settings
from board.notify import LogNotifier
from board.runner import Runner
from board.store import Store

_connect = sqlite3.connect


def _connect_without_disk_waits(*args, **kwargs):
    """The board opens a connection for every step, and each close waits for the disk. That wait only guards against
    a power cut, which no test simulates, and on GitHub's Windows machines it is slow enough to reach the job's time
    limit. Transactions, locking and WAL mode work as they do on a real board."""
    conn = _connect(*args, **kwargs)
    try:
        conn.execute("PRAGMA synchronous=OFF")
    except sqlite3.DatabaseError:
        pass  # not a readable board file: let the code under test find that out
    return conn


sqlite3.connect = _connect_without_disk_waits

FAKE = Path(__file__).parent / "fakes" / "fake_cli.py"

GOOD_BRIEF = {
    "summary": "Acme Plumbing needs a way to answer after-hours calls. Today calls go to voicemail and "
               "about a third of callers never call back, which loses jobs.",
    "goal": "Choose one after-hours answering approach and say why.",
    "decisions_so_far": ["Budget is fixed for this quarter"],
    "open_questions": ["Answering service or AI voice agent?"],
    "constraints": ["Under $500 a month"],
}


class Clock:
    def __init__(self, t: float = 1_800_000_000.0):
        self.t = t

    def __call__(self) -> float:
        return self.t

    def sleep(self, seconds: float) -> None:
        self.t += max(seconds, 0.001)


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def env(tmp_path, monkeypatch, clock):
    """A store, settings pointing the CLIs at the fake, and a helper to script the fake's answers."""
    script = tmp_path / "script.json"
    calls = tmp_path / "calls.jsonl"
    script.write_text(json.dumps({"claude": [], "codex": []}))
    monkeypatch.setenv("FAKE_SCRIPT", str(script))
    monkeypatch.setenv("FAKE_CALLS", str(calls))
    s = Settings(data_dir=tmp_path / "data", turn_interval=0, turn_timeout=30,
                 claude_bin=[sys.executable, str(FAKE), "claude"],
                 codex_bin=[sys.executable, str(FAKE), "codex"])
    store = Store(s.db_path, clock=clock)
    notifier = LogNotifier(s.data_dir / "notifications.log", echo=False)
    runner = Runner(store, s, {"claude": ClaudeAgent(s, clock=clock), "gpt": CodexAgent(s, clock=clock)},
                    notifier, clock=clock, sleep=clock.sleep)

    class Env:
        pass

    e = Env()
    e.settings, e.store, e.runner, e.notifier, e.clock = s, store, runner, notifier, clock

    def script_actions(claude=(), codex=()):
        script.write_text(json.dumps({"claude": list(claude), "codex": list(codex)}))

    def call_log():
        if not calls.exists():
            return []
        return [json.loads(line) for line in calls.read_text().splitlines()]

    e.script, e.calls = script_actions, call_log
    return e
