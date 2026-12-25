"""What the board does with a project's saved setup: the Owner's changes on the project page, the worker keys that last from
session to session, and rounds that start from one sentence in a chat (start_round). The rules themselves are in setup.py.
The cloud board does the same in cloud/src/core.ts. Change both together."""

from __future__ import annotations

import secrets
from dataclasses import replace

from board import tasks, vault
from board.debates import DebateError, start_debate
from board.live import handle_line, take_seat
from board.models import DISPLAY, Debate
from board.project_board import _cap, _log, _must, _one, all_projects, project
from board.projects import Project
from board.setup import (TEXTS, SavedSeat, Setup, can_work, job_of, read_setup, texts_block, what_changed, with_seat,
                         with_texts, write_setup)
from board.store import OWNER_ID, Store, new_handle
from board.team import NotFound, TeamError
from board.transitions import ENDED_SQL, STATUS_WORDS

MAX_WORDS = 4000
MAX_DETAILS = 60_000
NOTHING = "Nothing was started."


def setup_of(store: Store, project_id: int, c=None) -> Setup:
    with store._use(c) as c:
        r = c.execute("SELECT setup_json FROM projects WHERE id = ?", (project_id,)).fetchone()
    return read_setup(r["setup_json"] if r else "")


def texts_of(store: Store, d: Debate, names: tuple[str, ...] = TEXTS) -> str:
    """The user's saved texts as this session started with them."""
    if not d.settings.setup:
        return ""
    p = project(store, d.project_id)
    return texts_block(p.name if p else "", d.settings.setup, names)


def going_in(store: Store, project_id: int, c=None) -> dict | None:
    """The project's session that isn't over, if any."""
    with store._use(c) as c:
        r = c.execute(f"SELECT id, title, status FROM debates WHERE project_id = ? AND status NOT IN ({ENDED_SQL}) "
                      "ORDER BY created_at DESC LIMIT 1", (project_id,)).fetchone()
    return dict(r) if r else None


def cant_start(s: Setup, max_seats: int) -> str:
    """Why a round can't start with this setup, or ""."""
    if not any(can_work(x) for x in s.seats):
        return "The setup has no seat that can do a task yet."
    if len(s.seats) + 1 > max_seats:
        return (f"The setup has {len(s.seats)} seats, and with the lead that is more than this board allows (MAX_SEATS is "
                f"{max_seats}).")
    return ""


# --- the Owner's changes on the project page ----------------------------------------------------------------------


def _end_key(store: Store, project_id: int, seat_id: str, c) -> None:
    c.execute("UPDATE worker_keys SET revoked_at = ? WHERE kind = 'worker' AND project_id = ? AND seat_key = ? AND "
              "revoked_at IS NULL", (store.clock(), project_id, seat_id))


def _save(store: Store, project_id: int, before: Setup, after: Setup, c) -> None:
    what = what_changed(before, after)
    if not what:
        return
    c.execute("UPDATE projects SET setup_json = ? WHERE id = ?", (write_setup(after), project_id))
    by = store.owner_name(c=c)
    _log(store, project_id, by, f"Setup: {what}", c)
    for old in before.seats:  # a seat the worker no longer runs: its key stops, and it waits for a chat
        now = after.seat(old.id)
        if old.worker and not (now is not None and now.worker):
            _end_worker(store, project_id, old, by, c)


def _end_worker(store: Store, project_id: int, seat: SavedSeat, by: str, c) -> None:
    from board.worker_seats import to_chat

    _end_key(store, project_id, seat.id, c)
    on = going_in(store, project_id, c)
    held = next((x for x in store.seats(on["id"], c=c).values() if x.saved_seat == seat.id and x.kind == "worker"),
                None) if on else None
    if held is not None:
        to_chat(store, on["id"], held, c)
        store.add_comment(on["id"], f"{_cap(by)} took {held.label} off the worker in the project's setup; it waits for a "
                                    "chat now.", c=c)


def page_save_texts(store: Store, user_id: int, project_id: int, texts: dict[str, object]) -> None:
    with store.tx() as c:
        _must(store, user_id, project_id, c)
        s = setup_of(store, project_id, c)
        _save(store, project_id, s, with_texts(s, texts), c)


def page_save_seat(store: Store, settings, user_id: int, project_id: int, seat_id: str, **seat) -> None:
    """Adds a seat to the setup (no id) or changes one. A session that goes on keeps the seats it started with."""
    with store.tx() as c:
        _must(store, user_id, project_id, c)
        s = setup_of(store, project_id, c)
        _save(store, project_id, s, with_seat(s, seat_id, settings.max_seats, **seat), c)


def page_drop_seat(store: Store, user_id: int, project_id: int, seat_id: str) -> None:
    with store.tx() as c:
        _must(store, user_id, project_id, c)
        s = setup_of(store, project_id, c)
        if s.seat(seat_id) is None:
            raise NotFound("There is no such seat.")
        _save(store, project_id, s, replace(s, seats=tuple(x for x in s.seats if x.id != seat_id)), c)


