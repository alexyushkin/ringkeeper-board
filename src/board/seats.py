"""Seat jobs in the user's words, the four switches, person seats and the user's own words posted through a chat
(multi-seat, part 2).

A seat's job is the user's own words, put at the top of that seat's turn every time. The board acts only on the four
switches: gives out work, must pass results, runs on its own, must see every version. A job never grants an approval,
turns on writes, or changes a connection or environment.

- set_my_job: the chat holding a seat sets its own job, never reworded. It can't change its own switches.
- set_seat_job and add_seat: only from a seat that gives out work, quoting the user (the job must be taken from the
  user's words). Logged as "Set by the Claude chat, quoting the Owner: ...", with Undo on the board page.
- post_as_me: the user's exact words as their own comment, marked as coming through that chat.
- Who can direct a seat (whose messages reach it): the Owner sets it on the page; a chat can only make it stricter.
- The board page: the Owner edits each seat's job and switches; Accept anyway and Send back for a result being
  checked or flagged; a person seat posts its check.

The cloud board has the same rules in cloud/src/core.ts. Change both together."""

from __future__ import annotations

import json
import shutil

from board import live
from board.config import Settings
from board.debates import DebateError
from board.direct import MODES, Direct, can_direct, direct_words, is_stricter, parse_direct
from board.engine import checker_states, current_result, open_steps, pending_checkers, task_count
from board.models import BACKGROUND_APPS, DISPLAY, USER_KEY, Debate, Seat, Turn, partner_of
from board.project_board import only_on_the_page
from board.revision import short_rev
from board.store import OWNER_ID, Store
from board.team import (
    COMMENT_LIMIT, OWNER, Access, NotFound, TeamError, add_their_note, direct_team, may_send_on, picked_names,
)
from board.transitions import ENDED
from board.turnfmt import FormatError, parse_check

NO_HEADLESS = ("Runs on its own needs the Docker board, which runs Claude and ChatGPT in the background. This board "
               "only works while your chats are open, so the seat stays a chat.")
NO_HEADLESS_GROK = "The board can only run Claude and ChatGPT seats on its own, so a Grok seat stays a chat."


def headless_reason(s: Settings, app: str = "") -> str:
    """Why a seat can't run on its own on this board, or "" when it can. The Docker board runs `claude -p` and
    `codex exec`; the desktop app (live-only) and a board without those CLIs can't."""
    if app and app not in BACKGROUND_APPS:
        return NO_HEADLESS_GROK
    if s.live_only:
        return NO_HEADLESS
    for name, cmd, word in (("claude", s.claude_bin, "Claude Code (the claude command)"),
                            ("gpt", s.codex_bin, "the Codex CLI (the codex command)")):
        if app and app != name:
            continue
        if isinstance(cmd, str) and shutil.which(cmd) is None:
            return (f"Runs on its own needs {word} on the board's PC, and it isn't installed here, so the seat stays "
                    "a chat. The Docker board has it.")
    return ""


def headless_ok(s: Settings, app: str = "") -> bool:
    return not headless_reason(s, app)


def _one(text: str) -> str:
    return " ".join((text or "").split())


def _debate(store: Store, debate_id: str) -> Debate:
    d = store.get_debate((debate_id or "").strip())
    if d is None:
        raise DebateError(f"There is no debate with id '{debate_id}'. Call list_debates to see the ids.")
    if d.status in ENDED:
        raise DebateError(f"Debate {d.id} has ended.")
    return d


def _my_seat(store: Store, d: Debate, caller_app: str | None, handle: str) -> Seat:
    me = live._me(caller_app)
    seat = live.resolve_seat(store, d, me, handle)
    if seat is None or not seat.joined:
        raise DebateError(f"This chat hasn't joined debate {d.id}. Call join_debate first.")
    return seat


def switch_words(seat: Seat | dict) -> str:
    get = (lambda k: seat.get(k)) if isinstance(seat, dict) else (lambda k: getattr(seat, k))
    return "; ".join(w for k, w in (("gives_work", "gives out work"), ("must_pass", "must pass results"),
                                    ("runs_headless", "runs on its own"), ("sees_every_version", "sees every version"))
                     if get(k))


