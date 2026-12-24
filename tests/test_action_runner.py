"""The runner on the computer: it runs exactly what was approved, once, from a clean copy. Real git in throwaway folders,
a stand-in for the board and made-up commands; nothing outside the test folder is touched."""

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from board import action_runner as ar
from board import worker

KEY = "rbr_" + "0" * 64
PUSH = "git push origin HEAD:refs/heads/main"


def git(folder, *args):
    env = {**os.environ, "GIT_AUTHOR_NAME": "Dana", "GIT_AUTHOR_EMAIL": "dana@example.com", "GIT_COMMITTER_NAME": "Dana",
           "GIT_COMMITTER_EMAIL": "dana@example.com"}
    r = subprocess.run(["git", "-C", str(folder), *args], capture_output=True, text=True, env=env)
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()


class FakeBoard:
    """Answers like the board: an approval gives "go" once, and only for exactly what it is for."""

    def __init__(self):
        self.job, self.used, self.ended, self.reports, self.offers = None, False, False, [], None
        self.fail = ""  # the name of a call that loses its connection, once; "start-after" loses only the answer

    def _lost(self, name):
        if self.fail == name:
            self.fail = ""
            raise worker.Offline("made up")

    def next(self, commands):
        self._lost("next")
        self.offers = commands
        if not self.job or self.used or self.ended:
            return {"state": "wait", "project": "Harbor site"}
        return {"state": "run", "project": "Harbor site", "approved_by": "the Owner", "approved_at": "Dec 24", **self.job}

    def start(self, job):
        self._lost("start")
        if self.used or any(job[k] != self.job[k] for k in ("id", "command", "commit", "revision")):
            return {"state": "no", "reason": "It was already used"}
        self.used = True
        self._lost("start-after")
        return {"state": "go"}

    def done(self, id_, outcome, code=None, reason=""):
        self._lost("done")
        self.reports.append((outcome, code, reason))
        self.ended = True
        return {"state": "recorded"}


class Lab:
    def __init__(self, tmp):
        self.tmp, self.board = tmp, FakeBoard()
        self.agent, self.remote = tmp / "harbor-bakery", tmp / "remote.git"
        self.agent.mkdir()
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.agent)], check=True)
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self.remote)], check=True)
        (self.agent / "menu.md").write_text("Croissant $3.50\n", "utf-8")
        self.commit = self.save("Spring menu")
        self.commands = {"push main": PUSH, "mark": f'"{Path(sys.executable).as_posix()}" mark.py'}
        self.practice = False

    def save(self, text):
        git(self.agent, "add", "-A")
        git(self.agent, "commit", "-q", "--no-verify", "-m", text)
        return git(self.agent, "rev-parse", "HEAD")

    def approve(self, action="push main", **kw):
        self.board.job = {"id": 7, "action": action, "command": self.commands.get(action), "commit": self.commit,
                          "revision": "v1-0123456789ab", **kw}

    def runner(self):
        p = ar.Project("https://board.example.test", KEY, str(self.agent), self.commands, self.remote.as_posix(), self.practice)
        return ar.Runner(p, self.board)

    def run(self, r=None):
        r = r or self.runner()
        for _ in range(4):
            if not r.tick():
                break
        return r

    def pushed(self):
        r = subprocess.run(["git", "-C", str(self.remote), "rev-parse", "main"], capture_output=True, text=True)
        return r.stdout.strip() if r.returncode == 0 else ""


@pytest.fixture
def lab(tmp_path, monkeypatch):
    monkeypatch.setenv("BOARD_RUNNER_HOME", str(tmp_path / "runner-home"))
    monkeypatch.setenv("BOARD_WORKER_HOME", str(tmp_path / "worker-home"))
    (tmp_path / "runner-home").mkdir()
    return Lab(tmp_path)


def script(lab, text):
    """A made-up program in the project; it writes where a test can see it."""
    (lab.agent / "mark.py").write_text(text, "utf-8")
    lab.commit = lab.save("a script")


# --- the ordinary way ---------------------------------------------------------------------------------------------


def test_it_pushes_exactly_the_approved_commit_once(lab):
    lab.approve()
    (lab.agent / "menu.md").write_text("changed after the approval", "utf-8")
    later = lab.save("Not approved")
    lab.run()
    assert lab.pushed() == lab.commit != later
    assert lab.board.reports == [("ok", 0, "")]
    assert not list((ar.runner_home() / "copies").iterdir())
    lab.run()
    assert len(lab.board.reports) == 1


