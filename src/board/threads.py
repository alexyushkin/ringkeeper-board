"""A task session's lines of work. In a session with several tasks, each task is a line of its own: its posts, seat,
checkers and approvals, read by the rules of engine.py like a session with one task. A debate, and a task session from
before tasks had their own lines, is one line with everything in it.

The rules are in several.py, questions.py and rounds.py; what the seats read and post is in tasks.py and task_flow.py.
The cloud board does the same in cloud/src/core.ts. Change both together.

Everything here that is given a connection `c` works inside the caller's transaction."""

from __future__ import annotations

from dataclasses import dataclass, field, replace

from board import transitions
from board.engine import Step, current_result, open_steps, pending_checkers, waiting_for_approval
from board.models import Debate, Seat, Turn, partner_of
from board.questions import Ask, asks_in, is_ask_post, open_ask, posts_of
from board.revision import short_rev
from board.rounds import ROUNDS_MOST, Phase, Test, last_test, most_tasks, phase, round_of, things
from board.several import (Task, as_first_post, failed_waits, is_open, is_started, overall, ready, stuck, task_list,
                           waits_on)
from board.store import Store
from board.transitions import ENDED, BoardError

MAX_TASKS_CAP = 30  # the most tasks one session may have
# A session's own statuses while it goes on; paused and the ends count for every task in it.
GOING = ("open", "running", "in_review", "flagged", "waiting_approval")


@dataclass
class Thread:
    d: Debate
    turns: list[Turn]
    task: Task | None = None
    # The questions its seat asked. They aren't among the turns: to the rules the task just waits for its result.
    asks: list[Ask] = field(default_factory=list)

    @property
    def ask(self) -> Ask | None:
        """The question it waits for now."""
        return open_ask(self.asks)

    @property
    def state(self) -> str:
        """Where the task itself stands, also while the session is paused."""
        return self.task.state if self.task is not None else self.d.status

    @property
    def posts(self) -> list[Turn]:
        return posts_of(self.turns, self.asks)

    @property
    def revision(self) -> str:
        res = current_result(self.turns)
        return res.revision if res is not None else ""

    def last_id(self) -> int:
        """The newest post in it; before any, the lead's post that gave the task out."""
        posts = self.posts
        return (posts[-1].id if posts else 0) or (self.task.turn_id if self.task is not None else 0)


@dataclass
class Open:
    """A step somebody can take now, with the name it is handed out under."""

    st: Step
    th: Thread
    id: str


def threads(store: Store, d: Debate, turns: list[Turn] | None = None, c=None) -> list[Thread]:
    """The session's lines of work, by task number."""
    if c is None:
        with store.tx() as c:
            return threads(store, d, turns, c)
    turns = store.turns(d.id, c=c) if turns is None else turns
    if not d.settings.per_task:
        return [Thread(d, turns)]
    must = [(x.key, x.sees_every_version) for x in store.seats(d.id, c=c).values() if x.must_pass and x.key != d.origin]
    out = []
    for t in store.tasks_of(d.id, c=c):
        posts = [x for x in turns if x.task_id == t.id]
        # What a review gives out next is another task's business: here it only accepts, sends back or stops.
        own = [replace(x, sections={**x.sections, "Task": ""}) if x.kind == "review" and x.sections.get("Task") else x
               for x in posts if not is_ask_post(x)]
        out.append(Thread(
            replace(d, status=t.state if d.status in GOING else d.status, partner=t.seat, wait_reason=t.reason,
                    checkers=[x for x in must if x[0] != t.seat],
                    decision=store.decision(d.id, c=c, posts={x.id for x in own})),
            [as_first_post(d.id, t, d.origin, d.name(d.origin)), *own], t, asks_in(posts)))
    return out


def tasks_in(every: list[Thread]) -> list[Task]:
    return [th.task for th in every if th.task is not None]


def thread_with(store: Store, d: Debate, turn_id: int, c=None) -> Thread | None:
    """The line of work a post belongs to."""
    return next((th for th in threads(store, d, c=c) if any(t.id == turn_id for t in th.turns)), None)


def again(store: Store, th: Thread, c=None) -> Thread:
    """The same line of work, read again after a change."""
    d = store.get_debate(th.d.id, c=c)
    return next(x for x in threads(store, d, c=c) if (x.task.id if x.task else None) == (th.task.id if th.task else None))


def turn_of(source: str) -> int:
    """The post a step's approval was asked for in ("turn:12" gives 12)."""
    return int(source[5:]) if source.startswith("turn:") else -1


# --- what is open now -------------------------------------------------------------------------------------------