def seat_named(store: Store, d: Debate, name: str) -> Seat:
    """The seat named by key or label."""
    w = _one(name).lower()
    every = list(store.seats(d.id).values())
    seat = next((x for x in every if x.key.lower() == w or x.label.lower() == w), None) or next(
        (x for x in every if len(w) >= 3 and w in x.label.lower()), None)
    if seat is None:
        raise DebateError(f"Debate {d.id} has no seat \"{name.strip()}\". Its seats: "
                          + ", ".join(f'"{x.label}"' for x in every) + ".")
    return seat


def quoted(job: str, words: str) -> bool:
    """The user's words must contain the job: the job is always their exact words."""
    def norm(x: str) -> str:
        return _one(x).lower().translate({ord(ch): None for ch in "“”\"'‘’"})
    return bool(job.strip()) and norm(job) in norm(words)


def check_switches(s: Settings, d: Debate, seat: Seat, sw: dict) -> None:
    """Refuse switches the board can't honor for this seat, in plain words. Nothing changes when one is refused."""
    if sw.get("runs_headless"):
        reason = headless_reason(s, seat.app if seat.app in DISPLAY else "")
        if reason:
            raise DebateError(reason)
    if sw.get("must_pass") and seat.key in (d.origin, partner_of(d)):
        raise DebateError("The worker can't pass its own results. Give that job to another seat."
                          if seat.key == partner_of(d) else
                          "The lead reviews every result anyway, so it doesn't need to pass them first.")
    if sw.get("runs_headless") and seat.kind == "person":
        raise DebateError("A person's seat can't run on its own.")
    if sw.get("runs_headless") and seat.joined and seat.kind != "headless":
        raise DebateError(f"\"{seat.label}\" is held by a chat. Add a new seat that runs on its own instead.")


def _apply(seat: Seat, sw: dict) -> dict:
    f = {k: bool(v) for k, v in sw.items() if v is not None and k in ("gives_work", "must_pass", "sees_every_version")}
    # Turning "Must pass results" on turns "Must see every version" on with it, unless the user said otherwise.
    if sw.get("sees_every_version") is None and sw.get("must_pass") and not seat.must_pass:
        f["sees_every_version"] = True
    if sw.get("runs_headless") is not None:
        f["runs_headless"] = bool(sw["runs_headless"])
        if sw["runs_headless"]:
            f["kind"] = "headless"
            f["joined_at"] = seat.joined_at or 0.0
        elif seat.kind == "headless":
            f["kind"] = "chat"
            f["joined_at"] = None
    return f


def _undo_of(seat: Seat) -> str:
    return json.dumps({"job": seat.job, "gives_work": seat.gives_work, "must_pass": seat.must_pass,
                       "sees_every_version": seat.sees_every_version, "runs_headless": seat.runs_headless,
                       "kind": seat.kind, "joined_at": seat.joined_at})


def post_as(store: Store, d: Debate, via: Seat, words: str, to: str, record: bool = False, c=None) -> int:
    """The user's own words, posted by a chat on their behalf: a comment from the Owner, marked as coming through
    that seat. record: the words behind a job or seat change, kept in the transcript; they need no answer."""
    return store.add_comment(d.id, words[:COMMENT_LIMIT], c=c, author_id=OWNER_ID, author_role=OWNER, addressed_to=to,
                             via=f"the {via.label} chat", via_seat=via.key, answered_turn=0 if record else None).id


# --- who can direct a seat (direct.py) --------------------------------------------------------------------------


def _direct_words(store: Store, d: Debate, direct: Direct, c=None) -> str:
    return direct_words(direct, store.owner_name(c=c), picked_names(direct, direct_team(store, d, c=c)))


def _stricter_from(store: Store, s: Settings, d: Debate, seat: Seat, text: str) -> Direct | None:
    """What a chat asked for in who_can_direct, if it only makes the seat stricter; the board page is the only place to
    let more people in. None when it asked for nothing."""
    if not (text or "").strip():
        return None
    crew = direct_team(store, d)
    direct, problem = parse_direct(text, store.owner_name(), crew)
    if direct is None:
        raise DebateError(f"{problem} Nothing changed.")
    if not is_stricter(direct, seat.direct, crew):
        raise DebateError(f"A chat can only make this stricter, and that would let more people direct {seat.label}. "
                          f"That is done on the board page, under Seats: {s.public_url}/d/{d.id}. Nothing changed. Give "
                          "the user that link.")
    return direct


