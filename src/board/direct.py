"""Who can direct a seat: whose messages the board hands to it. The cloud board's cloud/src/direct.ts has the same rules,
and shared/direct_cases.json holds the cases both must agree on. The board checks this itself, before a message reaches
a seat, and goes by who sent it, never by what it says. Directing is never approval."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

OWNER = 1  # the Owner's user id (store.OWNER_ID)
MODES = ("everyone", "approvers", "owner", "custom")


@dataclass
class Direct:
    """A seat's setting. `people` are user ids, for custom only."""

    mode: str = "everyone"
    people: list[int] = field(default_factory=list)


def can_direct(user_id: int, role: str | None, seat: Direct) -> bool:
    """The rule. `role` is the person's role on this session's client right now (None: not on its team any more). The
    Owner directs every seat; a Viewer, or someone who left the team, directs none."""
    if user_id == OWNER:
        return True
    if role not in ("Commenter", "Approver"):
        return False
    if seat.mode == "everyone":
        return True
    if seat.mode == "approvers":
        return role == "Approver"
    return seat.mode == "custom" and user_id in seat.people


def default_direct(mode: str) -> Direct:
    """What a new seat starts with. Seats from before this setting existed are "everyone" (the column's default)."""
    return Direct("approvers" if mode == "tasks" else "everyone")


def is_stricter(new: Direct, now: Direct, team: list[dict]) -> bool:
    """Whether `new` only narrows `now`: everyone it allows is already allowed. Besides the team as it is, this asks
    about a Commenter and an Approver nobody has invited yet, so an empty team doesn't make every change look strict."""
    every = [*team, {"user_id": -1, "role": "Commenter"}, {"user_id": -2, "role": "Approver"}]
    return all(not can_direct(w["user_id"], w["role"], new) or can_direct(w["user_id"], w["role"], now) for w in every)


def to_direct(mode, people) -> Direct:
    """Stored settings, read safely: anything unknown is the strictest one."""
    ids: list[int] = []
    try:
        got = json.loads(str(people or "[]"))
        if isinstance(got, list):
            ids = [n for n in got if isinstance(n, int) and not isinstance(n, bool) and n > OWNER]
    except ValueError:
        pass  # unreadable: nobody picked
    m = str(mode) if str(mode) in MODES else "owner"
    if m == "custom":
        return Direct("custom", ids) if ids else Direct("owner")
    return Direct(m)


def _listed(names: list[str]) -> str:
    return "".join(names) if len(names) < 2 else f"{', '.join(names[:-1])} and {names[-1]}"


def direct_words(seat: Direct, owner: str, picked: list[str] | None = None) -> str:
    """The setting in words: "Everyone in the session", "Alexey and Approvers", "Only Alexey, Dana and Erin"."""
    if seat.mode == "everyone":
        return "Everyone in the session"
    if seat.mode == "approvers":
        return f"{owner} and Approvers"
    return f"Only {_listed([owner, *((picked or []) if seat.mode == 'custom' else [])])}"


def held_words(label: str, seat: Direct, owner: str, picked: list[str], allowed_now: bool) -> str:
    """Why a message wasn't sent to a seat, for the people reading the session."""
    head = f"Not sent to {label}."
    if allowed_now:
        return f'{head} It was held before the setting changed, so it still needs "Send it on".'
    if seat.mode == "everyone":
        return f"{head} Only people who can comment on this client's sessions can direct this seat."
    who = direct_words(seat, owner, picked)
    return f"{head} {who if who.startswith('Only ') else f'Only {who}'} can direct this seat."


def handles(name: str) -> set[str]:
    """What @name matches for a person: their first name, or their whole name without spaces."""
    words = re.findall(r"[A-Za-z0-9]+", (name or "").lower())
    return {words[0], "".join(words)} if words else set()


def _plain(s: str) -> str:
    return " ".join(re.sub(r"[“”\"'‘’.!]", "", s.lower()).split())


