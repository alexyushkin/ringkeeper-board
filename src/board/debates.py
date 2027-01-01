"""Debate operations shared by the CLI now and the MCP tools and web page later."""

from __future__ import annotations

from board import approvals
from board.brief import Brief, validate
from board.config import Settings
from board.engine import current, debate_turns, finished_debating, latest
from board.models import AUTHORS, BACKGROUND_APPS, Debate, DebateSettings, Document, other
from board.rounds import ROUNDS_DEFAULT
from board.store import Store, new_id
from board.threads import MAX_TASKS_CAP
from board.transitions import ENDED, BoardError


DebateError = BoardError  # a plain-language problem the caller shows as is; refused status changes are one too


def start_debate(store: Store, settings: Settings, *, title: str, brief: Brief | dict, origin: str = "claude",
                 mode: str = "handoff", client: str | None = None, focus: str = "",
                 documents: list[Document] | None = None, max_rounds: int | None = None,
                 turn_interval: int | None = None, turn_timeout: int | None = None,
                 claude_effort: str | None = None, codex_effort: str | None = None, partner: str = "",
                 project=None, setup: dict[str, str] | None = None, c=None) -> Debate:
    """`project`, `setup`: a round of a project (project_setup.start_round), and the user's saved texts it starts with."""
    if origin not in AUTHORS:
        raise DebateError("origin must be 'claude', 'gpt' or 'grok'.")
    if mode == "handoff" and origin not in BACKGROUND_APPS:
        raise DebateError("The board can only run Claude and ChatGPT in the background. Use mode 'live' for a debate "
                          "with a Grok chat.")
    if mode not in ("handoff", "live", "tasks"):
        raise DebateError("mode must be 'live', 'tasks' or 'handoff'.")
    if not title.strip():
        raise DebateError("The debate needs a short title.")
    b = brief if isinstance(brief, Brief) else Brief.from_dict(brief)
    if setup is None:  # the board writes a round's brief itself, from what the user said
        validate(b)
    if mode == "tasks":  # here "rounds" counts tasks
        rounds = min(max_rounds or 5, MAX_TASKS_CAP)
    else:
        rounds = min(max_rounds or settings.max_rounds, settings.rounds_cap)
    if not 1 <= rounds <= (MAX_TASKS_CAP if mode == "tasks" else 20):
        raise DebateError(f"max rounds must be between 1 and {MAX_TASKS_CAP if mode == 'tasks' else 20}.")
    # Who approves publishing starts as the user set it on the Settings page; no chat can ask for it.
    lead = mode == "tasks" and project is None and c is None and approvals.new_sessions_publish(store)
    debate = Debate(
        id=new_id(), title=title.strip(), status="open", origin=origin, mode=mode, brief=b.to_dict(),
        focus=focus.strip(), client=(client or None),
        settings=DebateSettings(
            max_rounds=rounds, time_limit_hours=settings.debate_hours or None,
            turn_interval=settings.turn_interval if turn_interval is None else turn_interval,
            turn_timeout=turn_timeout or settings.turn_timeout,
            claude_effort=claude_effort, codex_effort=codex_effort, setup=setup,
            **({"per_task": True, "rounds": ROUNDS_DEFAULT} if mode == "tasks" else {}),
            **({"lead_publishes": True} if lead else {})),
        next_run_at=store.clock(), partner=partner or other(origin),
        client_id=project.client_id if project else None, project_id=project.id if project else None,
    )
    return store.create_debate(debate, documents, c=c)


def _get(store: Store, debate_id: str) -> Debate:
    d = store.get_debate(debate_id)
    if d is None:
        raise DebateError(f"There is no debate with id '{debate_id}'.")
    return d


def add_comment(store: Store, debate_id: str, text: str):
    """The Owner's comment, from a chat or the command line: tagged like any other (@claude, @gpt, @grok, @name)."""
    from board.team import OWNER, Access, add_comment as team_comment

    d = _get(store, debate_id)
    if not text.strip():
        raise DebateError("The comment is empty.")
    if d.status in ENDED:
        raise DebateError("This debate has ended, so a comment would not be read.")
    return team_comment(store, Access(store.owner_id, OWNER, d.client_id, store), debate_id, text)


def pause(store: Store, debate_id: str, c=None) -> None:
    if c is None:
        _get(store, debate_id)
    store.transition(debate_id, "user_pause", c=c, wait_reason="Paused by you.")