def _change_direct(store: Store, d: Debate, seat: Seat, direct: Direct, how: str, c) -> None:
    """Saves the setting, logs it, and holds what is still waiting and no longer allowed."""
    before, after = _direct_words(store, d, seat.direct, c), _direct_words(store, d, direct, c)
    if seat.id is None:  # a side of a background debate, which has no seat of its own yet
        store.set_seat(d.id, seat.key, c=c, label=seat.label)
    store.set_seat(d.id, seat.key, c=c, direct=direct)
    if before != after:
        owner = store.owner_name(c=c)
        store.add_comment(d.id, f"{owner[0].upper()}{owner[1:]} changed who can direct {seat.label}{how}: from {before} "
                                f"to {after}.", c=c)
    store.comments(d.id, c=c)


def page_set_direct(a: Access, debate_id: str, key: str, mode: str, people: list[int]) -> None:
    """The Owner chooses who can direct a seat."""
    if a.role != OWNER:
        raise TeamError("Only the Owner can change who can direct a seat.")
    st = a.store
    d = _debate(st, debate_id)
    seat = st.bot_seats(d.id).get(key)
    if seat is None:
        raise NotFound("There is no such seat.")
    if mode not in MODES:
        raise DebateError("Pick who can direct this seat.")
    crew = {m["user_id"] for m in direct_team(st, d)}
    picked = [p for p in dict.fromkeys(people) if p in crew]
    if mode == "custom" and not picked:
        raise DebateError("Pick at least one person by name, or choose Only me.")
    with st.tx() as c:
        _change_direct(st, d, seat, Direct(mode, picked if mode == "custom" else []), "", c)


def page_send_on(a: Access, debate_id: str, comment_id: int, key: str) -> None:
    """Send it on: a held message goes to the seat at its next turn, in its own words, with both names. It is a message
    and nothing more: never an approval. Pressing it again changes nothing."""
    st = a.store
    with st.tx() as c:
        d = st.get_debate(debate_id, c=c)
        seat = st.bot_seats(debate_id, c=c).get(key) if d else None
        found = next((x for x in st.comments(debate_id, c=c) if x.id == comment_id), None) if d else None
        if seat is None or found is None or found.author_id is None or not found.for_side(key):
            raise NotFound("There is no such message.")
        if not may_send_on(a, seat):
            raise TeamError(f"You can't direct {seat.label}, so you can't send a message on to it." if a.role == "Approver"
                            else "Only the Owner, or an Approver who can direct this seat, can send a message on.")
        if not found.is_held(key):
            return
        if d.status in ENDED:
            raise DebateError("This session has ended, so the message would not be read.")
        st.send_on(debate_id, comment_id, key, a.user_id, c=c)


# --- the chat tools ------------------------------------------------------------------------------------------


def set_my_job(store: Store, s: Settings, caller_app: str | None, debate_id: str, handle: str, job: str = "",
               who_can_direct: str = "") -> str:
    d = _debate(store, debate_id)
    seat = _my_seat(store, d, caller_app, handle)
    words = (job or "").strip()[:2000]
    if not words and not (who_can_direct or "").strip():
        raise DebateError("Pass the user's words for this seat's job, exactly as they said them.")
    direct = _stricter_from(store, s, d, seat, who_can_direct)
    if words:
        only_on_the_page(store, d, f"{s.public_url}/d/{d.id}")
    owner = store.owner_name()
    with store.tx() as c:
        if words:
            store.set_seat(d.id, seat.key, c=c, job=words, job_by=f"the {seat.label} chat, in {owner}'s words",
                           job_at=store.clock(), job_undo=None)
            store.add_comment(d.id, f"{owner[0].upper()}{owner[1:]} set {seat.label}'s job (through its chat): "
                                    f"\"{words}\".", c=c)
        if direct is not None:
            _change_direct(store, d, seat, direct, f" (through the {seat.label} chat)", c)
    who = (f"Who can direct this seat is now: {_direct_words(store, d, direct)}. Repeat it back to the user in one line."
           if direct is not None else "")
    if not words:
        return who
    return ((who + " " if who else "") + f"This seat's job is now, in the user's words: \"{words}\". Repeat it back to the user in one line. It is "
            "added to this seat's turn every time.")


