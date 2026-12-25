"""One worker program for several seats: each in its own folder, at most two Claude Code runs at once, one usage limit for
all, and a stop that ends them all. Stand-ins for the board and for Claude Code; real git in throwaway folders."""

import json
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from board import worker
from board.cli import main
from test_action_runner import git
from test_worker import FAKE, wait_for

RESULT = "## Result\nThe menu export is written and its test passes.\n\n## Needs approval\n- none\n"


class FakeBoard:
    """One seat: a list of steps to do, then its session is over."""

    def __init__(self, seat, steps=1, over=True):
        self.seat, self.steps, self.over = seat, steps, over
        self.posts, self.states = [], []

    def next(self, state, have="", until=None, commands=None, knows=""):
        self.states.append(state)
        base = {"session": "d00000000", "title": "Menu export", "seat": self.seat}
        if len(self.posts) < self.steps:
            return {"state": "work", "step": f"result-{len(self.posts) + 1}", "turn": "## Task\nWrite it.", "context": "", "files": [], **base}
        return {"state": "over", "reason": "This session is over.", **base} if self.over else {"state": "wait", **base}

    def post(self, step, content):
        self.posts.append(content)
        return {"status": "posted", "message": "ok"}


@pytest.fixture
def home(tmp_path, monkeypatch):
    for name in ("worker", "runner"):
        monkeypatch.setenv(f"BOARD_{name.upper()}_HOME", str(tmp_path / f"{name}-home"))
    monkeypatch.setenv("FAKE_CC", str(tmp_path / "cc"))
    (tmp_path / "cc").mkdir()
    return tmp_path


def seat(home, n, name=""):
    folder = home / f"repo-{n}"
    folder.mkdir(exist_ok=True)
    return worker.Config("https://board.example.test", "rbw_" + str(n) * 64, str(folder), name=name or f"Seat {n}")


def repo(folder):
    folder.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", "-b", "main", str(folder)], check=True)
    (folder / "menu.md").write_text("Croissant", "utf-8")
    git(folder, "add", "-A")
    git(folder, "commit", "-q", "-m", "menu")
    return folder


def team(home, n, shared, **kw):
    out = []
    for i in range(1, n + 1):
        w = worker.Worker(seat(home, i), board=FakeBoard(f"Seat {i}", **kw), claude=[sys.executable, str(FAKE)], poll=0.02, shared=shared, named=True)
        out.append(w)
    return out


# --- side by side -------------------------------------------------------------------------------------------------


def test_every_seat_gets_its_work_done_and_at_most_two_run_at_once(home, monkeypatch, capsys):
    shared = worker.Shared()
    workers = team(home, 4, shared, steps=2)
    worker.save_seats([w.cfg for w in workers], 2)
    now, most, lock, together = [0], [0], threading.Lock(), threading.Event()

    def launch(self, conversation, prompt):
        with lock:
            now[0] += 1
            most[0] = max(most[0], now[0])
            if now[0] == 2:
                together.set()
        together.wait(30)  # the first run goes on until a second one has started, however slow the computer is
        time.sleep(0.08)  # time for a third one, which must not start
        with lock:
            now[0] -= 1
        return worker.Outcome("ok", RESULT, session=conversation[-1])

    monkeypatch.setattr(worker.Worker, "launch", launch)
    assert worker.work_all(workers, shared) == []
    assert [len(w.board.posts) for w in workers] == [2] * 4
    assert most[0] == 2
    assert any("queued" in w.board.states for w in workers)
    assert "Seat 3: New work" in capsys.readouterr().out
    assert len(worker.load_seats()[0]) == 4  # a finished session can be extended, so its seat stays set up


def test_the_seats_take_turns_in_the_order_they_came(home):
    s = worker.Shared(1)
    assert s.take("a") and not s.take("b") and not s.take("c")
    s.give_back()
    assert not s.take("c") and s.take("b")
    s.give_back()
    s.take("d")
    s.leave("c")
    assert s.queue in ([], ["d"])


def test_a_usage_limit_one_seat_meets_makes_all_wait_and_then_all_go_on(home, monkeypatch):
    clock = [1000.0]
    shared = worker.Shared()
    one, two = team(home, 2, shared, over=False)
    one.clock = two.clock = lambda: clock[0]
    said = iter([worker.Outcome("limit", until=5000.0)])
    runs = []
    monkeypatch.setattr(worker.Worker, "launch", lambda self, *_: runs.append(self.cfg.name) or next(said, worker.Outcome("ok", RESULT, session="x")))
    one.tick()
    two.tick()
    assert runs == ["Seat 1"] and two.st.fails == 0
    two.tick()
    assert two.board.states[-1] == "limit"
    # A restart still knows, for every seat.
    again = worker.Shared()
    worker.Worker(one.cfg, board=one.board, claude=["x"], shared=again)
    assert again.until == 5000.0
    clock[0] = 5001.0
    for w in (one, two, one, two):
        w.tick()
    assert len(one.board.posts) == len(two.board.posts) == 1


