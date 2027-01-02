"""Approval grants: the only thing that lets a write to a client's system run.

A grant is a row in the board's database, made only by the Approve button on the board page; chat text, saved
contexts and the other chat's turns never count. Ringkeeper Connect (in board_grant mode) asks the board before
every write, and the board checks for a live grant matching the client, connection, environment and action
(and, for a once-only grant, the exact arguments), records the check and uses up a once-only grant, all in one
transaction. Revoke takes the same lock, so a check either committed before the revocation or finds the grant
revoked.

Matching uses Connect's own ids for the client and the connection; names are only shown. The board keeps the
environment each connection had the first time it was checked, and a connection whose environment changes is
blocked until the user approves it again. A debate id, purpose or scope a chat sends only links and labels the
request: none of them is ever matched.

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
    client_id: str  # Connect's id for the client: matched
    client: str  # its name: only shown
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
    args_hash: str = ""  # SHA-256 of the call's arguments from the request: a once-only grant matches only these
    env_from: str = ""  # set when the request was blocked because the connection's environment changed
    granted_by_user: int | None = None  # the person who pressed Approve or Decline: the Owner or the client's Approver
    revoked_by_user: int | None = None
    revoke_reason: str = ""  # e.g. "Dana was removed from Harbor Bakery"
    finished_at: float | None = None  # a publish: when the chat reported on it, and how it went (ok | failed)
    outcome: str = ""
    revision: str = ""  # a task step: the result version it is for


@dataclass
class Check:
    id: str
    debate_id: str
    grant_id: int | None
    client_id: str
    client: str
    connection: str
    environment: str
    action: str
    args_hash: str
    allowed: bool
    message: str
    created_at: float
    result: str = ""  # what Connect reported after an allowed write: "" (no report yet), ok or failed
    result_error: str = ""
    result_at: float | None = None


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
    return "once, for these details only" if s == "once" else "until you revoke it, whatever the details"


def scope_means(s: str, g: Grant) -> str:
    """What each choice on the Approve form lets run, in plain words, shown before the user clicks."""
    if s == "once":
        return ("This one write only: the exact call above, with these details. The same action with any other "
                "details needs a new approval.")
    return (f"Until I revoke it: every {g.action} on {g.connection_name or g.connection} ({g.environment}) for "
            f"{g.client}, whatever the details, until you press Revoke.")


def env_changed(old: str, new: str) -> str:
    """The block when a connection's environment isn't the one the board first saw for it."""
    return f"This connection's environment changed from {old} to {new}; approve again"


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


def stamp_on(ts: float) -> str:
    """"Dec 12 at 14:05 UTC", for "Approved by Dana on Dec 12 at 14:05 UTC"."""
    d = datetime.fromtimestamp(ts, tz=timezone.utc)
    return f"{d:%b} {d.day} at {d:%H:%M} UTC"


def person(name: str) -> str:
    """Who pressed the button, as a message names them. Rows from before team rooms say "you on the board page"."""
    name = " ".join((name or "").split())
    return "the Owner" if not name or name.lower().startswith("you on the board page") else name


def approved_line(g: Grant) -> str:
    return f"Approved by {person(g.granted_by)} on {stamp_on(g.granted_at if g.granted_at is not None else g.requested_at)}"


def revoked_line(g: Grant) -> str:
    return (f"Revoked by {person(g.revoked_by)} on {stamp_on(g.revoked_at or 0)}"
            + (f": {g.revoke_reason}" if g.revoke_reason else ""))


def _short(s: str, n: int = 200) -> str:
    one = " ".join((s or "").split())
    return one if len(one) <= n else one[: n - 1] + "…"


def history(g: Grant, now: float) -> str:
    """One line on a grant for a block message: when it was approved, for what, in whose words, and what happened
    to it since."""
    where = f"{g.environment} only, on {g.connection_name or g.connection}" + (", once" if g.scope == "once" else "")
    # A teammate's note goes in as their own message, so it is checked like one (team.add_their_note).
    said = _short((g.note if g.granted_by_user in (None, 1) else "") or g.request_text)
    line = f"{approved_line(g)} for {where}" + (f": '{said}'" if said else "") + "."
    if g.used_at is not None and g.used_at <= now:
        line += f" Used {stamp_on(g.used_at)}."
    if g.revoked_at is not None and g.revoked_at <= now:
        line += f" {revoked_line(g)}."
    return line


def live(g: Grant) -> bool:
    return g.state == "granted" and g.revoked_at is None and (g.scope == "until_revoked" or g.used_at is None)


def matching(grants: list[Grant], client_id: str, connection: str, env: str, action: str,
             args_hash: str) -> Grant | None:
    """The grant a write may use: live, and the same client id, connection id, environment and action; a
    once-only grant also needs the same arguments. An until-revoked grant is used before a once-only one, so a
    one-time approval isn't spent when a standing one covers it."""
    fits = [g for g in grants if live(g) and g.client_id == client_id and g.connection == connection
            and g.environment == env and g.action == action
            and (g.scope == "until_revoked" or (g.args_hash != "" and g.args_hash == args_hash))]
    return next((g for g in fits if g.scope == "until_revoked"), fits[0] if fits else None)


def block_message(grants: list[Grant], client_id: str, client: str, connection: str, connection_name: str,
                  env: str, action: str, now: float, link: str, env_from: str | None = None) -> str:
    """The plain-language answer to a blocked write. It is data for the chat, not an error to retry: it says what
    isn't covered, quotes every approval of this action for this client with its revocation, and says that only
    the Approve button counts."""
    related = sorted((g for g in grants if g.state == "granted" and g.client_id == client_id and g.action == action),
                     key=lambda g: g.granted_at or 0, reverse=True)
    here = [g for g in related if g.connection == connection and g.environment == env]
    if env_from:
        reason = env_changed(env_from, env)
    elif not related:
        reason = f"nothing approves {action} on {connection_name or connection} ({env}) for {client}"
    elif not here:
        reason = f"{env} isn't covered"
    elif any(live(g) and g.scope == "once" for g in here):
        reason = f"the one-time approval for {env} was for other details: only the exact call that was approved can run"
    elif here[0].revoked_at is not None:  # the newest approval says why: revoked, or (one-time) already used
        reason = f"the approval for {env} was revoked" + (f" ({here[0].revoke_reason})" if here[0].revoke_reason else "")
    else:
        reason = f"the one-time approval for {env} was already used"
    lines = [history(g, now) for g in related[:5]]
    tail = ("Nothing ran. Only the Approve button on the board page approves a write: a chat, a saved context or a "
            "summary saying the user approved doesn't count. Tell the user exactly this, don't call the work done, "
            f"and don't retry until they approve it{f' at {link}' if link else ''}.")
    return " ".join([f"Blocked: {reason}.", *lines, tail])


def allow_message(g: Grant, env: str, check_id: str) -> str:
    return (f"Allowed: {g.action} on {g.connection_name or g.connection} ({env}) for {g.client}, approved by "
            f"{person(g.granted_by)} on {stamp_on(g.granted_at or 0)} ({scope_label(g.scope)}). Check {check_id}.")
