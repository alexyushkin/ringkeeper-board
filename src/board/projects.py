"""Projects: what an agent may do by itself, what waits for the user, and what never happens. Three lists of actions,
changed only by the Owner on the project page.

An action is one exact command, typed on the user's own computer, or something a person or a chat does by hand (such as
publishing on a website), named on the page. The board only sorts commands into lists: it never makes one up, so someone
who gets into the board can't make the computer run anything new.

An approval of an action is a grant with its exact command, commit and result version. It is used once, within a day, by
the runner: a program in the user's own account that the agent can't reach. Text never approves anything, whoever wrote
it. `why_not` is the one check that decides whether an approval may be used; the page, the runner's question and the
moment of use all call it.

The rules only; what the board does with them is in project_board.py. The cloud board has the same rules in
cloud/src/projects.ts. Change both together."""

from __future__ import annotations

import re
from dataclasses import dataclass

LISTS = ("ahead", "ask", "never")
LIST_WORDS = {"ahead": "Goes ahead by itself", "ask": "Waits for my approval", "never": "Never"}

# Where an action happens: a command in the agent's own account, a command the runner runs, or by hand.
PLACES = ("agent", "runner", "hand")
PLACE_WORDS = {"agent": "a command in the agent's own account", "runner": "a command the runner runs in your account",
               "hand": "done by hand"}

# How an approved action ended. "unknown": it was started, and nobody can say whether it finished.
OUTCOMES = ("ok", "failed", "unknown", "not_run")

APPROVAL_LASTS = 24 * 3600  # an unused approval ends after this long
RUN_LOST = 2 * 3600  # a command that was started and never reported back is called "not sure it finished"
MAX_ACTIONS = 40
COMMAND_LIMIT = 300


def lists_for(place: str) -> tuple[str, ...]:
    """The lists an action can be in. A runner command never goes ahead by itself: it runs with the user's sign-ins."""
    return ("ask", "never") if place == "runner" else LISTS


@dataclass
class Project:
    id: int
    name: str
    client_id: int | None
    created_at: float


@dataclass
class Action:
    id: int
    project_id: int
    name: str
    place: str
    command: str  # the exact command; "" for something done by hand
    list: str
    changed_by: str
    changed_at: float
    removed_at: float | None = None  # when the computer stopped offering it


@dataclass
class ActionGrant:
    """An approval of one action (a row in grants with a project)."""

    id: int
    debate_id: str
    project_id: int
    action_id: int
    action: str
    place: str
    command: str
    commit: str
    revision: str
    seat: str
    state: str  # pending | granted | declined
    source: str
    requested_at: float
    granted_at: float | None
    granted_by: str
    note: str
    expires_at: float | None
    used_at: float | None  # when it was used: a command, the moment before it ran
    finished_at: float | None
    outcome: str
    revoked_at: float | None
    revoked_by: str
    revoke_reason: str


@dataclass
class Now:
    """How things stand now for an approval. revision: the session's current result version; action: the action as it
    stands now; waiting: whether the session waits for approvals; paused: whether the user paused it."""

    action: Action | None
    revision: str
    waiting: bool
    at: float
    paused: bool = False


def _one_line(s: str) -> str:
    return " ".join(s.split())


def action_name(raw) -> str:
    """An action's name: short, plain and the same however it is typed, so a result can ask for it."""
    name = _one_line(str("" if raw is None else raw)).lower()
    return name if re.fullmatch(r"[a-z0-9][a-z0-9 _.-]{0,59}", name) and " at commit " not in f" {name} " else ""


def offered(raw, place: str) -> list[tuple[str, str]] | None:
    """What a program on the user's computer offers, cleaned up, as (name, command). A command in the agent's account
    is named by itself. None when it can't be read, so a broken call changes nothing."""
    if not isinstance(raw, list) or len(raw) > MAX_ACTIONS:
        return None
    out: dict[str, str] = {}
    for x in raw:
        o = {"name": x, "command": x} if place == "agent" else x
        if not isinstance(o, dict) or not isinstance(o.get("command"), str):
            return None
        command = _one_line(o["command"])
        name = command if place == "agent" else action_name(o.get("name"))
        if not name or not command or len(command) > COMMAND_LIMIT or name in out:
            return None
        out[name] = command
    return list(out.items())


