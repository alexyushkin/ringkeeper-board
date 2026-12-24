"""The runner: a small program in the user's own account that runs the commands they approved on the board, and nothing else.

`board runner add` connects it to a project, once for each folder (repo) of it; `board runner run` keeps it going. The agent works in another account of the
computer, without the user's sign-ins, so it can't publish or push whatever it tries. It asks for an action by name, the
user approves that one on the board page, and this program runs it.

What keeps it safe:
- The commands are typed here, on this computer. The board says which of them is approved, never what to run: a command
  that isn't word for word the one saved here is refused. Each command belongs to one folder of the project, and only a
  commit from that folder is ever used for it. Which folder that is stays on this computer.
- It never runs in the agent's folder. It makes a clean copy of exactly the approved commit first, so nothing the agent
  left there (a git script, a changed setting, an uncommitted file) comes along. Tools that look for their parts in the
  folders above, and programs in folders other accounts can change, are checked for before the command starts.
- The board uses the approval up before the command starts, and gives the go-ahead once. If anything goes wrong around
  that moment, the command is reported as "didn't run" or "not sure it finished". It is never run again by itself.
- The command's output stays on this computer. The board only hears how it ended."""

from __future__ import annotations

import getpass
import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

from board import worker
from board.worker import Offline, OnlyOne, WorkerError, WrongKey, _ask, _plain, _save, check_address, hide, runner_home, say

POLL = max(1.0, float(os.environ.get("BOARD_RUNNER_POLL") or 15))
RUN_MAX = 30 * 60  # seconds one command may take; the board gives up on it after two hours
MAX_ACTIONS = 40
GIT_WAIT = 300
NAME = re.compile(r"[a-z0-9][a-z0-9 _.-]{0,59}")
COMMIT = re.compile(r"[0-9a-f]{40}")
SAME_ACCOUNT = ("The agent's worker is set up in this same account, so the agent could use your sign-ins and publish without "
                "asking you. Set the worker up in a separate account of this computer that has none of them. To only try "
                "things out with a made-up project, add it with --practice.")


# --- setup --------------------------------------------------------------------------------------------------------


@dataclass
class Project:
    """One folder of a project, with the commands for it. A project with several folders has one of these for each, with
    the same key."""
    board: str
    key: str
    folder: str  # where the agent works; it is only ever read, to copy a commit from
    commands: dict[str, str] = field(default_factory=dict)  # name -> the exact command
    remote: str = ""  # what "origin" means in the clean copy, as the user confirmed it: never the agent folder's own setting
    practice: bool = False
    source: str = ""  # the folder's git folder, found when the project was added; never looked up again from the agent's files
    name: str = ""  # what the board calls the project


def load() -> list[Project]:
    try:
        found = json.loads((runner_home() / "runner.json").read_text("utf-8"))["projects"]
    except FileNotFoundError:
        return []
    return [Project(**p) for p in found]


def check_named(line: str) -> tuple[str, str]:
    """`push main = git push origin HEAD:main`: a name to ask for it by, and the one exact command."""
    name, sep, command = line.partition("=")
    name, command = " ".join(name.split()).lower(), " ".join(command.split())
    if not sep or not NAME.fullmatch(name) or " at commit " in f" {name} ":
        raise WorkerError(f'"{line}" can\'t be read. Write a name, = and the command, such as: push main = git push origin HEAD:main')
    command = worker.check_command(command)
    if "*" in command:
        raise WorkerError(f'"{command}" isn\'t one exact command. An approval is for exactly what it says, so leave out the *.')
    if len(command) > 300:
        raise WorkerError("A command can be up to 300 characters.")
    try:
        shlex.split(command)
    except ValueError:
        raise WorkerError(f'"{command}" has a quote that isn\'t closed.') from None
    return name, command


def check_remote(text: str) -> str:
    text = text.strip()
    if "::" in text or text.startswith("-") or re.search(r"\s", text):
        raise WorkerError("That isn't a git address, such as https://github.com/you/project.git.")
    if re.match(r"\w+://[^/@]*:[^/@]*@", text):
        raise WorkerError("That address holds a password or token. Leave it out: git uses the sign-in you already have.")
    return text


def by_project(folders: list[Project]) -> list[list[Project]]:
    """The saved folders, those of one project together."""
    out: dict[tuple[str, str], list[Project]] = {}
    for p in folders:
        out.setdefault((p.board, p.key), []).append(p)
    return list(out.values())