def step_id(st: Step, turns: list[Turn]) -> str:
    """What identifies one piece of work, however often it is handed out."""
    last = turns[-1].id if turns else 0
    if st.kind == "check":
        res = current_result(turns)
        return f"check-{(res.revision if res is not None else '') or last}"
    return f"{st.kind}-{last}"


def open_in(store: Store, d: Debate, turns: list[Turn], every: list[Thread] | None = None, c=None,
            now: float | None = None) -> list[Open]:
    """Every step open now, the one that has waited longest first."""
    now = store.clock() if now is None else now
    every = threads(store, d, turns, c) if every is None else every
    if not d.settings.per_task:
        return [Open(st, every[0], step_id(st, turns)) for st in open_steps(d, turns, now=now)]
    if d.status not in GOING:
        return []
    out: list[Open] = []
    for th in sorted((x for x in every if is_started(x.task)), key=lambda x: (x.last_id(), x.task.n)):
        # A question holds its own task and nothing else: first for the lead, then for the user.
        n, ask = th.task.n, th.ask
        if ask is not None:
            if ask.passed is None:
                out.append(Open(Step("answer", d.origin, n, "lead"), th, f"answer-{n}.{ask.question.id}"))
            continue
        for st in open_steps(th.d, th.turns, now=now):
            st = replace(st, round=n)
            out.append(Open(st, th, step_id(st, th.turns) if st.kind == "check" else f"{st.kind}-{n}.{th.last_id()}"))
    tasks = tasks_in(every)
    wait, at = stuck(tasks), phase_in(store, d, tasks, turns, c)
    if at is not None and at.step == "test":
        out.append(Open(Step("test", d.origin, at.round, "lead"), Thread(d, turns), f"test-{at.round}"))
    elif not tasks or wait or (at is not None and at.step == "more"):
        out.append(Open(Step("task", d.origin, len(tasks) + 1, "lead"), Thread(d, turns),
                        f"task-{len(tasks) + 1}.{'_'.join(str(t.n) for t in wait)}"))
    return out


def phase_in(store: Store, d: Debate, tasks: list[Task], turns: list[Turn] | None = None, c=None) -> Phase | None:
    """Where a session with rounds stands; None for one without."""
    if not d.settings.rounds:
        return None
    # Only once no task is left does the last test matter.
    test = (None if not tasks or any(is_open(t) for t in tasks)
            else last_test(store.turns(d.id, c=c) if turns is None else turns))
    return phase(tasks, test, d.settings.rounds, MAX_TASKS_CAP)


def most_in(d: Debate, tasks: list[Task], round_: int | None = None) -> int:
    """The most tasks this session may have by the end of a round."""
    if not d.settings.rounds:
        return d.settings.max_rounds
    return most_tasks(tasks, round_of(tasks) if round_ is None else round_, d.settings.max_rounds, MAX_TASKS_CAP)


def round_now(store: Store, d: Debate, tasks: list[Task], c=None) -> int:
    """The round a task given out now belongs to: the next one once this one was tested."""
    at = phase_in(store, d, tasks, c=c)
    return 1 if at is None else at.round if at.step == "work" else at.round + 1


def is_last_round(d: Debate, tasks: list[Task]) -> bool:
    """Whether no further round can start without the user: the number they allow is reached, or the session is full."""
    return round_of(tasks) >= (d.settings.rounds or 0) or len(tasks) >= MAX_TASKS_CAP


def work_seats(store: Store, d: Debate, c=None) -> list[Seat]:
    """The seats the lead can give a task to: not itself, not one that must pass results, not a person."""
    return [x for x in store.seats(d.id, c=c).values() if x.key != d.origin and not x.must_pass and x.kind != "person"]


# --- moving a line of work ----------------------------------------------------------------------------------------


def standing(store: Store, d: Debate, tasks: list[Task], c=None) -> tuple[str, str]:
    """The status a session with these tasks shows, and what it waits for."""
    at = phase_in(store, d, tasks, c=c)
    if at is None or at.step != "ask":
        return overall(tasks), reason_for(tasks)
    test = last_test(store.turns(d.id, c=c))
    return "flagged", f"Round {at.round} is done and {things(len(test.failed))} still failed in the test."


def reason_for(tasks: list[Task]) -> str:
    """What the user still has to decide, over all tasks."""
    said = [t for t in tasks if is_started(t) and t.reason]
    if sum(is_open(t) for t in tasks) > 1:
        return " ".join(f"Task {t.n}: {t.reason}" for t in said)
    return said[0].reason if said else ""


