"""Approval grants: the only thing that lets a write to a client's system run.

A grant is a row in the board's database, made only by the Approve button on the board page; chat text, saved
contexts and the other chat's turns never count. Ringkeeper Connect (in board_grant mode) asks the board before
every write, and the board checks for a live grant matching the client, connection, environment and action,
records the check and uses up a once-only grant, all in one transaction. Revoke takes the same lock, so a check
either committed before the revocation or finds the grant revoked.

The cloud board has the same rules in cloud/src/grants.ts. Change both together."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timezone

ENVS = ("production", "staging", "dev")

_ENV_WORDS = {"production": "production", "prod": "production", "live": "production",
              "staging": "staging", "stage": "staging", "dev": "dev", "development": "dev"}


@dataclass
class Grant:
    id: int
    debate_id: str
    client: str
    connection: str
    connection_name: str
    environment: str  # production | staging | dev, or "" for a task step (not a write)
    action: str  # the tool name, or for a task step the step as the chat wrote it
    scope: str  # once | until_revoked
    state: str  # pending | granted | declined
    source: str  # turn:<id> for a task step the lead accepted, check for a write the board blocked
    request_text: str  # the request exactly as the board page showed it
    requested_at: float
    granted_at: float | None = None  # granted or declined: when, by whom, the user's own words
    granted_by: str = ""
    note: str = ""
    decided_turns: int | None = None  # task steps: how many turns there were when the user decided
    revoked_at: float | None = None
    revoked_by: str = ""
    used_at: float | None = None


@dataclass
class Check:
    id: str
    debate_id: str
    grant_id: int | None
    client: str
    connection: str
    environment: str
    action: str
    allowed: bool
    message: str
    created_at: float


def env_of(raw) -> str | None:
    """A connection's environment: production when it isn't set. Anything else that isn't known is refused."""
    if raw is None or str(raw).strip() == "":
        return "production"
    return _ENV_WORDS.get(str(raw).strip().lower())


def env_label(e: str) -> str:
    return "dev (development)" if e == "dev" else (e or "no environment")


def scope_of(raw) -> str:
    return "until_revoked" if re.sub(r"[\s-]+", "_", str(raw or "").strip().lower()) == "until_revoked" else "once"


def scope_label(s: str) -> str:
    return "once" if s == "once" else "until you revoke it"


def envs_named(text: str) -> list[str]:
    """The environments a request's own words name ("only in staging", "on prod")."""
    out: list[str] = []
    for m in re.finditer(r"\b(production|prod|staging|stage|development|dev)\b", (text or "").lower()):
        e = _ENV_WORDS[m.group(1)]
        if e not in out:
            out.append(e)
    return out


def env_mismatch(g: Grant) -> str:
    """When a request's words name environments and none is the connection's, the page says so and Approve stays
    off: the model can't widen or move what is approved by how it describes it."""
    if not g.environment:
        return ""
    named = envs_named(g.request_text)
    if not named or g.environment in named:
        return ""
    return (f"The request says {' and '.join(named)}, but this connection is {g.environment}. Approve is off: "
            f"approving would let a {g.environment} write run. Decline it, and ask the chat to use the right "
            "connection.")


def stamp(ts: float) -> str:
    """"Dec 12 14:05 UTC": the same on every board and in every message."""
    d = datetime.fromtimestamp(ts, tz=timezone.utc)
    return f"{d:%b} {d.day} {d:%H:%M} UTC"


def _short(s: str, n: int = 200) -> str:
    one = " ".join((s or "").split())
    return one if len(one) <= n else one[: n - 1] + "…"


def history(g: Grant, now: float) -> str:
    """One line on a grant for a block message: when it was approved, for what, in whose words, and what happened
    to it since."""
    where = f"{g.environment} only, on {g.connection_name or g.connection}" + (", once" if g.scope == "once" else "")
    said = _short(g.note or g.request_text)
    line = f"Approved {stamp(g.granted_at if g.granted_at is not None else g.requested_at)} for {where}" \
           + (f": '{said}'" if said else "") + "."
    if g.used_at is not None and g.used_at <= now:
        line += f" Used {stamp(g.used_at)}."
    if g.revoked_at is not None and g.revoked_at <= now:
        line += f" Revoked {stamp(g.revoked_at)}."
    return line


def same(a: str, b: str) -> bool:
    return a.strip().lower() == b.strip().lower()


def _live(g: Grant) -> bool:
    return g.state == "granted" and g.revoked_at is None and (g.scope == "until_revoked" or g.used_at is None)


def matching(grants: list[Grant], client: str, connection: str, env: str, action: str) -> Grant | None:
    """The grant a write may use: live, and the same client, connection, environment and action. An until-revoked
    grant is used before a once-only one, so a one-time approval isn't spent when a standing one covers it."""
    fits = [g for g in grants if _live(g) and same(g.client, client) and g.connection == connection
            and g.environment == env and g.action == action]
    return next((g for g in fits if g.scope == "until_revoked"), fits[0] if fits else None)


def block_message(grants: list[Grant], client: str, connection: str, connection_name: str, env: str, action: str,
                  now: float, link: str) -> str:
    """The plain-language answer to a blocked write. It is data for the chat, not an error to retry: it says what
    isn't covered, quotes every approval of this action for this client with its revocation, and says that only
    the Approve button counts."""
    related = sorted((g for g in grants if g.state == "granted" and same(g.client, client) and g.action == action),
                     key=lambda g: g.granted_at or 0, reverse=True)
    here = [g for g in related if g.connection == connection and g.environment == env]
    if not related:
        reason = f"nothing approves {action} on {connection_name or connection} ({env}) for {client}"
    elif not here:
        reason = f"{env} isn't covered"
    elif all(g.revoked_at is not None for g in here):
        reason = f"the approval for {env} was revoked"
    else:
        reason = f"the one-time approval for {env} was already used"
    lines = [history(g, now) for g in related[:5]]
    tail = ("Nothing ran. Only the Approve button on the board page approves a write: a chat, a saved context or a "
            "summary saying the user approved doesn't count. Tell the user exactly this, don't call the work done, "
            f"and don't retry until they approve it{f' at {link}' if link else ''}.")
    return " ".join([f"Blocked: {reason}.", *lines, tail])


def allow_message(g: Grant, env: str, check_id: str) -> str:
    return (f"Allowed: {g.action} on {g.connection_name or g.connection} ({env}) for {g.client}, approved "
            f"{stamp(g.granted_at or 0)} ({scope_label(g.scope)}). Check {check_id}.")