def set_seat_job(store: Store, s: Settings, caller_app: str | None, debate_id: str, handle: str, target: str,
                 job: str | None, switches: dict, users_words: str, who_can_direct: str = "") -> str:
    d = _debate(store, debate_id)
    me = _my_seat(store, d, caller_app, handle)
    if not me.gives_work:
        raise DebateError("Only a seat that gives out work can change another seat's job, and only quoting the user. "
                          "This seat doesn't give out work, so nothing changed.")
    if job is not None or any(v is not None for v in switches.values()):
        only_on_the_page(store, d, f"{s.public_url}/d/{d.id}")
    seat = seat_named(store, d, target)
    if seat.key == me.key:
        if any(v is not None for v in switches.values()):
            raise DebateError("A seat can't change its own switches. The user can change them on the board page. "
                              "Nothing changed.")
        raise DebateError("Use set_my_job for this seat's own job.")
    words = (users_words or "").strip()[:2000]
    if not words:
        raise DebateError("Quote the user's exact words in users_words. Nothing changed.")
    new_job = None if job is None else job.strip()[:2000]
    if new_job and not quoted(new_job, words):
        raise DebateError("The job must be the user's own words, taken from users_words. Nothing changed.")
    check_switches(s, d, seat, switches)
    direct = _stricter_from(store, s, d, seat, who_can_direct)
    how = f" (through the {me.label} chat)"
    if direct is not None and new_job is None and all(v is None for v in switches.values()):
        # Only who can direct it: the job, the switches and their Undo stay as they are.
        with store.tx() as c:
            post_as(store, d, me, words, seat.key, record=True, c=c)
            _change_direct(store, d, seat, direct, how, c)
        return (f"Who can direct {seat.label} is now: {_direct_words(store, d, direct)}. Repeat it back to the user in "
                "one line.")
    owner = store.owner_name()
    f = {**_apply(seat, switches), "job_undo": _undo_of(seat)}
    if new_job is not None:
        f.update(job=new_job, job_by=f"the {me.label} chat, quoting {owner}", job_at=store.clock())
    after = {**seat.__dict__, **f}
    sw = switch_words(after)
    with store.tx() as c:
        store.set_seat(d.id, seat.key, c=c, **f)
        post_as(store, d, me, words, seat.key, record=True, c=c)
        store.add_comment(d.id, f"Set by the {me.label} chat, quoting {owner}: {seat.label}"
                                + (f": \"{after['job']}\"" if after["job"] else "") + (f"; {sw}" if sw else "")
                                + ". The user can undo it on the board page.", c=c)
        if direct is not None:
            _change_direct(store, d, seat, direct, how, c)
    return ((f"Who can direct {seat.label} is now: {_direct_words(store, d, direct)}. " if direct is not None else "")
            + f"Changed {seat.label}" + (f": its job is now \"{after['job']}\"" if after["job"] else "")
            + (f"; {sw}" if sw else "") + ". Repeat it back to the user in one line. They can undo it on the board page.")


