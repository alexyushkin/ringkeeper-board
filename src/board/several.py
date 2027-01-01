"""Several tasks at once in one task session: what the lead writes to give them out, which can start, and how the
session as a whole stands. Pure functions with no storage; threads.py runs the rules of engine.py on each task
by itself (its own results, checks and approvals), and task_flow.py takes the posts.

A task names the seat that does it and, if needed, the tasks it waits for. It starts when each of those was accepted
and what the user approved for it went well, and when its seat has no other task going. A task that waits for one that
didn't end well never starts by itself: the lead decides.

Sessions opened before this change have no tasks of their own and go on in one line, as before.

The cloud board has the same rules in cloud/src/tasks.ts. Change both together."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from board.models import Turn
from board.revision import REVISION_RE
from board.turnfmt import APPROVE, FormatError, Parsed, parse_review, parse_task, split_sections

# open: given out, not started. The states in between are the same words as a session's status.
STATES = ("open", "running", "in_review", "flagged", "waiting_approval", "done")
# accepted: the lead accepted it and every step the user approved for it went well. not_done: accepted, but a step was
# declined or didn't finish well. stopped and dropped: the lead gave it up, after a result or before one.
OUTCOMES = ("", "accepted", "not_done", "stopped", "dropped")


@dataclass
class Task:
    id: int
    n: int
    round: int
    seat: str
    waits: list[int]
    state: str
    outcome: str
    text: str
    reason: str = ""  # what it waits for the user for, in words
    turn_id: int = 0  # the lead's post that gave it out
    created_at: float = 0.0
    started_at: float | None = None
    ended_at: float | None = None


def is_open(t: Task) -> bool:
    return t.state != "done"


def is_started(t: Task) -> bool:
    return t.state not in ("done", "open")


def _by_number(every: list[Task], ns: list[int]) -> list[Task]:
    return [t for n in ns for t in every if t.n == n]


def waits_on(t: Task, every: list[Task]) -> list[Task]:
    """The tasks this one still waits for."""
    return [x for x in _by_number(every, t.waits) if is_open(x)]


def failed_waits(t: Task, every: list[Task]) -> list[Task]:
    """The tasks it waits for that ended, but not well: it won't start by itself."""
    return [x for x in _by_number(every, t.waits) if not is_open(x) and x.outcome != "accepted"]


def builds_on(t: Task) -> list[int]:
    """The tasks whose results are shown with this one: those it waited for, and those it was started without waiting for
    ("Start anyway"), which are kept as a minus number so nothing waits for them any more."""
    return [abs(n) for n in t.waits]


def stuck(every: list[Task]) -> list[Task]:
    """Tasks the lead has to decide on, because one they wait for didn't end well."""
    return [t for t in every if t.state == "open" and failed_waits(t, every)]


def ready(every: list[Task]) -> list[Task]:
    """The tasks that can start now: at most one per seat, the lowest number first."""
    busy = {t.seat for t in every if is_started(t)}
    out = []
    for t in sorted(every, key=lambda x: x.n):
        if t.state != "open" or t.seat in busy or waits_on(t, every) or failed_waits(t, every):
            continue
        busy.add(t.seat)
        out.append(t)
    return out


def overall(every: list[Task]) -> str:
    """The session's status from its tasks: working while anything can go on without the user, otherwise what it waits
    for."""
    states = {t.state for t in every if is_started(t)}
    if not states or "running" in states or stuck(every):
        return "running"
    return "in_review" if "in_review" in states else "waiting_approval" if "waiting_approval" in states else "flagged"


def as_first_post(debate_id: str, t: Task, lead: str, name: str = "") -> Turn:
    """The task as the first post of its own line of work, so the rules read it like a session with one task."""
    return Turn(debate_id=debate_id, id=0, round=t.n, author=lead, role="lead", kind="task", content=t.text, name=name,
                started_at=t.created_at, finished_at=t.created_at if t.started_at is None else t.started_at)


def task_list(ns: list) -> str:
    """"task 1", "tasks 1, 2 and 4". Takes tasks or numbers."""
    said = [str(x.n if isinstance(x, Task) else x) for x in ns]
    return f"tasks {', '.join(said[:-1])} and {said[-1]}" if len(said) > 1 else f"task {said[0]}"


# --- what the lead writes ----------------------------------------------------------------------------