def all_commands(folders: list[Project]) -> dict[str, str]:
    return {n: c for p in folders for n, c in p.commands.items()}


def separate(practice: bool) -> None:
    """The runner has the user's sign-ins, so the agent must not live in the same account."""
    if not practice and (worker.home() / "worker.json").exists():
        raise WorkerError(SAME_ACCOUNT)


# --- the board ----------------------------------------------------------------------------------------------------


class Board:
    """The three calls a runner key can make."""

    def __init__(self, p: Project):
        import httpx2

        self.http = httpx2.Client(base_url=p.board, timeout=30, follow_redirects=False,
                                  headers={"Authorization": f"Bearer {p.key}", "User-Agent": "ringkeeper-board-runner"})
        self._errors = httpx2.HTTPError

    def _call(self, path: str, body: dict) -> dict:
        try:
            r = self.http.post(path, json=body)
            if r.status_code == 401:
                raise WrongKey("The board doesn't take this runner key any more: the runner was turned off, or a new key was "
                               "made. Make a new key on the project page and run `board runner add` again.")
            if r.status_code != 200:
                raise Offline(f"the board answered with error {r.status_code}")
            answer = r.json()
        except (self._errors, ValueError) as e:
            raise Offline(type(e).__name__) from None
        if not isinstance(answer, dict):
            raise Offline("the board's answer can't be read")
        return answer

    def next(self, commands: dict[str, str]) -> dict:
        return self._call("/runner/next", {"actions": [{"name": n, "command": c} for n, c in commands.items()]})

    def start(self, job: dict) -> dict:
        return self._call("/runner/start", {k: job[k] for k in ("id", "command", "commit", "revision")})

    def done(self, id_: int, outcome: str, code: int | None = None, reason: str = "") -> dict:
        return self._call("/runner/done", {"id": id_, "outcome": outcome, "code": code, "reason": reason})


# --- the clean copy -----------------------------------------------------------------------------------------------


class Refused(Exception):
    """It can't be run, found out before anything started. The board knows the codes."""


def mine() -> Path:
    """This account's own folder, which other accounts can't write in."""
    return Path.home().resolve()


def others_can_change(program: Path) -> bool:
    """Whether another account, so also the agent's, could put its own program there. On Windows that is any folder outside
    this account's own, Windows and Program Files: folders made in C:\\ are open to every account."""
    if os.name == "nt":
        safe = [os.environ.get(x) for x in ("ProgramFiles", "ProgramFiles(x86)", "ProgramW6432", "SystemRoot")]
        if os.environ.get("ProgramData"):
            safe.append(os.path.join(os.environ["ProgramData"], "chocolatey"))  # it closes its own folder
        homes = [mine(), *(Path(x).resolve() for x in safe if x)]
        return not all(any(p.is_relative_to(h) for h in homes) for p in (program.absolute(), program.resolve()))
    real = program.resolve()
    return any(p.stat().st_mode & stat.S_IWOTH for p in (real, real.parent, program.absolute().parent))


def planted(copy: Path) -> str:
    """Something in a folder above the copy that a tool could pick up from there (node looks for node_modules in every
    folder up to the top, others for .cargo and the like), in a folder where another account can add it. "" when nothing."""
    for up in copy.resolve().parents:
        if up == mine() or up.is_relative_to(mine()):
            continue
        try:
            for x in os.scandir(up):
                if x.name.lower() != "node_modules" and not x.name.startswith("."):
                    continue
                if os.name == "nt" or x.stat(follow_symlinks=False).st_uid not in (0, os.getuid()):
                    return x.path
        except OSError:
            continue
    return ""


def find_program(name: str) -> str | None:
    """A program on this computer. Never one found through the current folder: that could be the project's own file."""
    os.environ["NoDefaultCurrentDirectoryInExePath"] = "1"
    found = shutil.which(name)
    if not found or not Path(found).is_absolute():
        return None
    if others_can_change(Path(found)):
        say(f"Other accounts of this computer can change {found}. Move that program, or type its full path in the command if "
            "you are sure of it.")
        raise Refused("open_program")
    return found


# The agent owns the folder, so its git folder may point anywhere. Following that would read other folders, or another
# computer's, with the user's sign-ins.


def _points_to(file: Path, start: str, base: Path) -> Path:
    text = file.read_text("utf-8")[:4000].strip()
    if not text.startswith(start):
        raise Refused("agent_git")
    where = text[len(start):].strip()
    if not where or where.startswith(("\\\\", "//", "\\??", "/\\", "\\/")) or "\n" in where:
        raise Refused("agent_git")
    return Path(os.path.normpath(base / where))