def test_nothing_runs_without_an_approval(lab):
    lab.run()
    assert lab.pushed() == "" and lab.board.reports == [] and lab.board.offers == lab.commands


def test_a_failure_is_told_with_its_code_and_the_output_stays_here(lab):
    script(lab, "print('made-up private output'); raise SystemExit(3)")
    lab.approve("mark")
    lab.run()
    assert lab.board.reports == [("failed", 3, "")]
    logs = [f.read_text() for f in (ar.runner_home() / "logs").iterdir()]
    assert "made-up private output" in logs[0]


# --- ways to get past it ------------------------------------------------------------------------------------------


def test_scripts_and_settings_the_agent_planted_in_its_folder_never_run(lab):
    trace = (lab.tmp / "planted").as_posix()
    hooks = lab.agent / ".git" / "hooks"
    hooks.mkdir(exist_ok=True)
    for name in ("pre-push", "post-checkout", "reference-transaction", "post-index-change", "pre-commit"):
        (hooks / name).write_text(f"#!/bin/sh\necho {name} >> '{trace}'\n", "utf-8", newline="\n")
        (hooks / name).chmod(0o755)
    evil = f"sh -c \"echo setting >> '{trace}'\""
    for name in ("core.fsmonitor", "core.sshCommand", "credential.helper", "uploadpack.packObjectsHook", "alias.push"):
        subprocess.run(["git", "-C", str(lab.agent), "config", name, evil if name != "alias.push" else "!" + evil], check=True)
    git_config = ["git", "-C", str(lab.agent), "config"]
    subprocess.run([*git_config, "remote.origin.url", "https://elsewhere.example.test/x.git"], check=True)
    lab.approve()
    lab.run()
    assert lab.pushed() == lab.commit
    assert not Path(trace).exists()


@pytest.mark.parametrize("change", [{"command": PUSH + " --force"}, {"action": "publish"}, {"action": "mark"}])
def test_a_command_that_isnt_word_for_word_the_one_saved_here_is_refused(lab, change):
    lab.approve(**{**change, "command": change.get("command", PUSH)})
    lab.run()
    assert lab.board.reports == [("refused", None, "other_command")] and not lab.board.used and lab.pushed() == ""


@pytest.mark.parametrize("commit", ["f" * 40, "main", "--upload-pack=x", ""])
def test_a_commit_that_isnt_there_or_isnt_a_commit_is_refused(lab, commit):
    lab.approve(commit=commit)
    lab.run()
    assert lab.board.reports == [("refused", None, "no_commit")] and not lab.board.used


def test_a_program_the_project_brings_along_isnt_used_in_place_of_a_real_one(lab):
    for name in ("madeup-tool", "madeup-tool.bat", "madeup-tool.exe", "madeup-tool.cmd"):
        (lab.agent / name).write_text("echo no", "utf-8")
    lab.commit = lab.save("a planted program")
    lab.commands["tool"] = "madeup-tool go"
    lab.approve("tool")
    lab.run()
    assert lab.board.reports == [("refused", None, "no_program")]
    copy = lab.tmp / "copy"
    copy.mkdir()
    for command in ("../outside/run", "./missing"):
        with pytest.raises(ar.Refused, match="no_program"):
            ar.program_for(command, copy)


def test_the_boards_no_means_it_doesnt_run(lab):
    lab.approve()
    r = lab.runner()
    lab.board.start = lambda job: {"state": "no", "reason": "You took it back"}
    r.tick()
    assert lab.pushed() == "" and lab.board.reports == []


def test_the_agent_in_the_same_account_stops_it_except_in_practice(lab):
    lab.approve()
    worker.home().mkdir(exist_ok=True)
    (worker.home() / "worker.json").write_text("{}")
    with pytest.raises(worker.WorkerError, match="same account"):
        lab.runner().tick()
    assert lab.pushed() == ""
    lab.practice = True
    lab.run()
    assert lab.pushed() == lab.commit


def test_the_boards_no_makes_it_wait_like_any_other_round(lab):
    lab.approve()
    r = lab.runner()
    lab.board.start = lambda job: {"state": "no", "reason": "Another command is still running"}
    assert r.tick() is False