PLAN_SECTIONS = ["Task", "For", "Waits for", "Context", "Acceptance criteria", "Limits", "Drop", "Start anyway", APPROVE]
OWN_SECTIONS = ["Task", "Context", "Acceptance criteria", "Limits"]
_TASK_HEAD = re.compile(r"^\s*#{1,4}\s+\**\s*task(?:\s+#?(\d+))?\**\s*:?\s*$", re.I)
PLAN_HEAD = re.compile(r"^\s*#{1,4}\s+\**\s*(?:task(?:\s+#?\d+)?|drop|start anyway)\**\s*:?\s*$", re.I)
_EMPTY = re.compile(r"^[\W_]*(none|n/a)?[\W_]*$", re.I)
_NONE = re.compile(r"^[\W_]*$|^[\W_]*(none|nothing|no|n/a)\b(?!\s+of\b)", re.I)
_NUMBERED = re.compile(r"\btasks?\s*#?\s*(\d+(?:\s*(?:,|and|&)+\s*(?:tasks?\s*)?#?\d+)*)", re.I)
_BARE = re.compile(r"^[\s\d,&#-]*(?:and[\s\d,&#-]*)*$", re.I)

# The format of one task when the session has several seats that can do one; repeated for each task.
PLAN_FORMAT = """\
## Task
(exactly what to do, in a few sentences)

## For
(the seat that does it, by its name)

## Waits for
(the tasks that must be finished first, like "task 1"; none if it can start now)

## Context
(what the worker needs to know that it may not have)

## Acceptance criteria
- (checkable bullets: what a finished result must contain)

## Limits
- (what not to do; spend, outreach and production changes always need the user's approval)
"""


def review_format(revision: str, several: bool, approve: str = "") -> str:
    """The lead's review of one version, in a session with several tasks. `approve`: the part about publishing, when the
    user lets the lead decide on it."""
    head = f"## Reviewed\n{revision}\n\n" if revision else ""
    return head + f"""\
## Verdict
accept, revise or stop

## Notes
(for accept: a short assessment; for revise: exactly what to change; for stop: why)

{approve}## Task
(only if more work toward the goal is worth giving out now: the next task, then its {'For, Waits for, ' if several else ''}Context,
Acceptance criteria and Limits sections as in the task format{'. Repeat them all for each further task' if several else ''}. Leave them out otherwise.)
"""


@dataclass
class NewTask:
    n: int
    seat: str
    waits: list[int]
    text: str


@dataclass
class Plan:
    tasks: list[NewTask] = field(default_factory=list)
    drop: list[int] = field(default_factory=list)
    start: list[int] = field(default_factory=list)


@dataclass
class PlanFor:
    all: list[Task]
    seats: list[tuple[str, str]]  # the seats that can be given work: key and name
    usual: str  # the one that gets a task that names none
    most: int  # the most tasks this session may have
    per_round: bool = False  # whether the limit is that of a round, not of the session


def _numbers_in(text: str) -> list[int] | None:
    """The task numbers in "task 1 and 3"; None when the words name none."""
    if _NONE.search(text):
        return []
    out = [int(d) for m in _NUMBERED.finditer(text) for d in re.findall(r"\d+", m[1])]
    if not out and _BARE.search(text):
        out = [int(d) for d in re.findall(r"\d+", text)]
    return list(dict.fromkeys(out)) or None


def is_plan(text: str) -> bool:
    """Whether the lead's post gives out or drops tasks, and nothing else (no verdict on a result)."""
    return any(PLAN_HEAD.search(x) for x in text.splitlines()) and "Verdict" not in split_sections(text, ["Verdict"])


def cut(text: str) -> tuple[str, str]:
    """The lead's post up to its first new task, and the rest."""
    lines = text.splitlines()
    at = next((i for i, x in enumerate(lines) if PLAN_HEAD.search(x)), -1)
    return (text, "") if at < 0 else ("\n".join(lines[:at]), "\n".join(lines[at:]))


def _seat_in(words: str, f: PlanFor) -> str | None:
    w = re.sub(r"""^[-*\s"'`]+|["'`.\s]+$""", "", words).lower()
    return next((key for key, label in f.seats if w in (label.lower(), key.lower())), None)