def check_source(source: Path) -> Path:
    """A git folder that stands by itself: no links, no borrowed objects, no settings from elsewhere."""
    try:
        parts = [source, *source.parents, *(source / x for x in ("objects", "refs", "HEAD", "config", "packed-refs"))]
        if not source.is_dir() or any(x.is_symlink() or x.is_junction() for x in parts) or (source / "commondir").exists() or \
                any((source / "objects" / "info" / x).exists() for x in ("alternates", "http-alternates")):
            raise Refused("agent_git")
        for x in ("config", "config.worktree"):
            if (source / x).exists() and re.search(r"\[\s*include", (source / x).read_text("utf-8", "replace"), re.I):
                raise Refused("agent_git")
    except OSError:
        raise Refused("agent_git") from None
    return source


def git_folder(folder: Path) -> Path:
    """The git folder of the project's folder, also when that is a second working folder (a git worktree)."""
    at = folder / ".git"
    try:
        if at.is_file() and not at.is_symlink():
            at = _points_to(at, "gitdir:", folder)
            if (at / "commondir").is_file():
                at = _points_to(at / "commondir", "", at)
    except (OSError, UnicodeDecodeError):
        raise Refused("agent_git") from None
    return check_source(at)


def git(args: list[str], cwd: Path) -> subprocess.CompletedProcess:
    """Git with none of its usual settings, so neither the agent's folder nor this account's own setup can add a step."""
    program = find_program("git")
    if not program:
        raise WorkerError("Git isn't installed here.")
    settings = runner_home() / "git.settings"
    # The folder belongs to the agent's account. Git would refuse to read it without this; it applies to this copy only.
    settings.write_text("[safe]\n\tdirectory = *\n", "utf-8")
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env |= {"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": str(settings), "GIT_TERMINAL_PROMPT": "0", "GIT_NO_LAZY_FETCH": "1"}
    return subprocess.run([program, "-c", f"core.hooksPath={runner_home() / 'no-hooks'}", "-c", "protocol.version=2",
                           "-c", "core.fsmonitor=false", *args], cwd=cwd, env=env, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL, timeout=GIT_WAIT)


def remove(folder: Path) -> None:
    def writable(fn, path, _):
        os.chmod(path, stat.S_IWRITE)
        fn(path)

    if folder.exists():
        shutil.rmtree(folder, onexc=writable)


def tidy(folder: Path) -> None:
    """Removes it if it can. Something may still hold a file in it; the next start tries again."""
    try:
        remove(folder)
    except OSError:
        pass


def links_outside(copy: Path) -> bool:
    """Whether a link in the commit leads out of the copy, for example back into the agent's folder, where it could still
    change."""
    for line in git(["ls-tree", "-r", "-z", "HEAD"], copy).stdout.split("\0"):
        if line.startswith("120000 "):
            at = copy / line.split("\t", 1)[1]
            if at.is_symlink() and not Path(os.path.realpath(at)).is_relative_to(copy.resolve()):
                return True
    return False


def clean_copy(p: Project, commit: str, to: Path) -> None:
    """Exactly that commit, in a new folder, checked by its own hash."""
    if not COMMIT.fullmatch(commit):
        raise Refused("no_commit")
    source = check_source(Path(p.source)) if p.source else git_folder(Path(p.folder))
    try:
        remove(to)
        to.mkdir(parents=True)
        if git(["init", "-q", "--template=", "."], to).returncode:
            raise Refused("copy_failed")
        if git(["fetch", "-q", "--no-tags", str(source), commit], to).returncode:
            raise Refused("no_commit")
        if git(["checkout", "-q", "--detach", commit], to).returncode or \
                git(["rev-parse", "HEAD"], to).stdout.strip() != commit:
            raise Refused("copy_failed")
        if links_outside(to):
            raise Refused("links_outside")
        if p.remote and git(["remote", "add", "origin", p.remote], to).returncode:
            raise Refused("copy_failed")
    except (OSError, subprocess.TimeoutExpired):
        raise Refused("copy_failed") from None


