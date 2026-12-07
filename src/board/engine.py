"""The debate state machine. Pure functions over the stored turns: given what has happened so far,
what is the next step? No I/O here, so the rules are easy to test."""

from __future__ import annotations

from dataclasses import dataclass

from board.models import Author, Debate, Turn, other


@dataclass(frozen=True)
class Step:
    kind: str  # turn | conclusion | signoff
    author: Author
    round: int
    role: str  # proposer | critic | writer | reviewer


def proposer_for(round_: int, origin: Author) -> Author:
    """The origin model proposes in round 1; roles swap every round."""
    return origin if round_ % 2 == 1 else other(origin)


def debate_turns(turns: list[Turn]) -> list[Turn]:
    return [t for t in turns if t.kind == "turn"]


def converged(turns: list[Turn]) -> bool:
    """Stop rule: the last two turns, by different models, both agree with no open issues.

    Roles swap every round with the proposer speaking first, so the same model speaks twice in a
    row at each round boundary (critic, then next round's proposer). Those two never count: a new
    proposal must be reviewed by the other side before the debate can stop."""
    ts = debate_turns(turns)
    if len(ts) < 2:
        return False
    a, b = ts[-2], ts[-1]
    return a.author != b.author and all(t.agree and not t.open_issues for t in (a, b))


def current(debate: Debate, turns: list[Turn]) -> list[Turn]:
    """The turns since the debate was last extended. An extended debate keeps its earlier conclusion in the
    transcript, but only what comes after the extension decides what happens next."""
    return turns[debate.settings.restart_at_turn:]


def latest(turns: list[Turn], kind: str) -> Turn | None:
    return next((t for t in reversed(turns) if t.kind == kind), None)


def out_of_time(debate: Debate, now: float | None) -> bool:
    hours = debate.settings.time_limit_hours
    start = debate.settings.restarted_at or debate.created_at
    return bool(hours and now is not None and now >= start + hours * 3600)


def finished_debating(debate: Debate, turns: list[Turn], now: float | None = None) -> bool:
    fresh = debate_turns(current(debate, turns))
    return (converged(current(debate, turns)) or len(debate_turns(turns)) >= 2 * debate.settings.max_rounds
            or (bool(fresh) and out_of_time(debate, now)))


def stop_reason(debate: Debate, turns: list[Turn], now: float | None = None) -> str:
    if converged(current(debate, turns)):
        return "both sides agreed with no open issues"
    if len(debate_turns(turns)) < 2 * debate.settings.max_rounds and out_of_time(debate, now):
        return f"the {debate.settings.time_limit_hours:g}-hour time limit was reached"
    return f"the {debate.settings.max_rounds}-round limit was reached"


def next_step(debate: Debate, turns: list[Turn], force_finalize: bool = False,
              now: float | None = None) -> Step | None:
    if debate.status in ("done", "failed", "paused"):
        return None
    ts = debate_turns(turns)
    conclusion = latest(current(debate, turns), "conclusion")
    signoff = latest(current(debate, turns), "signoff")

    if conclusion and signoff:
        return None
    if conclusion:
        return Step("signoff", other(conclusion.author), conclusion.round, "reviewer")
    if force_finalize or debate.status == "finalizing" or finished_debating(debate, turns, now):
        # The model whose turn would be next writes the conclusion.
        writer = other(ts[-1].author) if ts else debate.origin
        last_round = ts[-1].round if ts else 1
        return Step("conclusion", writer, last_round, "writer")

    n = len(ts)
    round_ = n // 2 + 1
    proposer = proposer_for(round_, debate.origin)
    if n % 2 == 0:
        return Step("turn", proposer, round_, "proposer")
    return Step("turn", other(proposer), round_, "critic")