def parse_plan(text: str, f: PlanFor) -> Plan:
    """Reads the tasks a post gives out, drops or starts anyway; FormatError has every problem in plain words."""
    problems: list[str] = []
    blocks: list[tuple[str, list[str]]] = []
    for line in re.sub(r"^\s*```[a-z]*\s*$", "", text, flags=re.I | re.M).splitlines():
        m = _TASK_HEAD.search(line)
        if m:
            blocks.append((m[1] or "", ["## Task"]))
        else:
            if not blocks:
                blocks.append(("", []))
            blocks[-1][1].append(line)
    names = ", ".join(f'"{label}"' for _, label in f.seats)
    known = {t.n: t for t in f.all}
    plan = Plan()

    def lists(what: str, words: str | None) -> list[int]:
        if words is None:
            return []
        ns = _numbers_in(words)
        if ns is None:
            problems.append(f"'{what}' must name the tasks by number, like \"task 2\"")
        return ns or []

    n = len(f.all)
    for said, lines in blocks:
        s = split_sections("\n".join(lines), PLAN_SECTIONS)
        plan.drop += lists("Drop", s.get("Drop"))
        plan.start += lists("Start anyway", s.get("Start anyway"))
        if "Task" not in s:
            continue
        n += 1
        lead = f"task {n}: " if len(blocks) > 1 or f.all else ""
        if said and int(said) != n:
            problems.append(f"{lead}you called it task {said}, but its number here is {n}. The new tasks are numbered in "
                            f"the order you write them, from {len(f.all) + 1}")
        own = "\n\n".join(f"## {x}\n{s[x]}" for x in OWN_SECTIONS if s.get(x))
        try:
            parse_task(own)
        except FormatError as e:
            problems += [lead + p for p in e.problems]
        words = s.get("For", "")
        seat = f.usual if _EMPTY.search(words) else _seat_in(words, f)
        if not seat:
            problems.append(f"{lead}no seat named \"{' '.join(words.split())[:60]}\" can take a task. These can: {names}")
        waits = _numbers_in(s.get("Waits for", ""))
        if waits is None:
            problems.append(f"{lead}'Waits for' must name tasks by number, like \"task 1\", or say none")
        plan.tasks.append(NewTask(n, seat or f.usual, waits or [], own))
    if len(f.all) + len(plan.tasks) > f.most:
        what = "round" if f.per_round else "session"
        problems.append(f"this {what} can have only {f.most - len(f.all)} more task(s)" if f.most > len(f.all)
                        else f"this {what} already has all the tasks it can have, so no more can be given out")
    for d in plan.drop:
        t = known.get(d)
        if t is None:
            problems.append(f"there is no task {d} to drop")
        elif not is_open(t):
            problems.append(f"task {d} is already finished, so it can't be dropped")
        elif t.state in ("flagged", "waiting_approval"):
            problems.append(f"task {d} waits for the user, so only they can decide on it")
    for d in plan.start:
        t = known.get(d)
        if t is None or not failed_waits(t, f.all) or t.state != "open":
            problems.append(f"task {d} doesn't wait for a task that ended without finishing, so there is nothing to start "
                            "anyway")
        elif d in plan.drop:
            problems.append(f"task {d} is under both 'Drop' and 'Start anyway'")
    fresh = {t.n: t for t in plan.tasks}
    for t in plan.tasks:
        for w in t.waits:
            old = known.get(w)
            if w == t.n:
                problems.append(f"task {t.n} can't wait for itself")
            elif old is None and w not in fresh:
                problems.append(f"task {t.n} waits for task {w}, which doesn't exist")
            elif old is not None and (w in plan.drop or (not is_open(old) and old.outcome != "accepted")):
                problems.append(f"task {t.n} waits for task {w}, which ended without finishing")
    if not problems:
        bad = next((t for t in plan.tasks if _loops(t.n, fresh)), None)
        if bad is not None:
            problems.append(f"task {bad.n} waits for itself through other tasks, so none of them could start")
    if problems:
        raise FormatError(problems)
    return plan


def _loops(n: int, fresh: dict[int, NewTask]) -> bool:
    """Only new tasks can form a circle: an earlier task never waits for a later post's."""
    seen, todo = set(), list(fresh[n].waits)
    while todo:
        w = todo.pop()
        if w == n:
            return True
        if w in fresh and w not in seen:
            seen.add(w)
            todo += fresh[w].waits
    return False


def parse_lead_review(text: str, f: PlanFor) -> tuple[Parsed, Plan]:
    """The lead's review of a result (`revision`: the version it names), and what it gives out or drops in the same
    post."""
    head, rest = cut(text)
    problems: list[str] = []
    parsed, plan = Parsed({}), Plan()
    try:
        parsed = parse_review(head)
    except FormatError as e:
        problems += e.problems
    if rest:
        try:
            plan = parse_plan(rest, f)
        except FormatError as e:
            problems += [p if re.match(r"task \d", p) else f"next task: {p}" for p in e.problems]
    if problems:
        raise FormatError(problems)
    more = split_sections(rest, PLAN_SECTIONS)
    parsed.sections = {**parsed.sections, **{k: more[k] for k in OWN_SECTIONS if more.get(k)}}
    parsed.revision = reviewed_in(text)
    return parsed, plan


def reviewed_in(text: str) -> str:
    """The version a review names under "Reviewed" ("" when it names none)."""
    m = REVISION_RE.search(split_sections(text, ["Reviewed", "Verdict", "Notes", *PLAN_SECTIONS]).get("Reviewed", ""))
    return m[0] if m else ""
