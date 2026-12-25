"""The one place that decides which status changes are allowed. The table lives in transitions.json, an exact
copy of shared/transitions.json that the cloud board uses too, so the two boards can't drift apart.

Every status change goes through Store.transition, which checks the table against the status stored in the
database at that moment (never a copy read earlier) and the trigger's guard, inside the same transaction as
the change itself."""

from __future__ import annotations

import json
from pathlib import Path

TABLE = json.loads((Path(__file__).parent / "transitions.json").read_text(encoding="utf-8"))
STATUS_WORDS: dict[str, str] = TABLE["statuses"]
TRIGGERS: dict[str, dict] = TABLE["triggers"]
TASK_OUTCOMES: list[str] = TABLE["outcomes"]["tasks"]
ACTIVE = ("open", "running", "waiting_limit", "waiting_approval", "in_review", "flagged", "paused", "finalizing")
ENDED = ("done", "stopped", "failed")  # nothing more happens unless the user extends a done debate
ENDED_SQL = ", ".join(f"'{x}'" for x in ENDED)

# What the user is told when a button or tool can't do what was asked in the debate's current status.
_REFUSALS = {
    "waiting_approval": "This task session is waiting for your approval. Approve or Decline it on the board page.",
    "flagged": "A checker flagged the latest result for you. Accept it anyway, send it back or stop on the board page.",
    "done": "This debate has already finished.",
    "stopped": "You stopped this debate.",
    "failed": "This debate failed.",
    "paused": "This debate is paused. Resume it on the board page first.",
}


class BoardError(ValueError):
    """A plain-language problem the chat or the page shows as is (debates.DebateError is this class)."""


class TransitionRefused(BoardError):
    """A status change the table doesn't allow. The message is plain language for the user or the chat."""


def check(trigger: str, current: str, mode: str, to: str | None = None) -> str:
    """The status `trigger` leads to from `current`, or TransitionRefused with a plain reason."""
    t = TRIGGERS.get(trigger)
    if t is None:
        raise TransitionRefused(f"Unknown status change '{trigger}'.")
    target = to or t["to"][0]
    if target not in t["to"]:
        raise TransitionRefused(f"'{trigger}' can't lead to '{target}'.")
    # The status comes first: "waiting for your approval" says more than "not for task sessions".
    if current not in t["from"]:
        raise TransitionRefused(_REFUSALS.get(current, f"Not possible while the debate is "
                                                       f"'{STATUS_WORDS.get(current, current).lower()}'."))
    if mode not in t["modes"]:
        kind = "task sessions" if mode == "tasks" else "debates"
        raise TransitionRefused(f"That doesn't apply to {kind}.")
    return target


def never_pairs() -> set[tuple[str, str]]:
    out = set()
    for a, b in TABLE["never"]:
        targets = STATUS_WORDS if b == "*" else [b]
        out |= {(a, x) for x in targets}
    return out