def test_one_seat_with_a_problem_doesnt_stop_the_other(home, monkeypatch, capsys):
    shared = worker.Shared()
    bad, good = team(home, 2, shared)
    worker.save_seats([bad.cfg, good.cfg], 2)
    bad.board.next = lambda *a, **kw: (_ for _ in ()).throw(worker.WrongKey("The board doesn't take this worker key any more."))
    monkeypatch.setattr(worker.Worker, "launch", lambda self, *_: worker.Outcome("ok", RESULT, session="x"))
    assert [type(e) for e in worker.work_all([bad, good], shared)] == [worker.WrongKey]
    assert len(good.board.posts) == 1
    assert "Seat 1: The board doesn't take" in capsys.readouterr().out


def test_a_stop_ends_every_run_and_each_goes_on_later(home):
    shared = worker.Shared()
    workers = team(home, 2, shared, over=False)
    beats = [home / "beat-1", home / "beat-2"]
    for w, b in zip(workers, beats):
        script = home / "cc" / f"script-{Path(w.cfg.folder).name}.json"
        script.write_text(json.dumps([{"do": "ok", "seconds": 120, "child": str(b)}]), "utf-8")
    t = threading.Thread(target=worker.work_all, args=(workers, shared))
    t.start()
    wait_for(lambda: all(b.exists() and b.stat().st_size for b in beats))
    shared.stop.set()
    t.join(30)
    assert not t.is_alive()
    time.sleep(0.4)
    sizes = [b.stat().st_size for b in beats]
    time.sleep(0.4)
    assert [b.stat().st_size for b in beats] == sizes, "something Claude Code started is still running"
    for w in workers:
        saved = json.loads(w.path.read_text("utf-8"))
        assert saved["started"] and saved["step"] == "result-1" and not w.board.posts
    assert not list(worker.home().glob("run-*"))


# --- folders ------------------------------------------------------------------------------------------------------


def test_two_seats_never_get_the_same_folder_or_part_of_one(home):
    top = repo(home / "harbor")
    (top / "docs").mkdir()
    (top / "site").mkdir()
    a = worker.Config("https://board.example.test", "k", str(top / "docs"))
    for same in (top / "docs", top, top / "site"):
        assert worker.clash(same.resolve(), [a]) is a
    assert worker.clash(repo(home / "other").resolve(), [a]) is None
    plain = home / "plain"
    (plain / "in").mkdir(parents=True)
    b = worker.Config("https://board.example.test", "k", str(plain))
    assert worker.clash((plain / "in").resolve(), [b]) is b
    git(top, "worktree", "add", "-q", str(home / "harbor-2"))
    assert worker.clash((home / "harbor-2").resolve(), [a]) is None  # a second working folder is a folder of its own


def test_a_second_working_folder_is_made_next_to_the_repo_on_its_own_branch(home):
    top = repo(home / "harbor")
    (top / "docs").mkdir()
    (top / "docs" / "a.md").write_text("a", "utf-8")
    git(top, "add", "-A")
    git(top, "commit", "-q", "-m", "docs")
    hook = top / ".git" / "hooks" / "post-checkout"
    hook.write_text(f"#!/bin/sh\necho ran > '{(home / 'hook-ran').as_posix()}'\n", "utf-8")
    hook.chmod(0o755)
    made = worker.new_working_folder(top / "docs", "Demo site!")
    assert made == home / "harbor-demo-site" / "docs" and (made / "a.md").exists()
    assert git(made, "branch", "--show-current") == "seat/demo-site"
    assert git(top, "branch", "--show-current") == "main"
    assert not (home / "hook-ran").exists()
    assert worker.new_working_folder(top, "Demo site") == home / "harbor-demo-site-2"
    empty = home / "empty"
    empty.mkdir()
    with pytest.raises(worker.WorkerError, match="Only a git repo"):
        worker.new_working_folder(empty, "Demo")


def adding(monkeypatch, n, boards):
    """`board worker add` for seat n, against stand-in boards by key."""
    monkeypatch.setattr(worker.getpass, "getpass", lambda *_: "rbw_" + str(n) * 64)
    monkeypatch.setattr(worker, "Board", lambda cfg: boards[cfg.key[4]])


def add(folder, *more):
    return main(["worker", "add", "--board", "https://board.example.test", "--folder", str(folder), "--allow", "npm test", "--session", "", *more])


def test_adding_seats_keeps_the_ones_there_and_offers_a_second_folder(home, monkeypatch, capsys):
    top = repo(home / "harbor")
    boards = {str(n): FakeBoard(name, over=False) for n, name in ((1, "Export"), (2, "Demo site"), (3, "Docs"))}
    adding(monkeypatch, 1, boards)
    assert add(top) == 0
    first = worker.load_seats()[0][0]
    adding(monkeypatch, 2, boards)
    monkeypatch.setattr(worker, "_ask", lambda q: "no")
    assert add(top) == 2
    out = capsys.readouterr()
    assert "two seats never work in the same folder" in out.out and "Nothing was changed" in out.err
    assert len(worker.load_seats()[0]) == 1
    monkeypatch.setattr(worker, "_ask", lambda q: "yes")
    assert add(top) == 0
    seats, at_once = worker.load_seats()
    assert [Path(c.folder).name for c in seats] == ["harbor", "harbor-demo-site"] and at_once == 2
    assert "rbw_" not in capsys.readouterr().out
    # The same seat added again keeps its place and its name to the board; nothing is doubled.
    adding(monkeypatch, 1, boards)
    assert add(top) == 0
    seats = worker.load_seats()[0]
    assert len(seats) == 2 and next(c for c in seats if c.key == first.key).instance == first.instance
    # A seat whose session is over gives up its folder when another one wants it.
    boards["1"].over, boards["1"].steps = True, 0
    adding(monkeypatch, 3, boards)
    assert add(top) == 0
    assert sorted(c.name for c in worker.load_seats()[0]) == ["Demo site (Menu export)", "Docs (Menu export)"]