def add_seat(store: Store, s: Settings, caller_app: str | None, debate_id: str, handle: str, *, app: str, label: str,
             job: str = "", switches: dict | None = None, person: str = "", users_words: str = "") -> str:
    d = _debate(store, debate_id)
    if d.mode != "tasks":
        raise DebateError("Extra seats work in task sessions. A live debate has two sides.")
    me = _my_seat(store, d, caller_app, handle)
    if not me.gives_work:
        raise DebateError("Only a seat that gives out work can bring in another seat. Nothing changed.")
    only_on_the_page(store, d, f"{s.public_url}/d/{d.id}")
    every = list(store.seats(d.id).values())
    if len(every) >= s.max_seats:
        raise DebateError(f"This session already has {len(every)} seats, the most this board allows (MAX_SEATS is "
                          f"{s.max_seats}).")
    words = (users_words or "").strip()[:2000]
    if not words:
        raise DebateError("Quote the user's exact words in users_words. Nothing changed.")
    job = (job or "").strip()[:2000]
    if job and not quoted(job, words):
        raise DebateError("The job must be the user's own words, taken from users_words. Nothing changed.")
    app = {"chatgpt": "gpt", "gpt": "gpt", "claude": "claude", "grok": "grok",
           "person": "person"}.get((app or "").strip().lower(), "")
    if not app:
        raise DebateError("app must be claude, chatgpt, grok or person.")
    label = _one(label)[:60] or ("You" if app == "person" else DISPLAY[app])
    if any(x.label.lower() == label.lower() for x in every):
        raise DebateError(f"There is already a seat named \"{label}\". Pick another name.")
    owner = store.owner_name()
    user_id = None
    if app == "person":
        who = _one(person).lower()
        if not who or who in ("me", "you", "the user", "owner", "the owner", _one(owner).lower()):
            user_id = OWNER_ID
        else:
            members = store.memberships(client_id=d.client_id) if d.client_id is not None else []
            hits = [m for m in members if who in (m["name"] or "").lower()]
            if len(hits) != 1:
                raise DebateError(f"Several people on this client's team match \"{person}\". Use their full name."
                                  if hits else f"No one on this client's team is named \"{person}\". Invite them on "
                                               "the Team page first.")
            user_id = hits[0]["user_id"]
    sw = {k: bool(v) for k, v in (switches or {}).items() if v is not None}
    if sw.get("runs_headless"):
        reason = headless_reason(s, app if app in DISPLAY else "")
        if reason:
            raise DebateError(reason)
        if app == "person":
            raise DebateError("A person's seat can't run on its own.")
    key = live.new_key(store, d.id, app)
    kind = "person" if app == "person" else "headless" if sw.get("runs_headless") else "chat"
    fields = dict(app=app, kind=kind, label=label, job=job, job_by=f"the {me.label} chat, quoting {owner}" if job else "",
                  job_at=store.clock() if job else None, user_id=user_id, gives_work=sw.get("gives_work", False),
                  # "Must see every version" is on by default for a seat that must pass results.
                  must_pass=sw.get("must_pass", False),
                  sees_every_version=sw.get("sees_every_version", sw.get("must_pass", False)),
                  runs_headless=sw.get("runs_headless", False),
                  joined_at=store.clock() if kind in ("person", "headless") else None)
    words_on = switch_words(fields)
    with store.tx() as c:
        store.set_seat(d.id, key, c=c, **fields)
        post_as(store, d, me, words, key, record=True, c=c)
        store.add_comment(d.id, f"Set by the {me.label} chat, quoting {owner}: added {label}"
                                + (f": \"{job}\"" if job else "") + (f"; {words_on}" if words_on else "") + ".", c=c)
        if kind == "chat":
            store.enqueue(d.id, f"seat:{d.id}:{key}", f"Bring in {label}: {d.title}",
                          f"Open your {DISPLAY[app]} chat and say: join the board debate {d.id} as {label}.",
                          link=f"{s.public_url}/d/{d.id}", c=c)
    if kind == "person":
        return (f"Added {label}, filled by {store.display_name(user_id) if user_id != OWNER_ID else owner} on the "
                f"board page" + (f", with the job \"{job}\"" if job else "") + ". Repeat it back to the user in one line.")
    if kind == "headless":
        return (f"Added {label}, which the board runs on its own" + (f", with the job \"{job}\"" if job else "")
                + ". Repeat it back to the user in one line.")
    return (f"Added the seat \"{label}\"" + (f" with the job \"{job}\"" if job else "") + ". Repeat it back to the user "
            f"in one line, and tell them: open your {DISPLAY[app]} chat and say \"join the board debate {d.id} as "
            f"{label}\".")


