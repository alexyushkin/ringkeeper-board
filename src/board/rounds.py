"""Rounds: when every task is finished, the lead tests the real product and gives out what failed as the next round's
tasks. The session ends when nothing fails. After the last round the user allowed, the board asks them: one more round,
or finish. Only the user changes the number, on the board page. Pure functions with no storage.

A test is a post of the lead like any other, and each task knows its round, so where a session stands is worked out from
those. Sessions opened before this change have no number of rounds and end with their last task, as before.

The cloud board has the same rules in cloud/src/rounds.ts. Change both together."""

from __future__ import annotations

import re
from dataclasses import dataclass

from board.models import Turn
from board.several import Plan, PlanFor, Task, cut, is_open, parse_plan
from board.turnfmt import FormatError, Parsed, bullets, split_sections

ROUNDS_DEFAULT = 3
ROUNDS_MOST = 10


@dataclass
class Test:
    """What the lead found when it tested a round."""

    __test__ = False  # not a test class, whatever pytest makes of the name

    turn_id: int
    round: int
    tested: str
    failed: list[str]
    not_tested: list[str]


@dataclass
class Phase:
    """work: tasks go on (or the first are to be given out). test: the lead tests the round. more: the user allowed
    another round after a failed test, and the lead gives out its tasks. ask: the user decides, one more round or finish.
    passed: nothing failed, so the session is over."""

    step: str
    round: int


def last_test(turns: list[Turn]) -> Test | None:
    t = next((x for x in reversed(turns) if x.kind == "test"), None)
    return Test(t.id or 0, t.round, t.sections.get("Tested", ""), t.open_issues, _items(t.sections.get("Not tested", ""))) \
        if t is not None else None


def round_of(every: list[Task]) -> int:
    return max([1, *(t.round for t in every)])


def can_test(every: list[Task]) -> bool:
    """Whether something came out that can be tested: a session whose every task was given up just ends."""
    return any(t.outcome in ("accepted", "not_done") for t in every)


def most_tasks(every: list[Task], round_: int, per_round: int, cap: int) -> int:
    """The most tasks there may be by the end of a round: so many a round, and never more than a session can have."""
    return min(cap, sum(t.round < round_ for t in every) + per_round)


def phase(every: list[Task], test: Test | None, rounds: int, cap: int) -> Phase:
    now = round_of(every)
    if not every or any(is_open(t) for t in every):
        return Phase("work", now)
    if test is None or test.round < now:
        return Phase("test", now)
    if not test.failed:
        return Phase("passed", now)
    return Phase("more" if now < rounds and len(every) < cap else "ask", now)


def things(n: int) -> str:
    return "1 thing" if n == 1 else f"{n} things"


# --- what the lead writes ----------------------------------------------------------------------------

_TEST_SECTIONS = ["Tested", "Failed", "Not tested"]
# Only a plain "none" counts as nothing: "nothing loads" and "none of the links work" are failures.
_NOTHING = re.compile(r"^[\W_]*$|^[\W_]*(?:none|n/a|nothing|no failures?|nothing failed)\s*(?:$|[,.;:()–—-])", re.I)

TEST_FORMAT = """\
## Tested
- (what you tried on the real product, and what you saw)

## Failed
- (what doesn't work or is missing, one line each; only "none" when everything works)

## Not tested
- (what you couldn't try, and why; only "none" when you tried it all)
"""


def _items(text: str) -> list[str]:
    """The points of a section: its bullets, or its lines when it has none."""
    found = bullets(text) or [re.sub(r"^\s*[-*+]\s*", "", x).strip() for x in text.splitlines()]
    return [x for x in found if not _NOTHING.search(x)]


def is_test(text: str) -> bool:
    """Whether the lead's post is a test of a round."""
    s = split_sections(text, ["Tested", "Failed", "Verdict"])
    return "Tested" in s and "Failed" in s and "Verdict" not in s


def parse_test(text: str, f: PlanFor, last: bool) -> tuple[Parsed, Plan]:
    """Reads a test and the tasks for what failed. `last`: the user allows no further round, so it gives out none."""
    head, rest = cut(text)
    sections = split_sections(head, _TEST_SECTIONS)
    problems: list[str] = []
    plan = Plan()
    failed = _items(sections.get("Failed", ""))
    if not _items(sections.get("Tested", "")):
        problems.append("the section 'Tested' is missing or empty: say what you tried on the real product and what you saw")
    if not sections.get("Failed", "").strip():
        problems.append("the section 'Failed' is missing or empty: list what failed, or write only \"none\"")
    elif not failed and rest:
        problems.append("nothing failed, so there is nothing to give out. If something is still missing for the goal, "
                        "name it under 'Failed'")
    elif failed and last and rest:
        problems.append("this was the last round the user allowed, so give out no tasks: post only the test, and the "
                        "board asks the user about one more round")
    elif failed and not last:
        if not rest:
            problems.append("something failed, so give out at least one task for it under 'Task': that starts the next "
                            "round. If nothing failed, write only \"none\" under 'Failed'")
        else:
            try:
                plan = parse_plan(rest, f)
                if not plan.tasks:
                    problems.append("give out at least one task for what failed")
            except FormatError as e:
                problems += e.problems
    if problems:
        raise FormatError(problems)
    return Parsed(sections=sections, open_issues=failed), plan