def test_list_remove_and_at_once(home, capsys):
    worker.save_seats([seat(home, 1, "Export"), seat(home, 2, "Demo site")], 2)
    (worker.home() / f"state-{seat(home, 1).mark}.json").write_text("{}", "utf-8")
    assert main(["worker", "at-once", "3"]) == 0
    assert main(["worker", "list"]) == 0
    out = capsys.readouterr().out
    assert "1. Export" in out and "2. Demo site" in out and "At most 3" in out and "rbw_" not in out
    assert main(["worker", "remove", "1"]) == 0
    assert [c.name for c in worker.load_seats()[0]] == ["Demo site"] and worker.load_seats()[1] == 3
    assert not list(worker.home().glob("state-*")) and (home / "repo-1").exists()
    assert main(["worker", "remove", "7"]) == 2


def test_run_refuses_seats_set_to_one_folder(home, monkeypatch, capsys):
    a, b = seat(home, 1), seat(home, 2)
    b.folder = a.folder
    worker.save_seats([a, b], 2)
    monkeypatch.setenv("BOARD_WORKER_CLAUDE", json.dumps([sys.executable, str(FAKE)]))
    assert worker._plain(worker.run, SimpleNamespace()) == 2
    assert "set to the same folder" in capsys.readouterr().err


def test_a_setup_from_before_there_could_be_several_goes_on(home):
    c = seat(home, 1)
    c.name = ""
    old = {k: v for k, v in worker.asdict(c).items() if k != "name"}
    worker._save(worker.home() / "worker.json", old)
    worker._save(worker.home() / "state.json", {**worker.asdict(worker.State(key_mark=c.mark)), "session": "s-1", "step": "result-1", "answer": RESULT})
    seats, at_once = worker.load_seats()
    assert [x.key for x in seats] == [c.key] and at_once == 2
    w = worker.Worker(seats[0], board=FakeBoard("Export"), claude=["never started"], poll=0.02)
    w.end_leftover()
    assert not (worker.home() / "state.json").exists()
    w.tick()
    assert w.board.posts == [RESULT] and worker.Worker(seats[0], board=w.board, claude=["x"]).st.session == "s-1"


# --- a question in the middle of a task ---------------------------------------------------------------------------


def test_a_question_is_posted_and_its_answer_goes_on_in_the_same_conversation(home):
    question = "## Question\nShould the export have prices with cents?\n\n## Why it matters\nThe format depends on it.\n"

    class Asked(FakeBoard):
        """Its first post is a question; the seat waits until somebody answers, then gets the task again with the answer."""

        answer = ""

        def next(self, state, have="", until=None, commands=None, knows=""):
            got = super().next(state, have, until, commands, knows)
            if len(self.posts) == 1 and not self.answer:
                return {"state": "wait", "session": "d00000000", "title": "Menu export", "seat": self.seat,
                        "reason": "Export asked a question."}
            return {**got, "turn": f"Your question was answered: {self.answer}\n\n{got['turn']}"} if len(self.posts) == 1 else got

    board = Asked("Export", steps=2)
    cfg = seat(home, 1)
    (home / "cc" / "script.json").write_text(json.dumps([{"do": "ok", "text": question}, {"do": "ok", "text": RESULT}]), "utf-8")
    w = worker.Worker(cfg, board=board, claude=[sys.executable, str(FAKE)], poll=0.02)
    wait_for(lambda: w.tick() is not None and len(board.posts) == 1)
    for _ in range(5):
        w.tick()  # nothing runs while it waits
    calls = lambda: [json.loads(x) for x in (home / "cc" / "calls.jsonl").read_text("utf-8").splitlines()]  # noqa: E731
    assert board.posts == [question.strip()] or board.posts == [question]
    assert len(calls()) == 1
    board.answer = "Yes, two digits."
    # The computer was off in between: a new start of the worker goes on in the same conversation.
    w = worker.Worker(cfg, board=board, claude=[sys.executable, str(FAKE)], poll=0.02)
    wait_for(lambda: w.tick() is not None and len(board.posts) == 2)
    first, second = calls()
    assert second["args"][second["args"].index("--resume") + 1] == first["args"][first["args"].index("--session-id") + 1]
    assert "Yes, two digits." in second["prompt"]
    assert "you may post a question" in first["prompt"].replace("\n  ", " ")