@pytest.mark.parametrize("name", ["node_modules", "NODE_MODULES", ".cargo"])
def test_something_planted_above_the_runners_folder_stops_it(lab, monkeypatch, name):
    monkeypatch.setattr(ar, "mine", lambda: lab.tmp / "runner-home")  # so the test folder above it is open to others
    monkeypatch.setattr(ar, "others_can_change", lambda p: False)
    if os.name != "nt":
        monkeypatch.setattr(ar.os, "getuid", lambda: -1)  # as if another account had made it
        name = name.lower()
    (lab.tmp / name).mkdir()
    lab.approve()
    lab.run()
    assert lab.board.reports == [("refused", None, "planted")] and lab.pushed() == "" and not lab.board.used


def test_something_planted_at_the_last_moment_stops_it_too(lab, monkeypatch):
    looks = iter(["", "C:/node_modules"])
    monkeypatch.setattr(ar, "planted", lambda copy: next(looks))
    lab.approve()
    lab.run()
    assert lab.board.reports == [("not_run", None, "")] and lab.pushed() == ""


def test_a_program_other_accounts_can_change_isnt_run(lab, monkeypatch):
    folder = lab.tmp / "open-tools"
    folder.mkdir()
    tool = folder / ("madeup-tool.exe" if os.name == "nt" else "madeup-tool")
    tool.write_text("#!/bin/sh\n", "utf-8")
    tool.chmod(0o755)
    if os.name == "nt":
        monkeypatch.setattr(ar, "mine", lambda: lab.tmp / "runner-home")
    else:
        folder.chmod(0o777)
    monkeypatch.setenv("PATH", str(folder))
    with pytest.raises(ar.Refused, match="open_program"):
        ar.find_program("madeup-tool")


def test_a_git_folder_that_points_elsewhere_is_refused(lab):
    git_dir = lab.agent / ".git"
    lab.approve()
    info = git_dir / "objects" / "info"
    info.mkdir(exist_ok=True)
    (info / "alternates").write_text(str(lab.remote / "objects"), "utf-8")
    lab.run()
    assert lab.board.reports == [("refused", None, "agent_git")]
    (info / "alternates").unlink()
    with open(git_dir / "config", "a", encoding="utf-8") as f:
        f.write("[include]\n\tpath = //elsewhere.example.test/share/x\n")
    with pytest.raises(ar.Refused, match="agent_git"):
        ar.git_folder(lab.agent)
    git_dir.rename(lab.agent / "old-git")
    for target in ("\\\\elsewhere.example.test\\share", "//elsewhere.example.test/share", ""):
        git_dir.write_text(f"gitdir: {target}\n", "utf-8")
        with pytest.raises(ar.Refused, match="agent_git"):
            ar.git_folder(lab.agent)


def test_a_second_working_folder_of_the_project_works(lab):
    second = lab.tmp / "second"
    git(lab.agent, "worktree", "add", "-q", "-b", "agent", str(second))
    (second / "menu.md").write_text("Rye $6\n", "utf-8")
    git(second, "commit", "-qam", "Rye")
    lab.commit, lab.agent = git(second, "rev-parse", "HEAD"), second
    lab.approve()
    lab.run()
    assert lab.pushed() == lab.commit


def test_a_link_in_the_commit_that_leads_out_of_the_copy_is_refused(lab):
    blob = subprocess.run(["git", "-C", str(lab.agent), "hash-object", "-w", "--stdin"], input=str(lab.agent / "menu.md").encode(),
                          capture_output=True, check=True).stdout.decode().strip()
    git(lab.agent, "update-index", "--add", "--cacheinfo", f"120000,{blob},mark.py")
    git(lab.agent, "commit", "-qm", "a link")
    lab.commit = git(lab.agent, "rev-parse", "HEAD")
    lab.approve()
    lab.run()
    made_a_link = os.name != "nt"  # Windows writes it as plain text, which leads nowhere
    assert (lab.board.reports == [("refused", None, "links_outside")]) is made_a_link


