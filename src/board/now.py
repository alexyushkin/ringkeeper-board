"""What goes on in a project right now, for the top of its page: what needs the user, what each seat does (working, waiting
for the user, waiting for another task, or quiet), the last test, and Stop all seats. The rules for one seat come first,
with no storage; every word here is for the user. The cloud board has the same in cloud/src/now.ts and core.ts. Change both
together."""

from __future__ import annotations

from dataclasses import dataclass

from board import debates
from board.approvals import wait_reason_for, waits_for
from board.debates import DebateError
from board.engine import pending_checkers
from board.live import step_job
from board.models import DISPLAY, Debate, Seat, partner_of
from board.project_board import _RUNNING, _must, action_grants, cards, runner_line
from board.rounds import last_test
from board.several import is_open, is_started
from board.store import Store
from board.threads import Thread, open_in, rounds_view, task_words, tasks_in, threads, view_of
from board.transitions import ENDED_SQL, STATUS_WORDS
from board.worker_seats import now_of

# you: only the user can move it on. other: it waits for another task or seat, or for the runner. quiet: nothing to do, or it
# has work and nobody hears from it.
STATE_WORDS = {"working": "Working", "you": "Waiting for you", "other": "Waiting for another task", "quiet": "Quiet",
               "stopping": "Stopping", "stopped": "Stopped"}
SILENT_AFTER = 5  # minutes; a chat that hasn't asked for this long may have stopped


@dataclass
class SeatFacts:
    kind: str  # chat | person | worker | headless (run by the Docker board itself)
    app: str = ""  # its app, for "open your Claude chat"
    session: str = ""
    mine: bool = False  # a person's seat: whether it is the user's own
    joined: bool = True
    silent: int | None = None  # minutes since a chat last asked the board; None before it ever did
    worker: tuple[str, str] = ("none", "")  # the worker program's state and words (worker_seats.now_of)
    step: str = ""  # what it has to write now ("the result for task 2")
    held: tuple[str, str] | None = None  # what its own started task waits for: "you" or "other", and the words
    next: str = ""  # its next task that hasn't started, and why ("Task 3 starts after task 1")
    leads: bool = False
    others_busy: bool = False
    wait_reason: str = ""  # why the board can't run a headless seat right now


@dataclass
class SeatNow:
    """ask: the user has to do something to get this seat going, which no other card on the page shows."""

    state: str
    words: str
    ask: bool = False


def _cap(s: str) -> str:
    return s[:1].upper() + s[1:]


def _ago(minutes: int) -> str:
    if minutes < 60:
        return f"{minutes} minutes"
    return f"{round(minutes / 60)} hours" if minutes < 48 * 60 else f"{round(minutes / 1440)} days"


def _with_work(f: SeatFacts) -> SeatNow:
    if f.kind == "person":
        return (SeatNow("you", f"You have to write {f.step}.") if f.mine
                else SeatNow("other", f"A person on your team has to write {f.step}."))
    if f.kind == "headless":
        return (SeatNow("quiet", f"{_cap(f.wait_reason).rstrip('.')}. Next is {f.step}.") if f.wait_reason
                else SeatNow("working", f"The board runs it by itself. Working on {f.step}."))
    if f.kind == "worker":
        state, words = f.worker
        if state == "working":
            return SeatNow("working", f"Working on {f.step}.")
        if state == "idle":
            return SeatNow("working", f"It picks up {f.step} in a moment.")
        if state == "queued":
            return SeatNow("other", f"Next is {f.step}, once another seat's run on that computer is done.")
        # A usage limit passes by itself; anything else needs a look at that computer.
        return SeatNow("you" if state in ("failed", "none", "new") else "quiet", f"{_cap(words)}. Next is {f.step}.",
                       state != "limit")
    if not f.joined:
        return SeatNow("you", f"Open a {f.app} chat and say \"join the board debate {f.session}\". It has to write "
                              f"{f.step}.", True)
    if f.silent is not None and f.silent >= SILENT_AFTER:
        return SeatNow("quiet", f"It has to write {f.step}, but it hasn't asked the board for {_ago(f.silent)}. If its chat "
                                f"stopped, open it and say \"continue the board debate {f.session}\".", True)
    return SeatNow("working", f"Working on {f.step}.")