def program_for(command: str, copy: Path) -> list[str]:
    """The command as a program and its words: no shell reads it, so nothing in it can start a second command."""
    words = shlex.split(command)
    if Path(words[0]).is_absolute():  # a full path the user typed on this computer
        if not Path(words[0]).is_file() or Path(words[0]).resolve().is_relative_to(copy.resolve()):
            raise Refused("no_program")
        return words
    if "/" in words[0]:  # the project's own script, from the approved commit
        own = (copy / words[0]).resolve()
        if not own.is_file() or not own.is_relative_to(copy.resolve()):
            raise Refused("no_program")
        return [str(own), *words[1:]]
    found = find_program(words[0])
    if not found or Path(found).resolve().is_relative_to(copy.resolve()):
        raise Refused("no_program")
    return [found, *words[1:]]


# --- the loop -----------------------------------------------------------------------------------------------------


class Runner:
    """One project, with one folder or more. What it is doing is saved before each step, so a restart never runs anything
    twice."""

    def __init__(self, folders: Project | list[Project], board: Board | None = None):
        import hashlib

        self.folders = folders if isinstance(folders, list) else [folders]
        p = self.folders[0]
        self.commands = all_commands(self.folders)
        self.name = p.name or Path(p.folder).name
        self.board = board or Board(p)
        self.mark = hashlib.sha256(p.key.encode()).hexdigest()[:12]
        self.path = runner_home() / f"state-{self.mark}.json"
        self.last = ""
        try:
            self.job = json.loads(self.path.read_text("utf-8"))
        except (FileNotFoundError, ValueError):
            self.job = {}
        phase = self.job.get("phase")
        if phase == "starting":  # the go-ahead was asked for, but the command wasn't started
            self.ended("not_run")
        elif phase == "running":
            say(f'The last time, this program ended while "{self.job.get("action")}" was running. Look whether it finished; '
                "it won't be run again by itself.")
            self.ended("unknown")

    def note(self, text: str) -> None:
        if text != self.last:
            say(text)
            self.last = text

    def save(self, **job) -> None:
        self.job = job
        _save(self.path, job)

    def ended(self, outcome: str, code: int | None = None, reason: str = "") -> None:
        self.save(phase="report", id=self.job["id"], action=self.job.get("action", ""), outcome=outcome, code=code, reason=reason)

    def tick(self) -> bool:
        """One round. True when there may be more to do at once."""
        j = self.job
        if j.get("phase") == "report":
            self.board.done(j["id"], j["outcome"], j["code"], j["reason"])
            self.save()
            return True
        separate(all(p.practice for p in self.folders))
        got = self.board.next(self.commands)
        if got.get("state") != "run":
            self.note(got.get("reason") or f'Connected to "{got.get("project")}". Nothing is approved right now.')
            return False
        return self.do(got)

    def do(self, got: dict) -> bool:
        """Runs one approved command. False when the board said no: then the next round waits, like any other."""
        job = {k: got.get(k) for k in ("id", "action", "command", "commit", "revision")}
        self.last = ""
        say(f'Approved by {got.get("approved_by")} on {got.get("approved_at")}: "{job["action"]}" for version {job["revision"]}.')
        copy = runner_home() / "copies" / f"{self.mark}-{int(job['id'])}"
        self.job = {"id": job["id"], "action": job["action"]}
        try:
            folder = next((p for p in self.folders if str(job["action"]) in p.commands), None)
            if not folder or folder.commands[str(job["action"])] != job["command"]:
                raise Refused("other_command")
            clean_copy(folder, str(job["commit"]), copy)
            argv = program_for(job["command"], copy)
            if found := planted(copy):
                say(f"{found} is above the runner's folder, where other accounts can add things and tools look for their parts. "
                    "Look at it, and delete it if it isn't yours.")
                raise Refused("planted")
        except Refused as e:
            say(f"It can't be run: {REFUSED[str(e)]}. Nothing was started.")
            tidy(copy)
            self.ended("refused", reason=str(e))
            return True
        self.save(phase="starting", **job)
        try:
            answer = self.board.start(job)
        except Offline:
            # The board may have taken the start. Nothing ran here, and it is safer to ask the user again than to run it now.
            say("The connection was lost at the moment of starting, so it wasn't run.")
            tidy(copy)
            self.ended("not_run")
            return True
        if answer.get("state") != "go":
            self.note(f"The board didn't let it start: {answer.get('reason')}.")
            tidy(copy)
            self.save()
            return False
        self.save(phase="running", **job)
        outcome, code = self.launch(argv, copy, int(job["id"]))
        self.ended(outcome, code)
        tidy(copy)
        return True

    def launch(self, argv: list[str], copy: Path, id_: int) -> tuple[str, int | None]:
        logs = runner_home() / "logs"
        logs.mkdir(parents=True, exist_ok=True)
        log = logs / f"{self.mark}-{id_}.log"
        say(f"Running: {shlex.join([Path(argv[0]).stem, *argv[1:]])}")
        env = {k: v for k, v in os.environ.items() if not k.startswith("BOARD_")}
        with open(log, "wb") as out:
            if planted(copy):  # looked at again at the last moment
                say("Something was added above the runner's folder just now, so it wasn't started.")
                return "not_run", None
            try:
                proc = subprocess.Popen(argv, cwd=copy, env=env, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                                        start_new_session=os.name != "nt", creationflags=worker.PAUSED)
                end_all = worker.tie(proc)
            except WorkerError as e:
                say(str(e))
                return "not_run", None
            except OSError as e:
                say(f"It didn't start: {type(e).__name__}.")
                return "not_run", None
            try:
                code = proc.wait(timeout=RUN_MAX)
            except subprocess.TimeoutExpired:
                say(f"It was stopped after {RUN_MAX // 60} minutes. Look how far it got.")
                return "unknown", None
            finally:
                if proc.poll() is None:
                    worker.kill_tree(proc)
                end_all()  # also what it left running in the background
        say(("It finished without an error." if code == 0 else f"It failed (exit code {code}).") + f" What it printed: {log}")
        return ("ok" if code == 0 else "failed"), code