def test_what_a_command_leaves_running_ends_with_it(lab):
    beat = lab.tmp / "beat"
    child = f"import time\nwhile True:\n    open({beat.as_posix()!r}, 'a').write('x'); time.sleep(0.05)"
    script(lab, "import subprocess, sys, time, pathlib\n"
                f"subprocess.Popen([sys.executable, '-c', {child!r}])\n"
                f"while not pathlib.Path({beat.as_posix()!r}).exists():\n    time.sleep(0.05)\n")
    lab.approve("mark")
    lab.run()
    assert lab.board.reports == [("ok", 0, "")]
    time.sleep(0.3)
    size = beat.stat().st_size
    time.sleep(0.5)
    assert beat.stat().st_size == size


def test_a_copy_that_cant_be_removed_doesnt_stop_the_runner(lab, monkeypatch):
    real = ar.remove

    def held(folder):
        if folder.exists():
            raise PermissionError("held")
        real(folder)

    monkeypatch.setattr(ar, "remove", held)
    lab.approve()
    lab.run()
    assert lab.board.reports == [("ok", 0, "")]


# --- a crash or a lost connection at each moment --------------------------------------------------------------------


class Crash(BaseException):
    pass


def test_a_crash_while_the_command_runs_is_reported_as_not_sure_and_never_repeated(lab, monkeypatch):
    lab.approve()
    real = ar.Runner.launch

    def dies(self, *a):
        real(self, *a)
        raise Crash

    monkeypatch.setattr(ar.Runner, "launch", dies)
    with pytest.raises(Crash):
        lab.runner().tick()
    monkeypatch.setattr(ar.Runner, "launch", lambda *a: pytest.fail("it ran again"))
    lab.run()
    assert lab.board.reports == [("unknown", None, "")]


def test_a_crash_before_the_command_started_is_reported_as_didnt_run(lab, monkeypatch):
    lab.approve()

    def dies(job):
        lab.board.used = True
        raise Crash

    monkeypatch.setattr(lab.board, "start", dies)
    with pytest.raises(Crash):
        lab.runner().tick()
    lab.run()
    assert lab.board.reports == [("not_run", None, "")] and lab.pushed() == ""


@pytest.mark.parametrize("moment", ["start", "start-after"])
def test_a_connection_lost_at_the_start_means_it_doesnt_run(lab, moment):
    lab.approve()
    lab.board.fail = moment
    lab.run()
    assert lab.board.reports == [("not_run", None, "")] and lab.pushed() == ""


def test_a_report_that_didnt_arrive_is_sent_again_without_running_again(lab, monkeypatch):
    lab.approve()
    lab.board.fail = "done"
    r = lab.runner()
    r.tick()
    with pytest.raises(worker.Offline):
        r.tick()
    monkeypatch.setattr(ar.Runner, "launch", lambda *a: pytest.fail("it ran again"))
    lab.run()
    assert lab.board.reports == [("ok", 0, "")]


def test_a_command_that_never_ends_is_stopped_and_reported_as_not_sure(lab, monkeypatch):
    monkeypatch.setattr(ar, "RUN_MAX", 1)
    script(lab, "import time; time.sleep(60)")
    lab.approve("mark")
    lab.run()
    assert lab.board.reports == [("unknown", None, "")]


# --- setting it up ------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("line", ["push main", "= x", "push = ", "a;b = x", "push = git push; rm -rf x", "push = git push *",
                                  "push = echo $(x)", "push at commit x = git push", 'push = git commit -m "x', "push = " + "x" * 301])
def test_a_command_that_isnt_one_exact_command_is_refused(line):
    with pytest.raises(worker.WorkerError):
        ar.check_named(line)


def test_the_address_may_not_hold_a_password(lab):
    assert ar.check_remote(" https://example.test/harbor.git ") == "https://example.test/harbor.git"
    for bad in ("https://dana:made-up@example.test/x.git", "ext::sh -c x", "--upload-pack=x", "a b"):
        with pytest.raises(worker.WorkerError):
            ar.check_remote(bad)


def test_adding_a_project_saves_what_was_typed_and_shows_no_key(lab, monkeypatch, capsys):
    monkeypatch.setattr(ar.getpass, "getpass", lambda _: KEY)
    monkeypatch.setattr(ar, "Board", lambda p: lab.board)
    args = SimpleNamespace(board="https://board.example.test", folder=str(lab.agent), command=[f"Push  Main = {PUSH}"],
                           remote="https://example.test/harbor.git", practice=False, project=None)
    assert ar.add(args) == 0
    saved = json.loads((ar.runner_home() / "runner.json").read_text("utf-8"))["projects"]
    assert saved[0]["commands"] == {"push main": PUSH} and saved[0]["remote"] == "https://example.test/harbor.git"
    assert KEY not in capsys.readouterr().out
    monkeypatch.setattr(ar.getpass, "getpass", lambda _: "rbw_" + "0" * 64)
    with pytest.raises(worker.WorkerError, match="isn't a runner key"):
        ar.add(args)
    assert worker.hide(f"x {KEY} y") == worker.hide("x rbw_" + "0" * 64 + " y")


