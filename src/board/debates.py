"""Debate operations shared by the CLI now and the MCP tools and web page later."""

from __future__ import annotations

from board.brief import Brief, validate
from board.config import Settings
from board.engine import current, debate_turns, finished_debating, latest
from board.models import AUTHORS, Debate, DebateSettings, Document
from board.store import Store, new_id


class DebateError(ValueError):
    """A plain-language problem the caller should show as is."""


def start_debate(store: Store, settings: Settings, *, title: str, brief: Brief | dict, origin: str = "claude",
                 mode: str = "handoff", client: str | None = None, focus: str = "",
                 documents: list[Document] | None = None, max_rounds: int | None = None,
                 turn_interval: int | None = None, turn_timeout: int | None = None,
                 claude_effort: str | None = None, codex_effort: str | None = None) -> Debate:
    if origin not in AUTHORS:
        raise DebateError("origin must be 'claude' or 'gpt'.")
    if mode not in ("handoff", "live", "tasks"):
        raise DebateError("mode must be 'live', 'tasks' or 'handoff'.")
    if not title.strip():
        raise DebateError("The debate needs a short title.")
    b = brief if isinstance(brief, Brief) else Brief.from_dict(brief)
    validate(b)
    if mode == "tasks":  # here "rounds" counts tasks
        rounds = min(max_rounds or 5, 10)
    else:
        rounds = min(max_rounds or settings.max_rounds, settings.rounds_cap)
    if not 1 <= rounds <= 20:
        raise DebateError("max rounds must be between 1 and 20.")
    debate = Debate(
        id=new_id(), title=title.strip(), status="open", origin=origin, mode=mode, brief=b.to_dict(),
        focus=focus.strip(), client=(client or None),
        settings=DebateSettings(
            max_rounds=rounds, time_limit_hours=settings.debate_hours or None,
            turn_interval=settings.turn_interval if turn_interval is None else turn_interval,
            turn_timeout=turn_timeout or settings.turn_timeout,
            claude_effort=claude_effort, codex_effort=codex_effort),
        next_run_at=store.clock(),
    )
    return store.create_debate(debate, documents)


def _get(store: Store, debate_id: str) -> Debate:
    d = store.get_debate(debate_id)
    if d is None:
        raise DebateError(f"There is no debate with id '{debate_id}'.")
    return d


def add_comment(store: Store, debate_id: str, text: str) -> None:
    d = _get(store, debate_id)
    if not text.strip():
        raise DebateError("The comment is empty.")
    if d.status in ("done", "failed"):
        raise DebateError("This debate has ended, so a comment would not be read.")
    store.add_comment(debate_id, text.strip())


def pause(store: Store, debate_id: str) -> None:
    d = _get(store, debate_id)
    if d.status in ("done", "failed"):
        raise DebateError("This debate has already ended.")
    store.update_debate(debate_id, status="paused", wait_reason="Paused by you.")


def resume(store: Store, debate_id: str) -> None:
    d = _get(store, debate_id)
    if d.status != "paused":
        raise DebateError("Only a paused debate can be resumed.")
    turns = store.turns(debate_id)
    if latest(current(d, turns), "conclusion") or finished_debating(d, turns, store.clock()):
        status = "finalizing"
    else:
        status = "running" if debate_turns(turns) else "open"
    store.update_debate(debate_id, status=status, failures=0, limit_waits=0, last_error="",
                        wait_reason="", next_run_at=store.clock())


def stop(store: Store, debate_id: str) -> None:
    d = _get(store, debate_id)
    if d.status in ("done", "failed"):
        raise DebateError("This debate has already ended.")
    store.update_debate(debate_id, status="failed", wait_reason="Stopped by you.")


def finalize_now(store: Store, debate_id: str) -> None:
    d = _get(store, debate_id)
    if d.status in ("done", "failed"):
        raise DebateError("This debate has already ended.")
    store.update_debate(debate_id, status="finalizing", wait_reason="", next_run_at=store.clock())


def extend(store: Store, settings: Settings, debate_id: str, rounds: int = 1, note: str = "") -> Debate:
    """Give a debate more rounds. A finished debate picks up again after its conclusion: both sides see the
    earlier conclusion and any dissent, debate the extra rounds, and write a new conclusion. A debate that is
    still going just gets a higher round limit."""
    d = _get(store, debate_id)
    if d.status == "failed":
        raise DebateError("This debate was stopped, so it can't be continued. Start a new one instead.")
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
    store.update_debate(debate_id, settings=s, status=status, failures=0, last_error="",
                        wait_reason="" if status != "paused" else d.wait_reason,
                        next_run_at=store.clock())
    store.add_comment(debate_id, note.strip() or default_note)
    return store.get_debate(debate_id)
