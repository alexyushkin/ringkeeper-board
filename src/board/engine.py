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
    """The time limit counts awake time only: time the board's PC was asleep doesn't use it up."""
    hours = debate.settings.time_limit_hours
    start = debate.settings.restarted_at or debate.created_at
    return bool(hours and now is not None and now - debate.asleep >= start + hours * 3600)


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
    if debate.status in ("done", "stopped", "failed", "paused", "waiting_approval"):
        return None
    if debate.mode == "tasks":
        return task_step(debate, turns)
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


# --- task mode: the lead chat assigns and reviews, the worker chat does the work ------------------
#
# task -> result -> review. A result may list actions that need the user's approval (spend, outreach,
# production changes). The lead reviews first; only when it ACCEPTS such a result does the session wait for
# the user. Approved: the worker does those actions and reports again. Declined: the lead decides what next.

def _result_before(turns: list[Turn], i: int) -> int | None:
    for j in range(i - 1, -1, -1):
        if turns[j].kind == "result":
            return j
        if turns[j].kind == "task":
            return None
    return None


def approval_state(debate: Debate, turns: list[Turn], i: int) -> str:
    """For the accepting review at index i: none (nothing to approve), pending, approved, declined, or after
    (the lead's next review once the user declined)."""
    r = _result_before(turns, i)
    if r is None or not turns[r].open_issues:
        return "none"
    dec = debate.decision
    if dec is not None and dec.result_turn_id == turns[r].id:
        return dec.state if i < dec.decided_turns else "after"
    return "pending"


def _is_accept(t: Turn) -> bool:
    return t.kind == "review" and t.sections.get("Verdict") == "accept"


def task_count(turns: list[Turn], debate: Debate | None = None) -> int:
    """Tasks assigned so far: the first task, plus each accepting review that assigned a next one (a next task
    in a review that sent actions to the user for approval doesn't count)."""
    n = 0
    for i, t in enumerate(turns):
        if t.kind == "task":
            n += 1
        elif _is_accept(t) and t.sections.get("Task"):
            if debate is None or approval_state(debate, turns, i) in ("none", "after"):
                n += 1
    return n


def revisions(turns: list[Turn]) -> int:
    """How many times the current task has been sent back."""
    n = 0
    for t in reversed(turns):
        if t.kind == "task" or _is_accept(t):
            break
        if t.kind == "review" and t.sections.get("Verdict") == "revise":
            n += 1
    return n


def waiting_for_approval(debate: Debate, turns: list[Turn]) -> Turn | None:
    """The worker's result whose actions the lead accepted and the user hasn't decided on yet."""
    if len(turns) <= debate.settings.restart_at_turn or not _is_accept(turns[-1]):
        return None
    if approval_state(debate, turns, len(turns) - 1) != "pending":
        return None
    return turns[_result_before(turns, len(turns) - 1)]


def task_step(debate: Debate, turns: list[Turn]) -> Step | None:
    lead, worker = debate.origin, other(debate.origin)
    fresh = current(debate, turns)
    n = task_count(turns, debate) - task_count(turns[:debate.settings.restart_at_turn], debate)
    if not fresh:
        return Step("task", lead, 1, "lead")
    last = turns[-1]
    if last.kind == "task":
        return Step("result", worker, n, "worker")
    if last.kind == "result":
        return Step("review", lead, n, "lead")  # the lead always reviews first
    if last.kind == "review":
        verdict = last.sections.get("Verdict")
        if verdict == "revise":
            return Step("result", worker, n, "worker")
        if verdict == "accept":
            state = approval_state(debate, turns, len(turns) - 1)
            if state == "pending":
                return None  # the user approves or declines on the board page
            if state == "approved":
                return Step("result", worker, n, "worker")  # do the approved actions and report
            if state == "declined":
                return Step("review", lead, n, "lead")  # the lead decides what next
            if last.sections.get("Task") and n <= debate.settings.max_rounds:
                return Step("result", worker, n, "worker")
    return None