def make_seat_key(store: Store, user_id: int, project_id: int, seat_id: str) -> str:
    """The worker's key for a seat of the setup: it runs that seat in every session of the project, one after another."""
    from board.worker_seats import PREFIX, _hash

    key = PREFIX + secrets.token_hex(32)
    with store.tx() as c:
        _must(store, user_id, project_id, c)
        seat = setup_of(store, project_id, c).seat(seat_id)
        if seat is None:
            raise NotFound("There is no such seat.")
        if not seat.worker:
            raise DebateError("This seat is held by a chat, so it needs no worker key.")
        _end_key(store, project_id, seat.id, c)
        c.execute("INSERT INTO worker_keys (seat_key, key_hash, created_at, kind, project_id) VALUES (?,?,?,'worker',?)",
                  (seat.id, _hash(key), store.clock(), project_id))
        _log(store, project_id, store.owner_name(c=c), f'Made a new worker key for the seat "{seat.label}"', c)
    return key


def page_remove_seat_key(store: Store, user_id: int, project_id: int, seat_id: str) -> None:
    """The key stops at once. The seat stays in the setup and waits for a new one."""
    with store.tx() as c:
        _must(store, user_id, project_id, c)
        seat = setup_of(store, project_id, c).seat(seat_id)
        if seat is None:
            raise NotFound("There is no such seat.")
        _end_key(store, project_id, seat.id, c)
        _log(store, project_id, store.owner_name(c=c), f'Ended the worker key of the seat "{seat.label}"', c)


def page_save_from_session(store: Store, settings, user_id: int, debate_id: str) -> int:
    """Copies a session's seats into its project's setup. A seat with the same name is changed and keeps its key."""
    if user_id != OWNER_ID:
        raise TeamError("Only the Owner can change a project's setup.")
    with store.tx() as c:
        d = store.get_debate(debate_id, c=c)
        if d is None:
            raise NotFound("There is no such debate.")
        if d.project_id is None:
            raise DebateError("This session isn't in a project.")
        before = s = setup_of(store, d.project_id, c)
        for x in store.seats(d.id, c=c).values():
            if x.key == d.origin:
                continue
            there = s.seat(x.saved_seat) or next((y for y in s.seats if y.label.lower() == x.label.lower()), None)
            # What it may change is already part of the job of a seat that came from the setup.
            may = f"You may change: {there.may}" if there and there.may else ""
            job = x.job.removesuffix(may).strip() if may else x.job
            s = with_seat(s, there.id if there else "", settings.max_seats, label=x.label, app=x.app, job=job,
                          may=there.may if there else "", must_pass=x.must_pass,
                          worker=x.kind == "worker" or (there is not None and there.worker and x.app == "claude"),
                          folder=there.folder if there else "")
        _save(store, d.project_id, before, s, c)
    return d.project_id


# --- a round from one sentence ------------------------------------------------------------------------------------


def _named(store: Store, settings, raw: str) -> Project:
    """The project the user named, by its name or a part of it that only one has."""
    want, every = _one(raw).lower(), all_projects(store)
    if not every:
        raise DebateError("There is no project on the board yet. The user makes one on the board page: "
                          f"{settings.public_url}/projects")
    hits = [p for p in every if p.name.lower() == want]
    if not hits and len(want) >= 3:
        hits = [p for p in every if want in p.name.lower()]
    if len(hits) == 1:
        return hits[0]
    what = f'Several projects match "{_one(raw)}"' if hits else f'There is no project named "{_one(raw)}"'
    raise DebateError(f"{what}. Ask the user which one they mean: " + ", ".join(f'"{p.name}"' for p in hits or every)
                      + f". {NOTHING}")


