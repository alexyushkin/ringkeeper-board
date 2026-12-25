"""A worker key for a seat of a project's saved setup: it goes on from session to session, in the same Claude Code
conversation. A stand-in for the board (cloud/test/setup.test.ts checks the board's side) and for Claude Code."""

import json
import sys

import pytest

from board import worker
from test_worker import FAKE, option

RESULT = "## Result\nThe Download link opens the file now.\n\n## Needs approval\n- none\n"


class LastingBoard:
    """Answers like the online board: a step carries its session, and between sessions the worker waits."""

    def __init__(self):
        self.session, self.calls, self.posts, self.status = "", [], [], "posted"

    def next(self, state, have="", until=None, commands=None, knows=""):
        self.calls.append((state, have, knows))
        base = {"session": self.session, "title": "Download link" if self.session else "Harbor site", "seat": "Demo",
                "project": "Harbor site", "lasting": True}
        if not self.session:
            return {"state": "wait", "reason": "No session goes on in this project right now.", **base}
        return {"state": "work", "step": f"{self.session}/task-1", "turn": f"## Task\nWork for {self.session}.",
                "context": f"# Task session: {self.session}", "files": [], "commands": [], "approvals": [], **base}

    def post(self, step, content):
        self.posts.append((step, content))
        self.session = ""
        return {"status": self.status, "message": "ok"}


@pytest.fixture
def lab(tmp_path, monkeypatch):
    for name in ("worker", "runner"):
        monkeypatch.setenv(f"BOARD_{name.upper()}_HOME", str(tmp_path / f"{name}-home"))
        (tmp_path / f"{name}-home").mkdir()
    monkeypatch.setenv("FAKE_CC", str(tmp_path / "cc"))
    (tmp_path / "cc").mkdir()
    folder = tmp_path / "harbor-site"
    folder.mkdir()
    (tmp_path / "cc" / "script.json").write_text(json.dumps([{"do": "ok", "text": RESULT}] * 3), "utf-8")

    class Lab:
        board = LastingBoard()
        cfg = worker.Config("https://board.example.test", "rbw_" + "0" * 64, str(folder), [])

        def worker(self):
            return worker.Worker(self.cfg, board=self.board, claude=[sys.executable, str(FAKE)], poll=0.02)

        def calls(self):
            f = tmp_path / "cc" / "calls.jsonl"
            return [json.loads(x) for x in f.read_text("utf-8").splitlines()] if f.exists() else []

        def round(self, w, session):
            self.board.session, posts = session, len(self.board.posts)
            for _ in range(20):
                assert not isinstance(w.tick(), str)
                if len(self.board.posts) > posts and not w.st.answer:
                    return
            raise AssertionError("the worker never posted")

    return Lab()


def test_the_next_session_goes_on_in_the_same_conversation_and_is_told_what_it_is(lab):
    w = lab.worker()
    lab.round(w, "d00000001")
    assert w.tick() == w.poll  # between sessions it waits; it never ends by itself
    lab.round(w, "d00000002")
    first, second = lab.calls()
    assert option(second, "--resume") == option(first, "--session-id")
    assert "# Task session: d00000001" in first["prompt"]
    assert "# Task session: d00000002" in second["prompt"] and "d00000001" not in second["prompt"]
    assert [step for step, _ in lab.board.posts] == ["d00000001/task-1", "d00000002/task-1"]


def test_it_tells_the_board_which_session_its_agent_knows_also_after_a_restart(lab):
    w = lab.worker()
    w.tick()
    assert lab.board.calls[0] == ("idle", "", "")
    lab.round(w, "d00000001")
    again = lab.worker()
    again.tick()
    assert lab.board.calls[-1] == ("idle", "", "d00000001")


def test_an_answer_for_a_session_that_is_over_is_dropped_and_the_next_one_starts_clean(lab):
    lab.board.status = "moved"
    w = lab.worker()
    lab.round(w, "d00000001")
    lab.board.status = "posted"
    lab.round(w, "d00000002")
    assert "Work for d00000002" in lab.calls()[1]["prompt"] and w.st.step == ""


def test_a_run_ends_when_its_session_does(lab):
    w = lab.worker()
    w.st.step = "d00000001/task-1"
    lab.board.session = "d00000001"
    assert w.still_wanted()
    for later in ("", "d00000002"):  # stopped, and another round started right after
        lab.board.session = later
        assert not w.still_wanted()


def test_a_worker_from_before_with_a_key_for_one_session_isnt_told_everything_again(lab, monkeypatch):
    real = lab.board.next
    monkeypatch.setattr(lab.board, "next", lambda *a, **k: {x: y for x, y in real(*a, **k).items() if x != "lasting"})
    old = {"key_mark": lab.cfg.mark, "session": "11111111-1111-4111-8111-111111111111", "knows": True, "step": ""}
    (worker.home() / f"state-{lab.cfg.mark}.json").write_text(json.dumps(old), "utf-8")
    w = lab.worker()
    lab.round(w, "d00000001")
    assert "# Task session" not in lab.calls()[0]["prompt"]