def move(store: Store, th: Thread, trigger: str, c, wait_reason: str = "") -> None:
    """Moves one line of work along the shared table: the session itself, or one task and then the session with it."""
    if th.task is None:
        store.transition(th.d.id, trigger, c=c, wait_reason=wait_reason)
        return
    now = next(t for t in store.tasks_of(th.d.id, c=c) if t.id == th.task.id)
    store.update_task(now.id, c=c, state=transitions.check(trigger, now.state, "tasks"), reason=wait_reason)
    sync(store, th.d.id, c)


def say(store: Store, th: Thread, wait_reason: str, c) -> None:
    if th.task is None:
        store.update_debate(th.d.id, c=c, wait_reason=wait_reason)
        return
    store.update_task(th.task.id, c=c, reason=wait_reason)
    sync(store, th.d.id, c)


def end_task(store: Store, th: Thread, outcome: str, c) -> None:
    store.update_task(th.task.id, c=c, state="done", outcome=outcome, reason="", ended_at=store.clock())


def sync(store: Store, debate_id: str, c) -> None:
    """Starts what can start, and shows the session's status from its tasks. A pause or an end stays as it is."""
    for t in ready(store.tasks_of(debate_id, c=c)):
        store.update_task(t.id, c=c, state="running", started_at=store.clock())
    d = store.get_debate(debate_id, c=c)
    if d.status not in GOING or d.status == "open":
        return
    to, reason = standing(store, d, store.tasks_of(debate_id, c=c), c)
    if to != d.status:
        store.transition(debate_id, "tasks_moved", to, c=c, wait_reason=reason)
    elif reason != d.wait_reason:
        store.update_debate(debate_id, c=c, wait_reason=reason)


# --- where things stand, in words ---------------------------------------------------------------------------------


def task_words(store: Store, th: Thread, tasks: list[Task]) -> str:
    """Where one task stands, in words."""
    t = th.task
    if t.state == "done":
        return {"accepted": "done, accepted", "not_done": "accepted, but a step it needed didn't go ahead",
                "stopped": "stopped by the lead", "dropped": "dropped by the lead"}.get(t.outcome, "done")
    if th.d.status in ENDED:
        return "not finished when the session ended"
    if t.state != "open":
        return thread_line(store, th)
    failed = failed_waits(t, tasks)
    if failed:
        return f"waits for the lead to decide: {task_list(failed)} ended without finishing"
    on = waits_on(t, tasks)
    if on:
        return f"starts after {task_list(on)}"
    busy = next((x for x in tasks if is_started(x) and x.seat == t.seat), None)
    return f"starts when {th.d.name(t.seat)} is done with task {busy.n}" if busy else "starts next"


def thread_line(store: Store, th: Thread) -> str:
    """What is happening in one line of work, in a sentence."""
    from board.engine import next_step
    from board.live import status_line
    from board.transcript import summary_line

    d = th.d
    if d.status not in ("in_review",) and th.ask is not None:
        who = d.name(partner_of(d))
        if th.ask.passed is not None:
            return f"Waiting for you: {who} has a question in task {th.task.n}. Answer it on the board page."
        return (f"{who} asked a question. {d.name(d.origin)} answers it or passes it to you, and you can answer it on the "
                "board page.")
    if d.status in ("in_review", "flagged"):
        return status_line(store, d, None, th.turns)
    st = next_step(d, th.turns, now=store.clock())
    if st is None:
        return summary_line(d) + "."
    return status_line(store, d, replace(st, round=th.task.n) if th.task else st, th.turns)


def now_line(store: Store, d: Debate, turns: list[Turn]) -> str:
    """What is happening right now in a session with a line of work per task: a sentence, or one for each task when
    several go on."""
    from board.live import status_line
    from board.transcript import summary_line

    if d.status not in GOING:
        return summary_line(d) + "."
    every = threads(store, d, turns)
    tasks = tasks_in(every)
    still = [th for th in every if is_open(th.task)]
    if len(still) > 1 or (still and stuck(tasks)):
        return "\n".join(f"Task {th.task.n} ({d.name(th.task.seat)}): {task_words(store, th, tasks)}" for th in still)
    at = None if still else phase_in(store, d, tasks, turns)
    if at is not None and at.step == "ask":
        return (f"Waiting for you: {standing(store, d, tasks)[1]} Choose one more round or finish on the board page.")
    if still:
        return thread_line(store, still[0])
    plan = open_in(store, d, turns, every)
    return status_line(store, d, plan[0].st, turns) if plan else summary_line(d) + "."