def start_round(store: Store, settings, caller_app: str | None, *, project: str, users_words: str, title: str = "",
                details: str = "", chat: str = "", chat_project: str = "", session: str = "", agent: bool = False,
                runner=None) -> str:
    """The lead chat opens a session of a project with its saved seats and texts, from what the user said."""
    from board.worker_seats import line, saved_worker

    if agent:
        raise DebateError("Only a chat the user signed in themself can start a round of a project, not an agent key. "
                          + NOTHING)
    if store.owner_id != OWNER_ID:
        raise DebateError(f"Only the Owner of this board has projects. {NOTHING}")
    if caller_app not in DISPLAY:
        raise DebateError("Task sessions work from Claude, ChatGPT and Grok. This app wasn't recognized, so it can't lead "
                          f"one. {NOTHING}")
    p = _named(store, settings, project)
    page = f"{settings.public_url}/projects/{p.id}"
    words, more = (users_words or "").strip(), (details or "").strip()
    if not words:
        raise DebateError(f"Quote what the user said in users_words. {NOTHING}")
    if len(words) > MAX_WORDS:
        raise DebateError(f"users_words is only what the user said, at most {MAX_WORDS} characters. Put the rest in "
                          f"details. {NOTHING}")
    if len(more) > MAX_DETAILS:
        raise DebateError(f"details is too long (at most {MAX_DETAILS} characters). {NOTHING}")
    name = (_one(title) or tasks.gist(words))[:200]
    added = f"\n\nWhat the lead chat adds:\n\n{more}" if more else ""
    brief = {"summary": f"A round of work on the user's project \"{p.name}\". What the user asked for, as the lead chat "
                        f"quotes it:\n\n\"{words}\"{added}",
             "goal": f'What the user asked for works in the real product: "{tasks.gist(words)}"',
             "decisions_so_far": ["none yet"], "open_questions": ["none"],
             "constraints": ["What the user saved for the project (its rules, how to test and how to publish)",
                             "The project's three lists: what goes ahead, what waits for the user's approval, what never "
                             "happens"]}
    # Everything is checked and made in one transaction that takes the write lock first: two chats that start a round at
    # the same moment are one after the other.
    with store.tx() as c:
        on = going_in(store, p.id, c)
        if on is not None:
            raise DebateError(
                f'"{p.name}" already has a session that isn\'t over: {on["id"]}, "{on["title"]}" '
                f"({STATUS_WORDS.get(on['status'], on['status'])}). A project has one at a time, because its seats work in "
                f"the same folders. {NOTHING} If this chat leads it, call wait_for_turn with debate_id \"{on['id']}\" and go "
                "on there. Otherwise tell the user: go on with it, or stop it on the board page: "
                f"{settings.public_url}/d/{on['id']}")
        s = setup_of(store, p.id, c)
        cant = cant_start(s, settings.max_seats)
        if cant:
            raise DebateError(f"{cant} {NOTHING} Give the user this link to the project's setup: {page}")
        used, keys = {caller_app}, []
        for i, x in enumerate(s.seats):
            keys.append(x.app if x.app != "person" and x.app not in used else f"s{i + 2}")
            used.add(x.app)
        client = store.client(p.client_id, c=c) if p.client_id is not None else None
        d = start_debate(store, settings, title=name, brief=brief, origin=caller_app, mode="tasks",
                         client=client["name"] if client else None, turn_interval=0,
                         partner=next(k for k, x in zip(keys, s.seats) if can_work(x)), project=p, setup=s.texts(), c=c)
        now, by = store.clock(), store.owner_name(c=c)
        store.set_seat(d.id, caller_app, c=c, app=caller_app, kind="chat", label=DISPLAY[caller_app], gives_work=True)
        handle = take_seat(store, d, caller_app, chat_project, chat, session, c=c)
        for key, x in zip(keys, s.seats):
            kind = "person" if x.app == "person" else "worker" if x.worker else "chat"
            job = job_of(x)
            store.set_seat(d.id, key, c=c, app=x.app, kind=kind, label=x.label, job=job,
                           job_by=f"{by}, in the project's setup" if job else "", job_at=now if job else None,
                           user_id=OWNER_ID if kind == "person" else None, must_pass=x.must_pass,
                           sees_every_version=x.must_pass, joined_at=None if kind == "chat" else now,
                           saved_seat=x.id, **({"handle": new_handle()} if kind == "worker" else {}))
            if kind == "chat":
                store.enqueue(d.id, f"seat:{d.id}:{key}", f"Bring in {x.label}: {name}",
                              f"Open your {DISPLAY[x.app]} chat and say: join the board debate {d.id} as {x.label}.",
                              link=f"{settings.public_url}/d/{d.id}", c=c)
        store.add_comment(d.id, f"Started by the {DISPLAY[caller_app]} chat from the setup of the project \"{p.name}\", as it "
                                "stood then.", c=c)
    vault.sync_debate(store, settings, d.id)
    if runner is not None:
        runner.flush_outbox()
    d, seats, lines = store.get_debate(d.id), store.seats(d.id), []
    for key, x in zip(keys, s.seats):
        who = ("the user, on the board page" if x.app == "person"
               else f"run on the user's computer; {line(store, d.id, key)}" if x.worker
               else f"a {DISPLAY[x.app]} chat. Tell the user: open it and say \"join the board debate {d.id} as {x.label}\"")
        lines.append(f'- "{x.label}": {who}{" (passes results)" if x.must_pass else ""}')
    idle = any(x.worker and saved_worker(store, p.id, x.id) is None for x in s.seats)
    no_key = (f"\n\nA seat without a worker does nothing until the user makes its key on the project page: {page}"
              if idle else "")
    know = "\n\n".join(x for x in (texts_of(store, d), tasks.TASK_RULES) if x)
    return (f'Task session {d.id} started for the project "{p.name}": {name}. This chat leads it. Up to '
            f"{d.settings.max_rounds} task(s) a round and {d.settings.rounds} rounds; only the user can change the number of "
            "rounds, on the board page.\n\nIts seats:\n" + "\n".join(lines) + f"{no_key}\n\n{know}\n"
            f"Now call wait_for_turn with debate_id \"{d.id}\" and handle \"{handle}\", and give out the first tasks.\n\n"
            f"Board page: {settings.public_url}/d/{d.id}" + handle_line(d, seats[caller_app]))