@dataclass
class Ask:
    name: str
    commit: str


def parse_ask(line: str) -> Ask | None:
    """One line under "Needs approval" in a project session: an action's name, and for a command "at commit <40
    characters>"."""
    m = re.fullmatch(r"(.+?)(?:\s+at commit\s+([0-9a-f]{40}))?\.?", re.sub(r"[`*]", "", _one_line(line)).strip(),
                     re.I | re.A)
    name = action_name(m[1]) if m else ""
    return Ask(name, (m[2] or "").lower()) if name else None


def ask_line(a: Ask) -> str:
    return f"{a.name} at commit {a.commit}" if a.commit else a.name


def check_asks(lines: list[str], actions: list[Action]) -> tuple[list[str], list[str]]:
    """Checks what a result asks for against the project's lists. Returns the asks, tidied, and what is wrong."""
    live = [a for a in actions if a.removed_at is None and a.place != "agent"]
    can = [f'"{a.name}"' for a in live if a.list == "ask"]
    only = f"Only these can be asked for: {', '.join(can)}." if can else "Nothing in this project can be asked for yet."
    asks: list[str] = []
    problems: list[str] = []
    for line in lines:
        ask = parse_ask(line)
        action = next((a for a in live if ask and a.name == ask.name), None)
        if ask is None or action is None:
            problems.append(f'"{_one_line(line)[:100]}" isn\'t an action of this project. {only} Write just its name on '
                            "the line; anything else you need goes under Blockers")
        elif action.list == "never":
            problems.append(f'"{action.name}" is on the user\'s Never list, so it can\'t be asked for')
        elif action.list == "ahead":
            problems.append(f'"{action.name}" goes ahead without an approval: do it, and leave it out of "Needs approval"')
        elif action.place == "runner" and not ask.commit:
            problems.append(f'"{action.name}" needs the exact commit: write "{action.name} at commit <all 40 characters>"')
        else:
            tidy = ask_line(Ask(ask.name, ask.commit if action.place == "runner" else ""))
            if tidy not in asks:
                asks.append(tidy)
    return asks, problems


def why_not(g: ActionGrant, now: Now) -> str:
    """Why an approval can't be used right now, in plain words, or "" when it can."""
    if g.state == "pending":
        return "It waits for your approval"
    if g.state == "declined":
        return "It was declined"
    if g.revoked_at is not None:
        return g.revoke_reason or "It was taken back"
    if g.used_at is not None:
        return "It was already used"
    why = changed(g, now)
    if why:
        return why
    if g.expires_at is not None and now.at >= g.expires_at:
        return "It wasn't used within 24 hours"
    return "" if now.waiting else "The session is paused" if now.paused else "The session isn't waiting for it"


def changed(g: ActionGrant, now: Now) -> str:
    """What changed since it was asked for: the action, its list, its command or the result. "" when nothing did."""
    a = now.action
    if a is None or a.removed_at is not None:
        return "The action isn't set up any more"
    if a.command != g.command or a.place != g.place:
        return "Its command changed since it was asked for"
    if a.list != "ask":
        return f'The action was moved to "{LIST_WORDS[a.list]}"'
    if not g.revision or g.revision != now.revision:
        return "The result changed since it was asked for"
    return ""


def unsettled(g: ActionGrant) -> bool:
    """Whether the session still waits for this one: the user's decision, or the computer."""
    return g.state == "pending" or (g.state == "granted" and g.revoked_at is None and g.place == "runner"
                                    and g.finished_at is None)


def outcome_words(g: ActionGrant) -> str:
    """How it went, for the page, the agent and the log."""
    if g.state == "pending":
        return "waiting for the user"
    if g.state == "declined":
        return "declined"
    if g.outcome == "ok":
        return "reported as done" if g.place == "hand" else "ran and finished without an error"
    if g.outcome == "failed":
        return "ran and failed"
    if g.outcome == "unknown":
        return ("was started, and nobody can say whether it finished. It won't be run again by itself; the user has to "
                "look")
    if g.outcome == "not_run":
        return "didn't run"
    if g.revoked_at is not None:
        return "ended before it was used"
    if g.used_at is not None:
        return "running now"
    return ("approved, to be done once by hand" if g.place == "hand"
            else "approved, waiting for the runner on the user's computer")
