"""The debate state machine. Pure functions over the stored turns: given what has happened so far,
what is the next step? No I/O here, so the rules are easy to test."""

from __future__ import annotations

from dataclasses import dataclass

from board.models import USER_KEY, Debate, Turn, opposite, partner_of


@dataclass(frozen=True)
class Step:
    kind: str  # turn | conclusion | signoff | task | result | review | check
    author: str  # the seat key
    round: int
    role: str  # proposer | critic | writer | reviewer | lead | worker | checker


def proposer_for(round_: int, d) -> str:
    """The opening seat proposes in round 1; roles swap every round. `d` is the debate (or, as before, the opening
    app's key)."""
    if isinstance(d, str):
        return d if round_ % 2 == 1 else ("gpt" if d == "claude" else "claude")
    return d.origin if round_ % 2 == 1 else partner_of(d)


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
    if debate.status in ("done", "stopped", "failed", "paused", "waiting_approval", "flagged"):
        return None
    if debate.mode == "tasks":
        return task_step(debate, turns)
    ts = debate_turns(turns)
    conclusion = latest(current(debate, turns), "conclusion")
    signoff = latest(current(debate, turns), "signoff")

    if conclusion and signoff:
        return None
    if conclusion:
        return Step("signoff", opposite(debate, conclusion.author), conclusion.round, "reviewer")
    if force_finalize or debate.status == "finalizing" or finished_debating(debate, turns, now):
        # The model whose turn would be next writes the conclusion.
        writer = opposite(debate, ts[-1].author) if ts else debate.origin
        last_round = ts[-1].round if ts else 1
        return Step("conclusion", writer, last_round, "writer")

    n = len(ts)
    round_ = n // 2 + 1
    proposer = proposer_for(round_, debate)
    if n % 2 == 0:
        return Step("turn", proposer, round_, "proposer")
    return Step("turn", opposite(debate, proposer), round_, "critic")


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
    lead, worker = debate.origin, partner_of(debate)
    fresh = current(debate, turns)
    n = task_count(turns, debate) - task_count(turns[:debate.settings.restart_at_turn], debate)
    if not fresh:
        return Step("task", lead, 1, "lead")
    last = turns[-1]
    if last.kind == "task":
        return Step("result", worker, n, "worker")
    if last.kind in ("result", "check"):
        # Seats that must pass results check it first; the lead reviews once they all have (or the user accepted
        # it anyway).
        state = review_state(debate, turns)
        if state == "pending":
            return Step("check", pending_checkers(debate, turns)[0], n, "checker")
        if state == "flag":
            return None
        if state == "fix":
            return Step("result", worker, n, "worker")
        return Step("review", lead, n, "lead")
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


# --- the review flow: seats with "Must pass results" check each result before the lead sees it -----------------
#
# result -> check (every required checker, at once) -> all pass: the lead reviews; one fix: back to the worker with
# every checker's notes; one flag: the user decides. After a fix, only the checkers that asked for it (and those that
# see every version) check the new version. A result goes back for fixes at most MAX_FIX_ROUNDS times.
# The cloud board has the same rules in cloud/src/rules.ts. Change both together.

MAX_FIX_ROUNDS = 3


def _latest_result(turns: list[Turn]) -> int:
    """Index of the latest result in the current task, or -1."""
    for i in range(len(turns) - 1, -1, -1):
        if turns[i].kind == "result":
            return i
        if turns[i].kind in ("task", "review"):
            return -1
    return -1


def required_checkers(debate: Debate, turns: list[Turn], r: int | None = None) -> list[str]:
    """Which checkers must check the result at index r: all of them for a first version or one after the lead's
    revise; after checkers' fixes, only those that asked (or flagged) and those that see every version."""
    r = _latest_result(turns) if r is None else r
    checkers = list(debate.checkers or [])
    if not checkers or r < 0:
        return []
    prev = -1
    for i in range(r - 1, -1, -1):
        if turns[i].kind == "result":
            prev = i
            break
        if turns[i].kind in ("task", "review"):
            break
    if prev < 0:
        return [k for k, _ in checkers]
    askers = {t.author for t in turns[prev + 1:r] if t.kind == "check" and t.sections.get("Verdict") in ("fix", "flag")}
    if USER_KEY in askers:
        return [k for k, _ in checkers]
    return [k for k, every in checkers if k in askers or every]


def review_state(debate: Debate, turns: list[Turn]) -> str:
    """Where the checks of the latest result stand: none | pending | passed | fix | flag | override."""
    r = _latest_result(turns)
    if r < 0:
        return "none"
    checks = [t for t in turns[r + 1:] if t.kind == "check"]
    by_user = next((t for t in reversed(checks) if t.author == USER_KEY), None)
    if by_user is not None:
        return "override" if by_user.sections.get("Verdict") == "pass" else "fix"
    required = required_checkers(debate, turns, r)
    if not required:
        return "none"
    latest_by: dict[str, str] = {}
    for t in checks:
        latest_by[t.author] = t.sections.get("Verdict", "")
    if "flag" in latest_by.values():
        return "flag"
    if any(k not in latest_by for k in required):
        return "pending"
    return "fix" if "fix" in latest_by.values() else "passed"


def pending_checkers(debate: Debate, turns: list[Turn]) -> list[str]:
    """The checkers still to answer on the latest result."""
    r = _latest_result(turns)
    if r < 0:
        return []
    done = {t.author for t in turns[r + 1:] if t.kind == "check"}
    return [k for k in required_checkers(debate, turns, r) if k not in done]


def fix_rounds(turns: list[Turn]) -> int:
    """How many times the current task's result went back to the worker because of checkers."""
    n = 0
    for i in range(len(turns) - 1, -1, -1):
        t = turns[i]
        if t.kind == "task" or (t.kind == "review" and t.sections.get("Verdict") == "accept"):
            break
        if t.kind == "result" and i > 0:
            j = i - 1
            while j >= 0 and turns[j].kind == "check":
                j -= 1
            if j < i - 1 and any(c.sections.get("Verdict") in ("fix", "flag") for c in turns[j + 1:i]):
                n += 1
    return n


def latest_checks(turns: list[Turn]) -> list[Turn]:
    """The checks on the latest result (for the worker's fix text and the lead's review text)."""
    r = _latest_result(turns)
    return [] if r < 0 else [t for t in turns[r + 1:] if t.kind == "check"]


def result_version(turns: list[Turn]) -> int:
    """Which version of the current task's result is the latest (1 for the first)."""
    v = 0
    for t in reversed(turns):
        if t.kind == "task" or (t.kind == "review" and t.sections.get("Verdict") == "accept"):
            break
        if t.kind == "result":
            v += 1
    return v


def open_steps(debate: Debate, turns: list[Turn], now: float | None = None) -> list[Step]:
    """Every step open right now: several checkers can work on one result at once."""
    if debate.mode == "tasks" and debate.status == "in_review":
        n = task_count(turns, debate)
        return [Step("check", k, n, "checker") for k in pending_checkers(debate, turns)]
    st = next_step(debate, turns, now=now)
    return [st] if st else []


def current_task_text(turns: list[Turn]) -> str:
    """The task the latest result answers: the first task, or the next one an accepting review assigned."""
    from board.turnfmt import TASK_SECTIONS, text_of

    for t in reversed(turns):
        if t.kind == "task":
            return t.content.strip()
        if t.kind == "review" and t.sections.get("Verdict") == "accept" and t.sections.get("Task"):
            return text_of(t.sections, TASK_SECTIONS)
    return ""
