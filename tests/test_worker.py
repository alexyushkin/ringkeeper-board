"""The worker program against a real board over HTTP, with a stand-in for Claude Code: it must survive a restart, a lost
connection, a usage limit and the same task arriving twice, and stay inside its limits. No model is ever called."""

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from board import debates, live, team, worker, worker_seats
from board.store import OWNER_ID
from older import WORKS
from test_server import board  # noqa: F401  (board is a fixture)
from test_worker_seats import open_session, seat_key

FAKE = Path(__file__).parent / "fakes" / "fake_claude_code.py"
TASK = ("## Task\nWrite the spring menu page: six items with prices and allergy notes, in plain English.\n\n"
        "## Acceptance criteria\n- six items, each priced\n- allergy notes on each\n")
ACCEPT = "## Verdict\naccept\n\n## Notes\nMeets the criteria.\n"
NEXT = ("## Verdict\naccept\n\n## Notes\nGood.\n\n## Task\nWrite the summer menu page too: six more items with prices "
        "and allergy notes.\n\n## Acceptance criteria\n- six items, each priced\n")


class Lab:
    """One made-up project folder, one session led by a chat, and the worker for its other seat."""

    def __init__(self, base, store, env, tmp):
        self.base, self.store, self.env, self.tmp = base, store, env, tmp
        self.cc = tmp / "cc"
        self.cc.mkdir()
        self.folder = tmp / "harbor-bakery"
        self.folder.mkdir()
        self.id, self.lead, self.key = open_session(self.store, self.env)
        self.cfg = worker.Config(self.base, self.key, str(self.folder), ["npm test"])

    def script(self, *actions):
        (self.cc / "script.json").write_text(json.dumps(actions), "utf-8")

    @property
    def calls(self):
        f = self.cc / "calls.jsonl"
        return [json.loads(x) for x in f.read_text("utf-8").splitlines()] if f.exists() else []

    def give(self, text=TASK):
        return live.post_turn(self.store, self.env.settings, self.env.runner, "claude", self.id, text, handle=self.lead)

    def results(self):
        return [t for t in self.store.turns(self.id) if t.kind == "result"]

    def worker(self, **kw):
        kw.setdefault("poll", 0.05)
        return worker.Worker(self.cfg, claude=[sys.executable, str(FAKE)], **kw)

    def until(self, w, done, ticks=200):
        for _ in range(ticks):
            wait = w.tick()
            if done():
                return
            assert not isinstance(wait, str), wait
            time.sleep(0.01)
        raise AssertionError("the worker never got there")