def resume(store: Store, debate_id: str) -> None:
    d = _get(store, debate_id)
    turns = store.turns(debate_id)
    if d.settings.per_task:
        from board.project_board import settle
        from board.threads import standing, sync

        with store.tx() as c:
            every = store.tasks_of(d.id, c=c)
            to, reason = standing(store, d, every, c) if every else ("open", "")
            store.transition(d.id, "user_resume", to, c=c, wait_reason=reason)
            sync(store, d.id, c)
            settle(store, d.id, c)
        return
    if d.mode == "tasks":
        from board.engine import MAX_FIX_ROUNDS, fix_rounds, review_state

        target = "running" if turns else "open"
        if turns and turns[-1].kind in ("result", "check"):
            # A result being checked, or flagged for the user, goes back to where it was.
            state = review_state(Debate(**{**d.__dict__, "status": "in_review"}), turns)
            if state == "fix" and turns[-1].kind == "check" and fix_rounds(turns) >= MAX_FIX_ROUNDS:
                state = "flag"
            target = {"pending": "in_review", "flag": "flagged"}.get(state, target)
        if target == "running" and _waits_again(store, d, turns):
            return
    elif latest(current(d, turns), "conclusion") or finished_debating(d, turns, store.clock()):
        target = "finalizing"
    else:
        target = "running" if debate_turns(turns) else "open"
    store.transition(debate_id, "user_resume", target, failures=0, limit_waits=0, last_error="", wait_reason="",
                     next_run_at=store.clock())


def _waits_again(store: Store, d: Debate, turns: list) -> bool:
    """A session paused while something waited for the user's approval waits for that again."""
    from board.approvals import waits_for, wait_reason_for
    from board.project_board import settle
    from board.threads import Thread

    th = Thread(d, turns)
    with store.tx() as c:
        if not any(waits_for(store, th, c)):
            return False
        store.transition(d.id, "user_resume", "waiting_approval", c=c, failures=0, limit_waits=0, last_error="",
                         wait_reason=wait_reason_for(store, th, c), next_run_at=store.clock())
        settle(store, d.id, c)
    return True


def stop(store: Store, debate_id: str) -> None:
    _get(store, debate_id)
    store.transition(debate_id, "user_stop", wait_reason="Stopped by you.")


def finalize_now(store: Store, debate_id: str) -> None:
    _get(store, debate_id)
    store.transition(debate_id, "user_finalize", wait_reason="", next_run_at=store.clock())


def extend(store: Store, settings: Settings, debate_id: str, rounds: int = 1, note: str = "") -> Debate:
    """Give a debate more rounds. A finished debate picks up again after its conclusion: both sides see the
    earlier conclusion and any dissent, debate the extra rounds, and write a new conclusion. A debate that is
    still going just gets a higher round limit."""
    d = _get(store, debate_id)
    if d.status in ("stopped", "failed"):
        raise DebateError(f"This debate was {'stopped' if d.status == 'stopped' else 'ended by an error'}, so it can't "
                          f"be continued. Start a new one instead.")
    if d.mode == "tasks":
        raise DebateError("Task sessions can't be extended. Start a new task session instead.")
    if not 1 <= rounds <= settings.rounds_cap:
        raise DebateError(f"Add between 1 and {settings.rounds_cap} rounds at a time.")
    turns = store.turns(debate_id)
    now_turns = current(d, turns)
    s = d.settings
    done_rounds = (len(debate_turns(turns)) + 1) // 2
    if d.status == "done":
        s.max_rounds = done_rounds + rounds
        s.restart_at_turn = len(turns)
        s.restarted_at = store.clock()
        status = "running"
        default_note = (f"The user extended this debate by {rounds} round(s) after the conclusion above, "
                        "to settle what is still open. Debate the unresolved points and any dissent; "
                        "a new conclusion follows.")
    elif latest(now_turns, "conclusion"):
        raise DebateError("The conclusion is being signed off right now. Wait until the debate is done "
                          "(a few minutes), then extend it.")
    else:
        s.max_rounds = max(s.max_rounds, done_rounds) + rounds
        status = "running" if d.status == "finalizing" else d.status
        default_note = f"The user added {rounds} round(s) to this debate."
    fields = dict(settings=s, failures=0, last_error="", next_run_at=store.clock())
    with store.tx() as c:
        if status != d.status:  # a finished or finishing debate starts debating again
            store.transition(debate_id, "user_extend", status, c=c, wait_reason="", **fields)
        else:
            store.update_debate(debate_id, c=c, **fields)
        store.add_comment(debate_id, note.strip() or default_note, c=c)
    return store.get_debate(debate_id)