def version_lines(every: list[Thread], states: tuple[str, ...]) -> str:
    """Which version is current and who passed it, for each task that is in one of these states and has a result."""
    from board.tasks import version_line

    return "\n".join((f"Task {th.task.n}: " if len(every) > 1 and th.task else "") + version_line(th.d, th.turns)
                     for th in every if th.d.status in states and th.revision)


def round_words(d: Debate, tasks: list[Task], turns: list[Turn]) -> str:
    """Which round it is and what the last test found."""
    test = last_test(turns)

    def listed(xs: list[str]) -> str:
        return "; ".join(" ".join(x.split()).rstrip(".;") for x in xs)

    out = f"Round {round_of(tasks)} of at most {d.settings.rounds}."
    if test is None:
        out += " Not tested yet."
    else:
        out += (f" The lead's test of round {test.round}: "
                + (f"{things(len(test.failed))} failed: {listed(test.failed)}." if test.failed else "nothing failed.")
                + (f" Not tested: {listed(test.not_tested)}." if test.not_tested else ""))
    return out + (" The user chose to finish anyway." if d.outcome == "not_passed" else "")


# --- what the page shows ------------------------------------------------------------------------------------------


@dataclass
class Approval:
    """What a task waits for the user's approval of."""

    asks: list[str]
    by: str
    lead_notes: str
    result: str
    turn_id: int


@dataclass
class Question:
    """The question a task waits for now. passed: what the lead said when it passed it to the user; None while the lead
    has it."""

    n: int
    text: str
    why: str
    passed: str | None


@dataclass
class TaskView:
    """One task as the page and get_status show it. A session with one line of work has one, with n 0."""

    n: int
    round: int
    seat: str
    status: str
    words: str
    revision: str
    version_lines: list[str]
    pending_checks: list[str]
    reason: str
    approval: Approval | None
    question: Question | None
    turn_id: int = 0  # the lead's post that gave it out
    thread: Thread | None = None

    @property
    def title(self) -> str:
        return f"Task {self.n}: " if self.n else ""


@dataclass
class RoundsView:
    """The rounds of a session as the page shows them. asks: the user decides now; can_add: one more is possible."""

    now: int
    most: int
    max: int
    asks: bool
    can_add: bool
    test: Test | None


def approval_of(th: Thread) -> Approval | None:
    d = th.d
    pending = waiting_for_approval(d, th.turns) if d.mode == "tasks" and d.status == "waiting_approval" else None
    if pending is None:
        return None
    return Approval(pending.open_issues, pending.author, th.turns[-1].sections.get("Notes", ""), pending.content, pending.id)


def view_of(store: Store, th: Thread, tasks: list[Task]) -> TaskView:
    from board.tasks import version_lines as lines_of

    d, t = th.d, th.task
    ask = th.ask if t is not None and is_open(t) and d.status not in ENDED else None
    return TaskView(
        n=t.n if t else 0, round=t.round if t else 1, seat=t.seat if t else partner_of(d), status=d.status,
        words=task_words(store, th, tasks) if t else "", revision=th.revision, version_lines=lines_of(d, th.turns),
        pending_checks=pending_checkers(d, th.turns) if d.status == "in_review" else [], reason=d.wait_reason,
        approval=approval_of(th), turn_id=t.turn_id if t else 0, thread=th,
        question=None if ask is None else Question(
            ask.n, ask.question.sections.get("Question", ""), ask.question.sections.get("Why it matters", ""),
            None if ask.passed is None else ask.passed.sections.get("Pass to the user", "")))


def rounds_view(store: Store, d: Debate, tasks: list[Task], turns: list[Turn]) -> RoundsView | None:
    at = phase_in(store, d, tasks, turns)
    if at is None:
        return None
    return RoundsView(at.round, d.settings.rounds, ROUNDS_MOST, at.step == "ask" and d.status == "flagged",
                      at.round < ROUNDS_MOST and len(tasks) < MAX_TASKS_CAP, last_test(turns))


def pressed_on(store: Store, d: Debate, states: tuple[str, ...], revision: str | None, none: str, c=None) -> Thread:
    """The line of work a button on the page is about: by the result version it was pressed on, or the first one there
    is. A newer version needs its own look first."""
    there = [th for th in threads(store, d, c=c) if th.d.status in states and th.ask is None]
    if not there:
        raise BoardError(none)
    hit = there[0] if revision is None else next((th for th in there if th.revision == revision), None)
    if hit is not None:
        return hit
    now = there[0].revision if len(there) == 1 else ""
    raise BoardError(f"The result changed since you opened the page: version {short_rev(now)} is current now. Look at it "
                     "and press again." if now else "The result changed since you opened the page. Reload it and look again.")