@pytest.fixture
def lab(board, env, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setenv("BOARD_WORKER_HOME", str(tmp_path / "worker-home"))
    monkeypatch.setenv("FAKE_CC", str(tmp_path / "cc"))
    base, store = board
    return Lab(base, store, env, tmp_path)


def option(call, name):
    return call["args"][call["args"].index(name) + 1]


# --- the work itself ----------------------------------------------------------------------------------------------


def test_a_quiet_seat_gets_its_task_done_and_keeps_one_conversation(lab):
    lab.give()
    lab.script({"do": "ok", "write": {"menu.md": "Croissant $3.50"}}, {"do": "ok"})
    w = lab.worker()
    lab.until(w, lambda: len(lab.results()) == 1)
    assert "Six items with prices" in lab.results()[0].content
    assert (lab.folder / "menu.md").read_text() == "Croissant $3.50"
    lab.give(NEXT)
    lab.until(w, lambda: len(lab.results()) == 2)
    first, second = lab.calls
    assert option(second, "--resume") == option(first, "--session-id")
    assert "Work only in the folder" in first["prompt"] and "## Brief" in first["prompt"]
    assert "## Brief" not in second["prompt"] and "summer menu" in second["prompt"]  # it already knows the session
    lab.give(ACCEPT)
    assert isinstance(w.tick(), float | int)  # not over yet: the lead tests the real product first
    lab.give(WORKS)
    assert "over" in w.tick()


def test_claude_code_runs_restricted_in_its_folder_with_only_the_listed_commands(lab, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "made-up")
    monkeypatch.setenv("GITHUB_TOKEN", "made-up")
    monkeypatch.setenv("CLAUDE_CODE_USE_BEDROCK", "1")
    lab.give()
    lab.until(lab.worker(), lambda: lab.results())
    call = lab.calls[0]
    assert Path(call["cwd"]) == lab.folder
    assert "--restricted" in call["args"] and "--strict-mcp-config" in call["args"]
    assert option(call, "--permission-mode") == "dontAsk" and option(call, "--permission-prompts") == "none"
    assert not any("dangerously" in a or "bypass" in a for a in call["args"])
    rules = call["settings"]["permissions"]
    assert rules["allow"] == ["Edit(*)", "Write(*)", "Bash(npm test)"]
    assert "Read(.env)" in rules["deny"] and rules["blockReadsOutsideWorkingDirectories"]
    assert not {"ANTHROPIC_API_KEY", "GITHUB_TOKEN", "CLAUDE_CODE_USE_BEDROCK", "BOARD_WORKER_HOME"} & set(call["env"])
    assert lab.key not in json.dumps(call)
    lab.cfg.commands = []
    assert "Bash" not in " ".join(worker.claude_args(lab.cfg, Path("x"), [], []))


def test_the_seat_can_start_from_a_copy_of_an_existing_conversation(lab):
    old = "550e8400-e29b-41d4-a716-446655440000"
    (lab.cc / "sessions").mkdir()
    (lab.cc / "sessions" / old).write_text("known")
    lab.cfg.copy_of = old
    lab.give()
    w = lab.worker()
    lab.until(w, lambda: len(lab.results()) == 1)
    lab.give(NEXT)
    lab.until(w, lambda: len(lab.results()) == 2)
    first, second = lab.calls
    assert option(first, "--resume") == old and "--fork-session" in first["args"] and "## Brief" in first["prompt"]
    assert option(second, "--resume") not in ("", old) and "--fork-session" not in second["args"]


def test_a_conversation_claude_code_deleted_is_started_again_with_the_session_so_far(lab):
    lab.give()
    w = lab.worker()
    lab.until(w, lambda: len(lab.results()) == 1)
    for f in (lab.cc / "sessions").iterdir():
        f.unlink()
    lab.give(NEXT)
    lab.until(w, lambda: len(lab.results()) == 2)
    assert "--session-id" in lab.calls[-1]["args"] and "## Brief" in lab.calls[-1]["prompt"]


# --- the four things it has to survive ----------------------------------------------------------------------------


def worker_process(lab):
    env = {**os.environ, "BOARD_WORKER_CLAUDE": json.dumps([sys.executable, str(FAKE)])}
    worker._save(worker.home() / "worker.json", worker.asdict(lab.cfg))
    return subprocess.Popen([sys.executable, "-m", "board.cli", "worker", "run"], env=env, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True, cwd=lab.tmp)


def wait_for(done, seconds=90):
    end = time.time() + seconds
    while not done():
        assert time.time() < end, "it never happened"
        time.sleep(0.05)


def test_restart_the_computer_goes_off_in_the_middle_of_a_run(lab):
    """The worker is killed outright. What Claude Code had started ends too, and a new worker finishes the same work."""
    beat = lab.tmp / "beat"
    lab.give()
    lab.script({"do": "ok", "seconds": 60, "child": str(beat)}, {"do": "ok"})
    p = worker_process(lab)
    wait_for(lambda: beat.exists() and beat.stat().st_size)
    p.kill()
    out = p.communicate()[0]
    if os.name != "nt":
        lab.worker().end_leftover()
    time.sleep(0.5)
    size = beat.stat().st_size
    time.sleep(0.5)
    assert beat.stat().st_size == size, "something Claude Code started is still running"
    for f in (lab.cc / "sessions").glob("*.busy"):
        f.unlink()
    w = lab.worker()
    w.end_leftover()
    lab.until(w, lambda: lab.results())
    first, second = lab.calls
    assert option(second, "--resume") == option(first, "--session-id")
    assert "cut off" in second["prompt"] and "six items" in second["prompt"]
    assert len(lab.results()) == 1 and lab.key not in out
    assert not list(worker.home().glob("run*"))


def test_restart_with_an_answer_ready_posts_it_without_running_again(lab):
    lab.give()
    w = lab.worker()
    w.board.post = lambda *_: (_ for _ in ()).throw(worker.Offline("no network"))
    with pytest.raises(worker.Offline):
        lab.until(w, lambda: False)
    assert not lab.results()
    lab.until(lab.worker(), lambda: lab.results())
    assert len(lab.calls) == 1


def test_lost_connection_during_a_run_and_a_reply_that_never_arrives(lab):
    lab.give()
    lab.script({"do": "ok", "seconds": 0.6})
    w = lab.worker()
    real_next, real_post, lost = w.board.next, w.board.post, []

    def next_(state, *a, **kw):
        if state == "working":
            lost.append(1)
            raise worker.Offline("no network")
        return real_next(state, *a, **kw)

    def post(*a):
        real_post(*a)  # the board has it, but the worker never hears
        w.board.post = real_post
        raise worker.Offline("no network")

    w.board.next, w.board.post = next_, post
    slept = []
    w.sleep = lambda n: slept.append(n) or (lab.results() and not w.st.step and (lab.give(ACCEPT), lab.give(WORKS)))
    assert "over" in w.run()
    assert lost and len(lab.calls) == 1 and len(lab.results()) == 1


def test_usage_limit_waits_and_then_goes_on_in_the_same_conversation(lab):
    now = [time.time()]
    lab.give()
    lab.script({"do": "limit", "resets_at": now[0] + 3600}, {"do": "ok"})
    w = lab.worker(clock=lambda: now[0])
    lab.until(w, lambda: w.st.limited)
    for _ in range(3):
        assert 0 < w.tick() <= 0.05
    assert len(lab.calls) == 1 and w.st.fails == 0
    assert "usage limit" in worker_seats.line(lab.store, lab.id, seat_key(lab.store, lab.id))
    w = lab.worker(clock=lambda: now[0])  # a restart keeps waiting
    w.tick()
    assert len(lab.calls) == 1
    now[0] += 3601
    lab.until(w, lambda: lab.results())
    assert option(lab.calls[1], "--resume") == option(lab.calls[0], "--session-id")


def test_the_same_task_arriving_twice_is_done_once(lab):
    lab.give()
    w = lab.worker()
    first = w.board.next("idle")
    lab.until(w, lambda: lab.results())
    w.board.next = lambda *a, **kw: first  # the board's old answer comes again, late
    w.tick()
    w.tick()
    assert len(lab.results()) == 1 and w.st.step == ""


# --- limits, failures and stopping --------------------------------------------------------------------------------


def test_stop_on_the_board_ends_the_run(lab):
    beat = lab.tmp / "beat"
    lab.give()
    lab.script({"do": "ok", "seconds": 60, "child": str(beat)})
    w = lab.worker()
    threading.Thread(target=lambda: (wait_for(beat.exists), debates.stop(lab.store, lab.id)), daemon=True).start()
    start = time.time()
    assert "stopped" in w.run()
    assert time.time() - start < 30 and not lab.results()
    size = beat.stat().st_size
    time.sleep(0.4)
    assert beat.stat().st_size == size


def test_three_failures_in_a_row_ask_for_help_and_a_restart_tries_again(lab):
    lab.give()
    lab.script(*[{"do": "crash", "text": "broke with ghp_" + "a" * 36}] * 3, {"do": "ok"})
    now = [time.time()]
    w = lab.worker(clock=lambda: now[0])
    for _ in range(12):
        w.tick()
        now[0] += 60
    assert len(lab.calls) == 3 and not lab.results()
    assert "needs you" in worker_seats.line(lab.store, lab.id, seat_key(lab.store, lab.id))
    lab.until(lab.worker(clock=lambda: now[0]), lambda: lab.results())


def test_an_answer_in_the_wrong_format_or_with_a_secret_is_fixed_first(lab, capsys):
    secret = "ghp_" + "b" * 36
    lab.give()
    lab.script({"do": "ok", "text": "All done!"}, {"do": "ok", "text": f"## Result\nThe key is {secret}\n"}, {"do": "ok"})
    w = lab.worker()
    lab.until(w, lambda: lab.results())
    _, second, third = lab.calls
    assert "didn't take your last answer" in second["prompt"] and "Result" in second["prompt"]
    assert "password or key" in third["prompt"]
    assert len(lab.results()) == 1
    assert secret not in capsys.readouterr().out and secret not in w.path.read_text("utf-8")


def test_an_api_key_login_is_refused_and_paid_extra_usage_is_never_started(lab):
    lab.give()
    now = [time.time()]
    lab.script({"do": "apikey"}, {"do": "ok", "near_limit": now[0] + 7200})
    w = lab.worker(clock=lambda: now[0])
    w.tick()
    assert w.st.fails == 1 and not w.st.answer
    now[0] += 60
    lab.until(w, lambda: lab.results())
    lab.give(NEXT)
    w.tick()
    w.tick()
    assert len(lab.calls) == 2 and w.st.limited
    now[0] += 7201
    lab.until(w, lambda: len(lab.results()) == 2)


def test_a_key_that_was_taken_back_stops_the_worker(lab):
    w = lab.worker()
    w.tick()
    worker_seats.remove(team.debate_access(lab.store, OWNER_ID, lab.id), lab.id, seat_key(lab.store, lab.id))
    with pytest.raises(worker.WrongKey) as e:
        w.run()
    assert lab.key not in str(e.value)


def test_only_one_worker_runs_on_a_computer(lab):
    with worker.OnlyOne():
        p = worker_process(lab)
        assert "already running" in p.communicate(timeout=120)[0] and p.returncode == 2
    with worker.OnlyOne():
        pass


@pytest.mark.parametrize("bad", ["*", "npm *", "npm test && git push", "npm te*st", "$(curl x)", "", "npm test | sh"])
def test_commands_that_are_too_wide_are_refused(bad):
    with pytest.raises(worker.WorkerError):
        worker.check_command(bad)


def test_folders_addresses_and_commands_that_are_fine_and_not(lab, monkeypatch):
    assert worker.check_command(" npm  test ") == "npm test" and worker.check_command("git commit *") == "git commit *"
    assert worker.check_folder(str(lab.folder)) == lab.folder.resolve()
    for bad in ("", str(Path.home()), str(Path.home().parent), Path.home().anchor, str(lab.tmp), str(lab.tmp / "none")):
        with pytest.raises(worker.WorkerError):
            worker.check_folder(bad)
    assert worker.check_address("https://board.example/") == "https://board.example"
    for bad in ("http://board.example", "https://board.example/x", "board.example"):
        with pytest.raises(worker.WorkerError):
            worker.check_address(bad)


def test_add_connects_the_seat_and_never_shows_the_key(lab, monkeypatch, capsys):
    from board.cli import main

    monkeypatch.setattr(worker.getpass, "getpass", lambda *_: lab.key)
    assert main(["worker", "add", "--board", lab.base, "--folder", str(lab.folder), "--allow", "npm test",
                 "--session", ""]) == 0
    out = capsys.readouterr()
    assert "Connected: Site code" in out.out and lab.key not in out.out + out.err
    assert worker.load_seats()[0][0].commands == ["npm test"]
