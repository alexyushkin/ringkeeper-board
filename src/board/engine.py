"""The debate state machine. Pure functions over the stored turns: given what has happened so far,
what is the next step? No I/O here, so the rules are easy to test."""

from __future__ import annotations

from dataclasses import dataclass

from board.models import USER_KEY, Debate, Turn, opposite, partner_of
from board.revision import content_of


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


def _boundary(t: Turn) -> bool:
    return t.kind in ("task", "review")


def _latest_result(turns: list[Turn]) -> int:
    """Index of the latest result in the current task, or -1."""
    for i in range(len(turns) - 1, -1, -1):
        if turns[i].stale:
            continue
        if turns[i].kind == "result":
            return i
        if _boundary(turns[i]):
            return -1
    return -1


def _chain_to(turns: list[Turn], r: int) -> list[int]:
    """The versions checked one after another up to the result at r: back to the task or the lead's review before it."""
    out = [r]
    for i in range(r - 1, -1, -1):
        if turns[i].stale:
            continue
        if turns[i].kind == "result":
            out.insert(0, i)
        elif _boundary(turns[i]):
            break
    return out


def _checks_on(turns: list[Turn], r: int) -> list[Turn]:
    """The checks that count for the result at r: after it and before the next result, on its revision."""
    rev = turns[r].revision
    out = []
    for t in turns[r + 1:]:
        if t.stale:
            continue
        if t.kind == "result" or _boundary(t):
            break
        if t.kind == "check" and (not rev or not t.revision or t.revision == rev):
            out.append(t)
    return out


def _newest_by_author(checks: list[Turn]) -> dict[str, Turn]:
    """Each author's newest check (the newest counts; earlier ones stay on record)."""
    out: dict[str, Turn] = {}
    for t in checks:
        out.pop(t.author, None)
        out[t.author] = t
    return out


def _same_content(a: Turn, b: Turn) -> bool:
    return bool(a.revision and b.revision and content_of(a.revision) == content_of(b.revision))


@dataclass(frozen=True)
class CheckerState:
    """Where one checker stands on a result version:
    - checked: it posted a verdict on this exact version (its newest counts);
    - identical: the version has the same text and files as the one before, so its pass there carries over;
    - kept: "Must see every version" is off, it passed the version before, and that one went back for other
      checkers' fixes (not the user's), so its pass is kept;
    - none: it still has to check this version.
    `from_rev` is the version the pass was given on."""

    key: str
    verdict: str  # "" | pass | fix | flag
    how: str  # checked | identical | kept | none
    from_rev: str = ""
    turn: Turn | None = None


def checker_states(debate: Debate, turns: list[Turn], r: int | None = None) -> list[CheckerState]:
    """The one place that decides whose verdict counts for which version (see CheckerState)."""
    r = _latest_result(turns) if r is None else r
    checkers = list(debate.checkers or [])
    if not checkers or r < 0:
        return []
    prev: dict[str, CheckerState] | None = None
    prev_idx = -1
    states: list[CheckerState] = []
    for i in _chain_to(turns, r):
        own = _newest_by_author(_checks_on(turns, i))
        user_asked_before = prev_idx >= 0 and any(t.author == USER_KEY for t in _checks_on(turns, prev_idx))
        identical = prev_idx >= 0 and _same_content(turns[prev_idx], turns[i])
        states = []
        for key, every in checkers:
            t = own.get(key)
            if t is not None:
                states.append(CheckerState(key, t.sections.get("Verdict", ""), "checked", turns[i].revision, t))
                continue
            before = prev.get(key) if prev else None
            if before is not None and before.verdict == "pass":
                if identical:
                    states.append(CheckerState(key, "pass", "identical", before.from_rev))
                    continue
                if not every and not user_asked_before:
                    states.append(CheckerState(key, "pass", "kept", before.from_rev))
                    continue
            states.append(CheckerState(key, "", "none"))
        prev = {s.key: s for s in states}
        prev_idx = i
    return states


def required_checkers(debate: Debate, turns: list[Turn], r: int | None = None) -> list[str]:
    """Which checkers must check the result at index r: every checker whose pass doesn't carry over to it."""
    return [s.key for s in checker_states(debate, turns, r) if s.how in ("checked", "none")]


def review_state(debate: Debate, turns: list[Turn]) -> str:
    """Where the checks of the latest result stand: none | pending | passed | fix | flag | override."""
    r = _latest_result(turns)
    if r < 0:
        return "none"
    by_user = next((t for t in reversed(_checks_on(turns, r)) if t.author == USER_KEY), None)
    if by_user is not None:
        return "override" if by_user.sections.get("Verdict") == "pass" else "fix"
    states = checker_states(debate, turns, r)
    if not states:
        return "none"
    counted = [s for s in states if s.how == "checked"]
    if any(s.verdict == "flag" for s in counted):
        return "flag"
    if any(s.how == "none" for s in states):
        return "pending"
    return "fix" if any(s.verdict == "fix" for s in counted) else "passed"


def pending_checkers(debate: Debate, turns: list[Turn]) -> list[str]:
    """The checkers still to answer on the latest result."""
    return [s.key for s in checker_states(debate, turns) if s.how == "none"]


def fix_rounds(turns: list[Turn]) -> int:
    """How many times the current task's result went back to the worker because of checkers (or the user's Send back)."""
    results: list[int] = []
    for i in range(len(turns) - 1, -1, -1):
        t = turns[i]
        if t.stale:
            continue
        if t.kind == "task" or _is_accept(t):
            break
        if t.kind == "result":
            results.insert(0, i)
    n = 0
    for p, i in zip(results, results[1:]):
        if any(_boundary(t) for t in turns[p + 1:i] if not t.stale):
            continue  # the lead sent it back, not a checker
        if any(c.sections.get("Verdict") in ("fix", "flag") for c in _newest_by_author(_checks_on(turns, p)).values()):
            n += 1
    return n


def latest_checks(turns: list[Turn]) -> list[Turn]:
    """The checks that count on the latest result, each author's newest (for the worker's fix text and the lead's
    review text)."""
    r = _latest_result(turns)
    return [] if r < 0 else sorted(_newest_by_author(_checks_on(turns, r)).values(), key=lambda t: t.id or 0)


def result_version(turns: list[Turn]) -> int:
    """Which version of the current task's result is the latest (1 for the first; 0 before any)."""
    v = 0
    for t in reversed(turns):
        if t.stale:
            continue
        if t.kind == "task" or _is_accept(t):
            break
        if t.kind == "result":
            v += 1
    return v


def current_result(turns: list[Turn]) -> Turn | None:
    """The latest result of the current task (the version being checked or reviewed), if any."""
    r = _latest_result(turns)
    return None if r < 0 else turns[r]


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