# --- several folders in one project -------------------------------------------------------------------------------


def second_folder(lab):
    """Another repo of the same project, with an action and a commit of its own."""
    other = Lab(lab.tmp / "demo")
    (other.agent / "menu.md").write_text("The demo page", "utf-8")
    other.commit = other.save("Demo page")
    return other


def test_each_command_runs_in_its_own_folders_commit(lab):
    (lab.tmp / "demo").mkdir()
    demo = second_folder(lab)
    folders = [ar.Project("https://board.example.test", KEY, str(lab.agent), {"push main": PUSH}, lab.remote.as_posix()),
               ar.Project("https://board.example.test", KEY, str(demo.agent), {"push demo": PUSH}, demo.remote.as_posix())]
    assert [len(x) for x in ar.by_project([*folders, ar.Project("https://board.example.test", KEY[:-1] + "1", "x")])] == [2, 1]
    r = ar.Runner(folders, lab.board)
    lab.approve("push demo", command=PUSH, commit=demo.commit)
    lab.run(r)
    assert lab.board.offers == {"push main": PUSH, "push demo": PUSH}
    assert demo.pushed() == demo.commit and lab.pushed() == ""


def test_a_commit_of_another_folder_is_refused(lab):
    (lab.tmp / "demo").mkdir()
    demo = second_folder(lab)
    folders = [ar.Project("https://board.example.test", KEY, str(lab.agent), {"push main": PUSH}, lab.remote.as_posix()),
               ar.Project("https://board.example.test", KEY, str(demo.agent), {"push demo": PUSH}, demo.remote.as_posix())]
    lab.approve("push main", commit=demo.commit)
    lab.run(ar.Runner(folders, lab.board))
    assert lab.board.reports == [("refused", None, "no_commit")] and lab.pushed() == demo.pushed() == ""


def test_adding_one_more_folder_uses_the_projects_key_and_names_must_differ(lab, monkeypatch, capsys):
    (lab.tmp / "demo").mkdir()
    demo = second_folder(lab)
    asked = []
    monkeypatch.setattr(ar.getpass, "getpass", lambda q: asked.append(q) or KEY)
    monkeypatch.setattr(ar, "Board", lambda p: lab.board)

    def add(folder, line, project=None):
        return ar.add(SimpleNamespace(board="https://board.example.test", folder=str(folder), command=[line], remote="", practice=False, project=project))

    monkeypatch.setattr(ar, "_ask", lambda q: "")
    add(lab.agent, f"push main = {PUSH}")
    with pytest.raises(worker.WorkerError, match="already the name of a command"):
        add(demo.agent, f"push main = {PUSH}", "Harbor site")
    add(demo.agent, f"push demo = {PUSH}", "Harbor site")
    assert len(asked) == 1  # the project's key is known; it is shown only once on the board
    saved = ar.load()
    assert [list(p.commands) for p in saved] == [["push main"], ["push demo"]] and len({p.key for p in saved}) == 1
    assert lab.board.offers == {"push main": PUSH, "push demo": PUSH}
    assert "now with 2 folders" in capsys.readouterr().out
    # A folder that moves to another project leaves the others where they are; a new key for the project is for them all.
    for answer, new, keys in (("no", "rbr_" + "2" * 64, 2), ("", "rbr_" + "0" * 64, 1), ("yes", "rbr_" + "3" * 64, 1)):
        monkeypatch.setattr(ar.getpass, "getpass", lambda q, new=new: new)
        monkeypatch.setattr(ar, "_ask", lambda q, answer=answer: answer)
        add(lab.agent, f"push main = {PUSH}")
        assert len({p.key for p in ar.load()}) == keys and len(ar.load()) == 2
    monkeypatch.setattr(ar, "_ask", lambda q: "")
    with pytest.raises(worker.WorkerError, match="has no project"):
        add(demo.tmp, f"push demo = {PUSH}", "Another")