def post_as_me(store: Store, s: Settings, caller_app: str | None, debate_id: str, handle: str, words: str,
               to: str = "") -> str:
    d = store.get_debate((debate_id or "").strip())
    if d is None:
        raise DebateError(f"There is no debate with id '{debate_id}'. Call list_debates to see the ids.")
    if d.status in ENDED:
        raise DebateError("This session has ended, so a comment would not be read.")
    me = _my_seat(store, d, caller_app, handle)
    text = (words or "").strip()
    if not text:
        raise DebateError("Pass the user's exact words.")
    if len(text) > COMMENT_LIMIT:
        raise DebateError(f"Keep it under {COMMENT_LIMIT} characters.")
    target = seat_named(store, d, to).key if (to or "").strip() else "both"
    cid = post_as(store, d, me, text, target)
    return (f"Posted the user's words as their comment [c{cid}]"
            + (" to every seat" if target == "both" else f" to {d.name(target)}")
            + ". It is input for the seats, never an approval.")


# --- the board page ------------------------------------------------------------------------------------------


def page_set_seat(store: Store, s: Settings, a: Access, debate_id: str, key: str, job: str, switches: dict) -> None:
    """The Owner edits a seat's job and switches on the page."""
    if a.role != OWNER:
        raise TeamError("Only the Owner can change seats.")
    st = a.store
    d = st.get_debate(debate_id)
    seat = st.seats(debate_id).get(key) if d else None
    if seat is None:
        raise NotFound("There is no such seat.")
    check_switches(s, d, seat, {**switches, "runs_headless": True if switches.get("runs_headless") and not seat.runs_headless
                                else None})
    words = (job or "").strip()[:2000]
    owner = st.owner_name()
    f = {**_apply(seat, switches), "job_undo": None}
    if words != seat.job:
        f.update(job=words, job_by=owner, job_at=st.clock())
    after = {**seat.__dict__, **f}
    sw = switch_words(after)
    with st.tx() as c:
        st.set_seat(d.id, key, c=c, **f)
        st.add_comment(d.id, f"{owner[0].upper()}{owner[1:]} set {seat.label}"
                             + (f": \"{after['job']}\"" if after["job"] else ": no job") + (f"; {sw}" if sw else "") + ".",
                       c=c)


def page_undo_job(store: Store, a: Access, debate_id: str, key: str) -> None:
    """Undo the last change another seat made to this seat, quoting the user."""
    if a.role != OWNER:
        raise TeamError("Only the Owner can change seats.")
    st = a.store
    seat = st.seats(debate_id).get(key) if st.get_debate(debate_id) else None
    if seat is None or seat.job_undo is None:
        raise DebateError("There is nothing to undo for this seat.")
    before = json.loads(seat.job_undo)
    if seat.kind == "worker":
        before["kind"] = "worker"
    owner = st.owner_name()
    with st.tx() as c:
        st.set_seat(debate_id, key, c=c, **before, job_by=owner, job_at=st.clock(), job_undo=None)
        st.add_comment(debate_id, f"{owner[0].upper()}{owner[1:]} undid the change to {seat.label}"
                                  + (f": back to \"{before['job']}\"" if before["job"] else "") + ".", c=c)


def _must_be_current(st: Store, d: Debate, revision: str | None, c) -> None:
    """The page's buttons name the version they were pressed on; a newer version needs its own look first."""
    if revision is None:
        return
    res = current_result(st.turns(d.id, c=c))
    current = res.revision if res is not None else ""
    if revision != current:
        raise DebateError(f"The result changed since you opened the page: version {short_rev(current)} is current now. "
                          "Look at it and press again." if current
                          else "The result changed since you opened the page. Reload it and look again.")


def _note_in_turn(st: Store, d: Debate, a: Access, note: str, c) -> str:
    """The words for Accept anyway and Send back. Every seat reads that turn, so an Approver who can't direct all of
    them decides as usual, but their words go in as their own message, held where they can't direct the seat."""
    words = note.strip()
    if not words or a.role == OWNER or all(can_direct(a.user_id, a.role, x.direct)
                                           for x in st.bot_seats(d.id, c=c).values()):
        return words
    add_their_note(st, d.id, a.user_id, f"Note with the decision on the result: {words}", c=c)
    st.comments(d.id, c=c)
    return ""