REFUSED = {"other_command": "the board's command isn't the one saved on this computer",
           "no_commit": "that commit isn't in the folder this command is for", "copy_failed": "a clean copy of that commit couldn't be made",
           "no_program": "the program it starts isn't on this computer",
           "open_program": "other accounts can change the program it starts",
           "planted": "something was added above the runner's folder that a tool could pick up",
           "links_outside": "the commit has a link that leads out of the project",
           "agent_git": "the project's git folder points somewhere else"}


# --- the commands -------------------------------------------------------------------------------------------------


def _one_more(known: list[Project], wanted: str | None) -> Project | None:
    """The project this folder is one more folder of; None for a project of its own."""
    names = [p.name or Path(p.folder).name for p in known]
    if wanted is None:
        print("Is it one more folder of a project the runner already works for?")
        for i, n in enumerate(names, 1):
            print(f"  {i}. {n}")
        wanted = _ask("Its number, or Enter for another project: ")
    if not wanted:
        return None
    for i, (n, p) in enumerate(zip(names, known), 1):
        if wanted in (str(i), n):
            return p
    raise WorkerError(f'The runner has no project "{wanted}".')


def add(args) -> int:
    with OnlyOne(runner_home(), "The runner"):
        separate(args.practice)
        folder = worker.check_folder(args.folder or _ask("The project's folder, where the agent works: "))
        if folder.is_relative_to(runner_home().resolve()) or runner_home().resolve().is_relative_to(folder):
            raise WorkerError("That folder holds the runner's own files. Pick the project's own folder.")
        others = [p for p in load() if Path(p.folder) != folder]
        old = next((p for p in load() if Path(p.folder) == folder), None)
        known = [x[0] for x in by_project(others)]
        like = old  # whose board and key Enter keeps: this folder's own, or those of the project it is one more folder of
        if not old and known:
            like = _one_more(known, args.project)
        address = check_address(args.board or (_ask(f"Board address{f' (Enter keeps {like.board})' if like else ''}: ") if not like or old else "") or
                                (like.board if like else ""))
        key = ""
        if not like or old:
            key = getpass.getpass(f"Runner key{' (Enter keeps the one it has)' if old else ''} (it stays hidden while you paste it): ").strip()
        key = key or (like.key if like else "")
        if not re.fullmatch(r"rbr_[0-9a-f]{64}", key):
            raise WorkerError("That isn't a runner key. Copy the whole key from the project page; it starts with rbr_.")
        lines = args.command
        if lines is None:
            print("Commands you may want to approve, each with a name, one per line. Empty line to finish.\n"
                  "For example: push main = git push origin HEAD:main")
            lines = []
            while line := _ask("> "):
                lines.append(line)
            if not lines and old:
                lines = [f"{n} = {c}" for n, c in old.commands.items()]
        same = [p for p in others if old and old.key != key and (p.board, p.key) == (old.board, old.key)]
        if same and _ask(f"Is that a new key for the same project? Its other folders use the old one: {', '.join(p.folder for p in same)}. "
                         "(yes/no) ").lower() in ("y", "yes"):
            for p in same:
                p.board, p.key = address, key
        rest = [p for p in others if (p.board, p.key) == (address, key)]
        try:
            source = git_folder(folder)
        except Refused:
            raise WorkerError("That folder's git folder is missing or points somewhere else. Pick the project's own folder, "
                              "made with git clone or git worktree.") from None
        commands = dict(check_named(x) for x in lines)
        if not commands or len(commands) != len(lines) or len(commands) > MAX_ACTIONS:
            raise WorkerError(f"Give it between 1 and {MAX_ACTIONS} commands, each with its own name.")
        for p in rest:
            if twice := set(p.commands) & set(commands):
                raise WorkerError(f"\"{sorted(twice)[0]}\" is already the name of a command for {p.folder}. The board asks for a command by "
                                  "its name, so give each its own, such as \"publish export\" and \"publish demo\".")
        if len(commands) + len(all_commands(rest)) > MAX_ACTIONS:
            raise WorkerError(f"A project can have up to {MAX_ACTIONS} commands, over all its folders.")
        runner_home().mkdir(parents=True, exist_ok=True)
        remote = args.remote
        if remote is None:
            shown = (old.remote if old else "") or git(
                ["config", "--file", str(source / "config"), "--no-includes", "--get", "remote.origin.url"], runner_home()).stdout.strip()
            said = _ask(f"The git address \"origin\" stands for{f' (Enter for {hide(shown)})' if shown else ' (Enter for none)'}: ")
            remote = said or shown
        p = Project(address, key, str(folder), commands, check_remote(remote), args.practice, str(source))
        try:
            got = Board(p).next(all_commands([*rest, p]))
        except Offline as e:
            raise WorkerError(f"Can't reach the board at {address} ({e}). Check the address and the connection.") from None
        p.name = str(got.get("project") or "")
        _save(runner_home() / "runner.json", {"projects": [asdict(x) for x in [*others, p]]})
    print(f"Connected to \"{got.get('project')}\"{f', now with {len(rest) + 1} folders' if rest else ''}. The commands for {folder} wait for your approval each time:")
    for name, command in commands.items():
        print(f"  {name}: {command}")
    if args.practice:
        print("Practice only: the agent may be in this same account, so nothing keeps it from your sign-ins.")
    print("Start it with `board runner run`.")
    return 0