def seat_now(f: SeatFacts, paused: bool) -> SeatNow:
    if paused:
        if f.kind == "worker" and f.worker[0] == "working":
            return SeatNow("stopping", "Its run ends within about 15 seconds. Its work stays in its folder.")
        return SeatNow("stopped", "Its chat hears it the next time it asks the board." if f.kind == "chat" and f.joined
                       else "The board starts nothing more for it." if f.kind == "headless" else "Nothing runs.")
    if f.step:
        return _with_work(f)
    if f.held is not None:
        return SeatNow(*f.held)
    if f.next:
        return SeatNow("other", f"{_cap(f.next)}.")
    # Without work of its own a seat only matters when it can't take any.
    state, words = f.worker
    if f.kind == "worker" and state == "failed":
        return SeatNow("you", f"{_cap(words)}.", True)
    if f.leads and f.others_busy:
        return SeatNow("other", "It waits for the others' results.")
    if f.kind == "worker" and state in ("none", "new", "away", "limit"):
        return SeatNow("quiet", f"No task now. {_cap(words)}.")
    return SeatNow("quiet", "Not joined yet, and it has no task now." if f.kind == "chat" and not f.joined
                   else "No task now.")


# --- gathering it from the board ----------------------------------------------------------------------------------


def _going(store: Store, project_id: int, c=None) -> list[dict]:
    """The project's sessions that still go on, the paused ones last."""
    with store._use(c) as c:
        return [dict(r) for r in c.execute(
            f"SELECT id, title, status FROM debates WHERE project_id = ? AND status NOT IN ({ENDED_SQL}) "
            "ORDER BY status = 'paused', created_at DESC", (project_id,)).fetchall()]


def _line(r) -> dict:
    return {"id": r["id"], "title": r["title"],
            "status": "Working" if r["status"] == "running" else STATUS_WORDS.get(r["status"], r["status"])}


def _held(store: Store, th: Thread, several: bool) -> tuple[str, str]:
    """What a started task waits for when its own seat has nothing to write."""
    d = th.d
    name = f"Task {th.task.n}: " if several and th.task is not None else ""
    if th.ask is not None:
        return (("you", f"{name}It has a question for you.") if th.ask.passed is not None else
                ("other", f"{name}It asked a question. {d.name(d.origin)} answers it, or passes it to you."))
    if d.status == "flagged":
        return "you", f"{name}{(d.wait_reason or 'A checker wants you to look at the result').rstrip('.')}."
    if d.status == "waiting_approval":
        with store.tx() as c:
            pending, _ = waits_for(store, th, c)
            words = f"{name}{wait_reason_for(store, th, c)}."
        if pending or d.project_id is None:
            return "you", words
        return "other", f"{words} Now: {runner_line(store, d.project_id)}."
    if d.status == "in_review":
        who = " and ".join(d.name(k) for k in pending_checkers(d, th.turns)) or "the checkers"
        return "other", f"{name}Its result is being checked by {who}."
    return "other", f"{name}{d.name(d.origin)} looks at its result."