def _user_check(st: Store, d: Debate, verdict: str, notes: str, changes: list[str], c) -> Turn:
    """The user's own check, stored as a turn so the flow (and the transcript) has it, on the current version."""
    turns = st.turns(d.id, c=c)
    res = current_result(turns)
    body = (f"## Verdict\n{verdict}\n\n## Notes\n{notes}\n"
            + ("\n## Changes\n" + "\n".join(f"- {x}" for x in changes) + "\n" if changes else ""))
    sections = {"Verdict": verdict, "Notes": notes, **({"Changes": "\n".join(f"- {x}" for x in changes)} if changes else {})}
    now = st.clock()
    return st.add_turn(Turn(debate_id=d.id, round=task_count(turns, d), author=USER_KEY, role="checker", kind="check",
                            content=body, open_issues=list(changes), sections=sections, started_at=now,
                            finished_at=now, revision=res.revision if res is not None else ""), c=c)


def page_accept_anyway(store: Store, a: Access, debate_id: str, note: str = "", revision: str | None = None) -> None:
    """Accept anyway: the lead gets the result now, whatever the checkers said. Logged. It counts only for the version
    it was pressed on (revision, from the page; None: the current one)."""
    a.need("approve")
    st = a.store
    d = st.get_debate(debate_id)
    if d is None or d.status not in ("in_review", "flagged"):
        raise DebateError("There is no result waiting for checks.")
    who = st.owner_name() if a.user_id == OWNER_ID else st.display_name(a.user_id)
    with st.tx() as c:
        _must_be_current(st, d, revision, c)
        words = _note_in_turn(st, d, a, note, c)
        _user_check(st, d, "pass", f"Accepted anyway by {who}." + (f" {words}" if words else ""), [], c)
        st.transition(d.id, "user_accept_anyway", c=c, wait_reason="")
        st.add_comment(d.id, f"{who[0].upper()}{who[1:]} accepted the result anyway; {d.name(d.origin)} reviews it next.",
                       c=c)


def page_send_back(store: Store, a: Access, debate_id: str, note: str = "", revision: str | None = None) -> None:
    """Send a flagged result back to the worker with the user's note."""
    a.need("approve")
    st = a.store
    d = st.get_debate(debate_id)
    if d is None or d.status != "flagged":
        raise DebateError("Only a flagged result can be sent back from here.")
    who = st.owner_name() if a.user_id == OWNER_ID else st.display_name(a.user_id)
    with st.tx() as c:
        _must_be_current(st, d, revision, c)
        text = _note_in_turn(st, d, a, note, c) or "Fix what the checkers raised."
        _user_check(st, d, "fix", f"Sent back by {who}.", [text], c)
        st.transition(d.id, "user_send_back", c=c, wait_reason="")


def page_check_as(store: Store, s: Settings, a: Access, debate_id: str, verdict: str, notes: str,
                  changes: str = "", revision: str | None = None) -> str:
    """A person's check from the page, for the person seat they fill."""
    from board import tasks

    st = a.store
    d = st.get_debate(debate_id)
    if d is None:
        raise NotFound("There is no such debate.")
    seat = next((x for x in st.seats(d.id).values() if x.kind == "person" and x.user_id == a.user_id and x.must_pass),
                None)
    if seat is None:
        raise TeamError("You don't fill a seat that must pass results in this session.")
    turns = st.turns(d.id)
    _must_be_current(st, d, revision, None)
    # A person may change their verdict while the version is being checked; the newest counts.
    state = next((x for x in checker_states(d, turns) if x.key == seat.key), None)
    if d.status != "in_review" or state is None or state.how not in ("none", "checked"):
        raise DebateError("There is no result waiting for your check right now.")
    res = current_result(turns)
    lines = [x.strip().lstrip("-* ").strip() for x in (changes or "").splitlines() if x.strip()]
    text = (f"## Checked\n{res.revision if res is not None else ''}\n\n## Verdict\n{verdict}\n\n## Notes\n{notes}\n"
            + ("\n## Changes\n" + "\n".join(f"- {x}" for x in lines) + "\n" if lines else ""))
    try:
        parse_check(text)
    except FormatError as e:
        raise DebateError("; ".join(e.problems)) from e
    return tasks.post_check(st, s, d, seat, text)


__all__ = ["NO_HEADLESS", "headless_reason", "headless_ok", "set_my_job", "set_seat_job", "add_seat", "post_as_me",
           "page_set_seat", "page_undo_job", "page_accept_anyway", "page_send_back", "page_set_direct",
           "page_send_on", "page_check_as"]