def parse_direct(text: str, owner: str, team: list[dict]) -> tuple[Direct | None, str]:
    """The setting a chat asks for in words: "only me", "me and approvers", "everyone", or people's names. Returns the
    setting, or None and what's wrong."""
    t = re.sub(r"\bthe approvers\b", "approvers", re.sub(r"\bthe owner\b", "me", _plain(text)))
    own = _plain(owner)
    if t in ("everyone", "everyone in the session", "anyone", "everybody"):
        return Direct("everyone"), ""
    if not t:
        return None, "Say who can direct the seat."
    parts = [p.strip() for p in re.split(r"\s*(?:,|&|\band\b)\s*", re.sub(r" only$", "", re.sub(r"^only ", "", t)))]
    parts = [p for p in parts if p and p not in ("me", own)]
    if not parts:
        return Direct("owner"), ""
    if len(parts) == 1 and parts[0] in ("approvers", "approver"):
        return Direct("approvers"), ""
    people: list[int] = []
    for p in parts:
        hits = [m for m in team if m["role"] in ("Commenter", "Approver")
                and (_plain(m["name"]) == p or p.replace(" ", "") in handles(m["name"]))]
        if len(hits) != 1:
            return None, (f'Several people match "{p}". Use the full name.' if hits else
                          f'No Commenter or Approver of this client is named "{p}". Say "only me", "me and approvers", '
                          "\"everyone\", or people's names.")
        if hits[0]["user_id"] not in people:
            people.append(hits[0]["user_id"])
    return Direct("custom", people), ""


# --- tags: which seat a message is for ------------------------------------------------------------------------

_APPS = {"claude": "claude", "gpt": "gpt", "chatgpt": "gpt", "grok": "grok"}
_ALL = ("bots", "both", "all", "everyone")
_TAG = re.compile(r"(?<![A-Za-z0-9_@])@([A-Za-z][A-Za-z0-9_.-]{0,40})")


def _squash(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower())


def _seats_tagged(tag: str, seats: list[tuple[str, str]], strict: bool) -> list[str]:
    """What a tag matches among the seats: the name without spaces ("claudecode"), the app's own seat (claude, gpt,
    grok), or one word only one seat's name has ("code")."""
    t = _squash(tag)
    app = _APPS.get(t)
    if app and any(k == app for k, _ in seats):
        return [app]
    whole = [k for k, label in seats if _squash(label) == t or k == t]
    if whole or strict:
        return whole
    return [k for k, label in seats if t in re.findall(r"[a-z0-9]+", label.lower())]


def read_tags(text: str, people: list[dict], seats: list[tuple[str, str]]) -> tuple[str, list[int], str]:
    """Where a message goes: one seat's key or "both" (every seat), who it mentions, and what's wrong with its tags."""
    to: list[str] = []
    mentions: list[int] = []
    every = False

    def short(label: str) -> str:
        return "@" + re.sub(r"[^A-Za-z0-9]", "", label or "")

    def bad(why: str) -> tuple[str, list[int], str]:
        valid = f"Seats here: {', '.join(short(label) for _, label in seats)}, or @bots for all of them."
        if people:
            valid += f" People: {', '.join(x for x in (short(p['name']) for p in people) if x != '@')}."
        return "both", [], f"{why} {valid} Your comment wasn't posted."

    for found in _TAG.findall(text or ""):
        raw = found.rstrip(".-")
        if raw.lower() in _ALL:
            every = True
            continue
        exact = _seats_tagged(raw, seats, True)
        if len(exact) == 1:
            if exact[0] not in to:
                to.append(exact[0])
            continue
        hits = [p["user_id"] for p in people if raw.lower() in handles(p["name"])]
        if len(hits) == 1:
            if hits[0] not in mentions:
                mentions.append(hits[0])
            continue
        if len(hits) > 1:
            return bad(f"Several people match @{raw}. Use the full name without spaces.")
        some = exact or _seats_tagged(raw, seats, False)
        if len(some) != 1:
            return bad(f"Several seats match @{raw}." if some else f"Nobody here is called @{raw}.")
        if some[0] not in to:
            to.append(some[0])
    if every or not to or len(to) == len(seats):
        return "both", mentions, ""
    if len(to) > 1:
        return bad("A comment goes to one seat or to all of them.")
    return to[0], mentions, ""


__all__ = ["Direct", "can_direct", "default_direct", "is_stricter", "to_direct", "direct_words", "held_words", "handles",
           "parse_direct", "read_tags"]