def run(args) -> int:
    with OnlyOne(runner_home(), "The runner"):
        projects = load()
        if not projects:
            raise WorkerError("No project is connected yet. On the board, open Projects, pick one, press \"Set up the "
                              "runner\", and run `board runner add` here.")
        for p in projects:
            separate(p.practice)
        tidy(runner_home() / "copies")
        worker.end_with_me()
        runners = [Runner(p) for p in by_project(projects)]
        say(f"The runner is on for {len(runners)} project{'s' if len(runners) > 1 else ''}. Stop it with Ctrl+C.")
        try:
            while runners:
                again = False
                for r in list(runners):
                    try:
                        again = r.tick() or again
                    except Offline as e:
                        r.note(f"Can't reach the board ({e}). Trying again.")
                    except WrongKey as e:
                        say(f"{r.name}: {e}")
                        runners.remove(r)
                if not again:
                    time.sleep(POLL)
        except KeyboardInterrupt:
            say("Stopped. Start it again any time.")
    return 0


def add_commands(sub) -> None:
    p = sub.add_parser("runner", help="run the commands you approved on the board, in your own account")
    r = p.add_subparsers(dest="runner", required=True)
    a = r.add_parser("add", help="connect this account to a project (it asks for what you leave out)")
    a.add_argument("--board", help="the board's address")
    a.add_argument("--folder", help="the project's folder, where the agent works")
    a.add_argument("--project", help="the project the runner already has that this is one more folder of")
    a.add_argument("--command", action="append", metavar="\"NAME = COMMAND\"",
                   help="a command you may want to approve, such as \"push main = git push origin HEAD:main\" (repeatable)")
    a.add_argument("--remote", help="the git address \"origin\" stands for")
    a.add_argument("--practice", action="store_true", help="only to try it out: allow the agent in this same account")
    a.set_defaults(fn=lambda args, _s: _plain(add, args))
    g = r.add_parser("run", help="wait for approvals and run them, until you press Ctrl+C")
    g.set_defaults(fn=lambda args, _s: _plain(run, args))