def _seats(store: Store, d: Debate, turns: list, every: list[Thread], asks: bool, viewer: int) -> list[dict]:
    """What each seat of the session does right now."""
    tasks, steps, out = tasks_in(every), open_in(store, d, turns, every), []

    def facts(x: Seat) -> SeatFacts:
        own = [th for th in every if x.key != d.origin and (th.task.seat if th.task else partner_of(d)) == x.key]
        todo = ["what to do next" if o.st.kind == "task" else step_job(o.st) for o in steps if o.st.author == x.key]
        at = next((th for th in own if (is_started(th.task) if th.task else bool(turns))), None)
        waits = next((th for th in own if th.task is not None and th.task.state == "open"), None)
        held = (("you", "The round is tested. You choose: one more round, or finish.") if x.key == d.origin and asks
                else _held(store, at, len(tasks) > 1) if at is not None else None)
        return SeatFacts(
            kind=x.kind if x.kind in ("worker", "person", "headless") else "chat", app=DISPLAY.get(x.app, ""), session=d.id,
            mine=x.user_id == viewer, joined=x.joined,
            silent=None if x.last_seen is None else int((store.clock() - x.last_seen) // 60),
            worker=now_of(store, d.id, x) if x.kind == "worker" else ("none", ""),
            step=(f"{todo[0]} (and {len(todo) - 1} more)" if len(todo) > 1 else todo[0]) if todo else "", held=held,
            next=f"task {waits.task.n} {task_words(store, waits, tasks)}" if waits is not None else "",
            leads=x.key == d.origin, others_busy=bool(steps) or any(is_open(t) for t in tasks), wait_reason=x.wait_reason)

    for x in store.seats(d.id).values():
        f = facts(x)
        who = ("Claude Code on your computer" if x.kind == "worker" else "run by the board" if x.kind == "headless"
               else ("you" if f.mine else "a person") if x.kind == "person" else f"{f.app} chat")
        out.append({"key": x.key, "name": x.label or d.name(x.key), "who": who, "now": seat_now(f, d.status == "paused")})
    return out


def _last_test(store: Store, project_id: int, here: dict | None) -> dict | None:
    """The last test of the session that goes on, or before its first test the one from an earlier session."""
    def of(d: Debate, turns: list) -> dict | None:
        test = last_test(turns)
        return None if test is None else {"test": test, "id": d.id, "title": d.title,
                                          "at": next(t.finished_at for t in turns if t.id == test.turn_id)}

    found = of(here["debate"], here["turns"]) if here else None
    if found is not None:
        return found
    with store._conn() as c:
        r = c.execute("SELECT debate_id FROM turns WHERE kind = 'test' AND debate_id IN (SELECT id FROM debates WHERE "
                      "project_id = ? ORDER BY created_at DESC LIMIT 10) ORDER BY id DESC LIMIT 1", (project_id,)).fetchone()
    d = store.get_debate(r["debate_id"]) if r else None
    return of(d, store.turns(d.id)) if d is not None else None


def project_now(store: Store, user_id: int, project_id: int) -> dict:
    """What the project page shows first, and refreshes by itself."""
    with store.reading() as page:
        return _read_now(page, user_id, project_id)


def _read_now(store: Store, user_id: int, project_id: int) -> dict:
    p = _must(store, user_id, project_id)
    # One session at a time goes on in a project. An older board may have left more: they are listed, and Stop stops them
    # too.
    going, session, seats, last = _going(store, p.id), None, [], None
    if going:
        d = store.get_debate(going[0]["id"])
        turns = store.turns(d.id)
        every = threads(store, d, turns)
        tasks = tasks_in(every)
        rounds = rounds_view(store, d, tasks, turns)
        session = {"debate": d, "turns": turns, "views": [view_of(store, th, tasks) for th in every], "rounds": rounds,
                   "actions": cards(store, d.id), "seats": list(store.seats(d.id).values()), "viewer": user_id,
                   "requests": [g for g in store.grants(d.id, writes=True) if g.state == "pending"]}
        seats = _seats(store, d, turns, every, bool(rounds and rounds.asks), user_id)
    else:
        with store._conn() as c:
            r = c.execute("SELECT id, title, status FROM debates WHERE project_id = ? ORDER BY created_at DESC LIMIT 1",
                          (p.id,)).fetchone()
        last = _line(r) if r else None
    return {"project": p, "session": session, "seats": seats, "others": [_line(r) for r in going[1:]], "last": last,
            "last_test": _last_test(store, p.id, session),
            "running": [g.action for g in action_grants(store, _RUNNING, (p.id,))]}


def page_stop_all(store: Store, user_id: int, project_id: int) -> list[str]:
    """Stop all seats: a pause, so the work stays and can go on. A command that already started still finishes. Returns the
    sessions it paused."""
    with store.tx() as c:  # all of them or none
        _must(store, user_id, project_id, c)
        going = _going(store, project_id, c)
        if not going:
            raise DebateError("Nothing goes on in this project, so there is nothing to stop.")
        ids = [r["id"] for r in going if r["status"] != "paused"]
        for debate_id in ids:
            debates.pause(store, debate_id, c)
    return ids


def page_go_on(store: Store, user_id: int, project_id: int, debate_id: str) -> None:
    """Go on with the session the page showed as stopped."""
    _must(store, user_id, project_id)
    going = _going(store, project_id)
    r = next((x for x in going if x["id"] == debate_id), None)
    if r is None:
        raise DebateError("That session is over, so it can't go on.")
    if r["status"] != "paused":
        return
    if any(x["status"] != "paused" for x in going):
        raise DebateError("Another session of this project goes on, and two would work in the same folders. Stop or finish "
                          "that one first.")
    debates.resume(store, debate_id)
