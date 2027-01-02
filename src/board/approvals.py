"""The board's side of approval grants: Ringkeeper Connect's check before a write, the user's Approve, Decline
and Revoke, and the pending rows a task session waits on. The rules themselves are in grants.py (and
cloud/src/grants.ts for the cloud board)."""

from __future__ import annotations

import hashlib
import re
import secrets

from board.grants import (Check, Grant, allow_message, block_message, env_changed, env_label, env_mismatch, env_of,
                          matching, scope_of)
from board.models import Debate, Turn
from board.notify import status_text
from board.publish import by_lead, lead_name, only_publishes
from board.several import is_started
from board.store import OWNER_ID, Store
from board.threads import Thread, approval_of, move, say, threads, turn_of


class ApprovalError(ValueError):
    """Something the user or Connect asked for that can't be done, in plain words."""


def _one_line(s: str) -> str:
    return " ".join(str(s or "").split())


# --- the check key ---------------------------------------------------------------------------------


def _hash(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def new_check_key(store: Store) -> str:
    """The key Ringkeeper Connect sends with every check. Only its hash is kept; a new one replaces the old."""
    key = "rkb_" + secrets.token_hex(24)
    store.set_check_key(_hash(key))
    return key


def user_for_key(store: Store, key: str) -> int | None:
    return store.user_for_check_key(_hash(key)) if key.startswith("rkb_") else None


# --- waiting rows --------------------------------------------------------------------------------------


def ask_for_steps(store: Store, debate_id: str, result: Turn, c) -> None:
    """Pending rows for the steps a result asks the user about, once the lead accepted it."""
    d = store.get_debate(debate_id, c=c)
    if d is not None and d.project_id is not None:
        from board.project_board import ask_for_actions

        ask_for_actions(store, d, result, c)
        return
    for ask in result.open_issues:
        store.add_grant(c=c, debate_id=debate_id, action=ask, state="pending", source=f"turn:{result.id}",
                        request_text=ask, revision=result.revision)


# --- publishing without the user (publish.py) -------------------------------------------------------------


def lead_publishes(d: Debate) -> bool:
    """Whether the user lets the lead approve publishing here. In a project its three lists decide instead."""
    return bool(d.settings.lead_publishes and d.settings.per_task) and d.project_id is None


def publish_failed(store: Store, d: Debate, c=None) -> bool:
    """Whether a publish the lead approved didn't work, and the user hasn't approved anything here since."""
    steps = [g for g in store.grants(d.id, c=c) if not g.connection and g.state == "granted"]
    failed = max((g.finished_at or 0 for g in steps if by_lead(g) and g.outcome == "failed"), default=None)
    return failed is not None and not any(not by_lead(g) and (g.granted_at or 0) >= failed for g in steps)


def who_decides(store: Store, th: Thread, c=None) -> str:
    """Who decides on what the result under review asks for, in a session where the lead may approve publishing: "lead";
    "user" when it asks for more than publishing; "program" when the worker program would have to publish, which it never
    does; "failed" when the last publish didn't work; "" when it asks for nothing or the user never let the lead decide."""
    last = th.turns[-1] if th.turns else None
    result = next((t for t in reversed(th.turns) if t.kind == "result"), None)
    if not lead_publishes(th.d) or result is None or last.kind not in ("result", "check") or not result.open_issues:
        return ""
    if not only_publishes(result.open_issues):
        return "user"
    seat = store.seats(th.d.id, c=c).get(result.author)
    if seat is None or seat.kind == "worker":
        return "program"
    return "failed" if publish_failed(store, th.d, c) else "lead"


NEW_SESSIONS = "lead_publishes"  # the Owner's choice for new task sessions, on the Settings page


def new_sessions_publish(store: Store) -> bool:
    """Whether new task sessions start with the lead approving publishing. Only the Owner has this choice."""
    return store.owner_id == OWNER_ID and store.meta_value(NEW_SESSIONS) == "1"


def steps_shown(store: Store, grants: list[Grant]) -> list[dict]:
    """Approvals of task steps for the Approvals page: each with its session's title ("" for a deleted one) and whether
    it still waits. One whose task or session ended first waits for nobody."""
    sessions: dict[str, tuple[str, set[str]]] = {}
    for g in grants:
        if g.debate_id not in sessions:
            d, waits = store.get_debate(g.debate_id), set()
            if d is not None and any(x.state == "pending" and x.debate_id == d.id for x in grants):
                waits = {f"turn:{a.turn_id}" for th in threads(store, d) if (a := approval_of(th)) is not None}
            sessions[g.debate_id] = (d.title if d is not None else "", waits)
    return [{"g": g, "title": sessions[g.debate_id][0],
             "waits": g.state == "pending" and g.source in sessions[g.debate_id][1]} for g in grants]


def approve_as_lead(store: Store, th: Thread, result: Turn, c) -> None:
    """The lead approves this one version. The record names the lead, and never the user."""
    ask_for_steps(store, th.d.id, result, c)
    store.decide_steps(th.d.id, result.id, True, "", len(th.turns), c=c, by=None, by_name=lead_name(th.d.name(th.d.origin)))


def to_publish(store: Store, th: Thread, c=None) -> list[Grant]:
    """What the lead approved and the worker hasn't reported on yet: the last result's publish."""
    if not th.turns or th.turns[-1].kind != "review" or th.d.decision is None:
        return []
    source = f"turn:{th.d.decision.result_turn_id}"
    return [g for g in store.grants(th.d.id, c=c) if g.source == source and by_lead(g) and g.finished_at is None]


def published(store: Store, grants: list[Grant], ok: bool, c) -> None:
    now = store.clock()
    for g in grants:
        store.update_grant(g.id, c=c, used_at=now, finished_at=now, outcome="ok" if ok else "failed")


def waits_for(store: Store, th: Thread, c) -> tuple[list, list]:
    """What a line of work waits for: the user's decisions, and (in a project) approved actions the runner hasn't
    finished. Its own steps, and blocked client writes when it is the only one going: Ringkeeper Connect names the
    session, not the seat, so with several tasks going a blocked write holds up none of them."""
    from board.project_board import of_debate
    from board.projects import unsettled

    def mine(source: str) -> bool:
        return th.task is None or any(t.id == turn_of(source) for t in th.turns)

    alone = th.task is None or sum(is_started(t) for t in store.tasks_of(th.d.id, c=c)) < 2
    return ([g for g in store.grants(th.d.id, c=c) if g.state == "pending" and (alone if g.connection else mine(g.source))],
            [g for g in of_debate(store, th.d.id, c) if unsettled(g) and mine(g.source)])


# Decisions wait too while a session is paused: an approval would start work again.
PAUSED_FIRST = "This session is paused. Resume it, then decide."


def wait_reason_for(store: Store, th: Thread, c) -> str:
    pending, running = waits_for(store, th, c)
    if not pending:
        return ("Approved. Waiting for the runner on your computer: " + "; ".join(g.action for g in running))[:430]
    parts = [f"{g.action} on {g.connection_name or g.connection} ({g.environment})" if g.connection else g.action
             for g in pending]
    return ("Waiting for your approval: " + "; ".join(parts))[:430]


def after_decision(store: Store, debate_id: str, approved: bool, c) -> None:
    """Once nothing is left to decide for a task (or a session with one line of work), it goes back to work."""
    d = store.get_debate(debate_id, c=c) if debate_id else None
    if d is None or d.mode != "tasks":
        return
    for th in threads(store, d, c=c):
        if th.state != "waiting_approval":
            continue
        pending, running = waits_for(store, th, c)
        if pending or running:
            say(store, th, wait_reason_for(store, th, c), c)
        else:
            move(store, th, "approved" if approved else "declined", c)


# --- Ringkeeper Connect's check ------------------------------------------------------------------------


def check_write(store: Store, public_url: str, req: dict) -> tuple[dict, dict | None]:
    """Connect asks before a write. In one transaction: find a live grant for this client id, connection id,
    environment and action (a once-only grant also needs the same arguments); record the check; use up a once-only
    grant. A connection whose environment isn't the one the board first saw for it is blocked whatever the grants
    say. With no grant, nothing may run: the request waits for the user on the board page (a task session goes to
    waiting_approval) and the answer quotes every approval of this action for the client and its revocation. The
    answer is data for the chat, never an error. The debate id only links the request.

    Returns the answer and, for a blocked write that isn't part of a session, the phone message to send (a
    session's message goes through its outbox)."""
    req = req if isinstance(req, dict) else {}
    conn = req.get("connection") if isinstance(req.get("connection"), dict) else {}
    cl = req.get("client") if isinstance(req.get("client"), dict) else {}
    client_id = str(cl.get("id") or "").strip()
    connection = str(conn.get("id") or "").strip()
    action = str(req.get("action") or "").strip()
    args_hash = str(req.get("args_hash") or "").strip().lower()
    if not client_id or not connection or not action:
        raise ApprovalError("A check needs client.id, connection.id, action and args_hash.")
    if len(client_id) > 200 or len(connection) > 200 or len(action) > 200:
        raise ApprovalError("client.id, connection.id and action must each be under 200 characters.")
    if not re.fullmatch(r"[0-9a-f]{64}", args_hash):
        raise ApprovalError("args_hash must be the SHA-256 of the call's arguments as canonical JSON, in 64 hex "
                            "characters.")
    env = env_of(conn.get("env"))
    if env is None:
        raise ApprovalError("connection.env must be production, staging or dev, or left out (it then counts as "
                            "production).")
    client = _one_line(cl.get("name"))[:200] or client_id
    name = _one_line(conn.get("name"))[:200] or connection
    debate_id = str(req.get("debate_id") or "").strip()
    message_out: dict | None = None
    with store.tx() as c:
        now = store.clock()  # read inside the transaction, so a check and a revocation are always ordered
        d = store.get_debate(debate_id, c=c) if debate_id else None
        if d is not None and d.client_id is not None:
            store.learn_connect_id(d.client_id, client_id, c=c)  # shown on the Team page; never gives access
        pinned = store.connection_env(client_id, connection, c=c)
        if pinned is None:
            store.pin_connection_env(client_id, connection, env, now, c=c)
        env_from = pinned if pinned is not None and pinned != env else None
        everything = store.grants(writes=True, c=c)
        g = None if env_from else matching(everything, client_id, connection, env, action, args_hash)
        check_id = "chk_" + secrets.token_hex(8)
        if g is not None:
            if g.scope == "once":
                store.update_grant(g.id, c=c, used_at=now)
            message = allow_message(g, env, check_id)
        else:
            w = _Write(client_id, client, connection, name, env, action, env_from)
            link, message_out = _ask_for_write(store, public_url, d, w, args_hash, req, now, c)
            message = block_message(everything, client_id, client, connection, name, env, action, now, link, env_from)
        store.add_check(Check(id=check_id, debate_id=d.id if d else "", grant_id=g.id if g else None,
                              client_id=client_id, client=client, connection=connection, environment=env,
                              action=action, args_hash=args_hash, allowed=g is not None, message=message,
                              created_at=now), c=c)
    return ({"allowed": g is not None, "check_id": check_id, "grant_id": g.id if g else None, "environment": env,
             "message": message}, message_out)


class _Write:
    def __init__(self, client_id: str, client: str, connection: str, name: str, env: str, action: str,
                 env_from: str | None):
        self.client_id, self.client, self.connection, self.name = client_id, client, connection, name
        self.env, self.action, self.env_from = env, action, env_from


def _ask_for_write(store: Store, public_url: str, d: Debate | None, w: _Write, args_hash: str, req: dict,
                   now: float, c) -> tuple[str, dict | None]:
    """A blocked write waits for the user: one pending row per debate, client, connection, environment, action and
    environment change, and for a request that asks for one write only, per set of arguments too."""
    link = f"{public_url}/d/{d.id}" if d else f"{public_url}/approvals"
    debate_id = d.id if d else ""
    if any(g.state == "pending" and g.debate_id == debate_id and g.client_id == w.client_id
           and g.connection == w.connection and g.environment == w.env and g.action == w.action
           and g.env_from == (w.env_from or "") and (g.scope == "until_revoked" or g.args_hash == args_hash)
           for g in store.grants(writes=True, c=c)):
        return link, None
    purpose = _one_line(req.get("purpose"))[:1000]
    details = _one_line(req.get("arguments_summary"))[:1000]
    text = "\n".join(x for x in (purpose, details and f"Details: {details}") if x) or w.action
    gid = store.add_grant(c=c, debate_id=debate_id, client_id=w.client_id, client=w.client, connection=w.connection,
                          connection_name=w.name, environment=w.env, action=w.action, scope=scope_of(req.get("scope")),
                          state="pending", source="check", request_text=text, requested_at=now, args_hash=args_hash,
                          env_from=w.env_from or "")
    # Title, status and the board link only: what the chat said stays on the board page.
    subject = f"Approval needed: {d.title}" if d else "Approval needed: a write outside any session"
    body = status_text("a write is waiting for approval", "Approve or decline on the board page.")
    going = ([th for th in threads(store, d, c=c) if th.task is None or is_started(th.task)]
             if d is not None and d.mode == "tasks" else [])
    if len(going) == 1 and going[0].d.status == "running":
        move(store, going[0], "needs_approval", c, wait_reason_for(store, going[0], c))
    elif len(going) == 1 and going[0].d.status == "waiting_approval":
        say(store, going[0], wait_reason_for(store, going[0], c), c)
    if d is None:
        return link, {"subject": subject, "body": body, "link": link}
    store.enqueue(d.id, f"write:{gid}", subject, body, link=link, urgent=True, c=c)
    from board.team import notify_approval

    notify_approval(store, public_url, d, f"write:{gid}", c)
    return link, None


def report_result(store: Store, check_id: str, ran, error) -> str:
    """Connect's report, after a write the board allowed, of whether it ran: shown on the Approvals page. Only an
    allowed check takes one, and only the first report counts. It never changes what is approved. Returns
    recorded, unknown (no such check), not_allowed or already."""
    if ran not in ("ok", "failed"):
        raise ApprovalError('ran must be "ok" or "failed".')
    with store.tx() as c:
        row = store.check_row(str(check_id), c=c)
        if row is None:
            return "unknown"
        if not row["allowed"]:
            return "not_allowed"
        if row["result"]:
            return "already"
        store.set_check_result(str(check_id), ran, _one_line(error)[:300] if ran == "failed" else "", c=c)
    return "recorded"


# --- the user's decisions on the board page -----------------------------------------------------------


def decide_write(store: Store, grant_id: int, approve: bool, scope: str = "once", note: str = "",
                 by: int = OWNER_ID) -> None:
    """Approve or Decline on one blocked write, by the Owner or the client's Approver (the web page checks who).
    Approve can keep or narrow the scope the request asked for, never widen it, and stays off when the request
    names another environment than the connection's. In a project it is one action, and only the Owner decides."""
    from board.project_board import action_grants, decide_action
    from board.team import TeamError

    if action_grants(store, "id = ?", (grant_id,)):
        decide_action(store, by, grant_id, approve, note)
        return
    with store.tx() as c:
        g = store.grant(grant_id, c=c)
        d = store.get_debate(g.debate_id, c=c) if g is not None and g.debate_id else None
        if by != OWNER_ID and d is not None and d.project_id is not None:
            raise TeamError("In a project only the Owner approves.")
        if g is None or g.state != "pending" or not g.connection:
            raise ApprovalError("That request isn't waiting for your approval any more.")
        chosen = scope_of(scope)
        if approve:
            why = env_mismatch(g)
            if why:
                raise ApprovalError(why)
            if g.scope == "once" and chosen == "until_revoked":
                raise ApprovalError("This request asked for one write only, so it can only be approved once.")
        now = store.clock()
        store.update_grant(g.id, c=c, state="granted" if approve else "declined",
                           scope=chosen if approve else g.scope, granted_by=store.display_name(by, c=c),
                           granted_by_user=by, granted_at=now, note=_one_line(note)[:1000])
        # Approving a write blocked because the connection's environment changed accepts the new environment.
        if approve and g.env_from:
            store.pin_connection_env(g.client_id, g.connection, g.environment, now, c=c)
        if by != OWNER_ID and g.debate_id and note.strip():
            from board.team import add_their_note

            add_their_note(store, g.debate_id, by, f"Note with the decision to {'approve' if approve else 'decline'} "
                           f"{g.action} on {g.connection_name or g.connection}: {note.strip()}", c=c)
        after_decision(store, g.debate_id, approve, c)


def revoke(store: Store, grant_id: int, by: int = OWNER_ID) -> None:
    """Revoke takes effect for every write that hasn't been checked yet, queued or waiting included."""
    from board.project_board import action_grants, revoke_action

    with store.tx() as c:
        action = next(iter(action_grants(store, "id = ?", (grant_id,), c)), None)
        if action is not None:
            revoke_action(store, action, by, c)
            return
        g = store.grant(grant_id, c=c)
        if g is None or g.state != "granted" or not g.connection:
            raise ApprovalError("There is no such approval.")
        if g.revoked_at is None:
            store.update_grant(g.id, c=c, revoked_at=store.clock(), revoked_by=store.display_name(by, c=c),
                               revoked_by_user=by)


def write_note(store: Store, d: Debate, turns: list[Turn]) -> str:
    """What the user decided on this session's blocked writes since the worker's last post."""
    since = next((t.finished_at for t in reversed(turns) if t.author != d.origin), 0)
    decided = [g for g in store.grants(d.id) if g.connection and g.state != "pending" and (g.granted_at or 0) >= since]
    if not decided:
        return ""

    def line(g: Grant) -> str:
        out = (f"- {'APPROVED' if g.state == 'granted' else 'DECLINED'}: {g.action} on "
               f"{g.connection_name or g.connection} ({g.environment}) for {g.client}")
        if g.state == "granted":
            out += ", once, with those exact details only" if g.scope == "once" else ", until the user revokes it"
        return out + (f". The user's note: {g.note}" if g.note and g.granted_by_user in (None, OWNER_ID) else "")

    return ("The user decided on writes the board had blocked (the board checks again when each one runs; it may have "
            "been revoked since):\n" + "\n".join(line(g) for g in decided)
            + "\nDon't retry a declined write; list it under Blockers.")


__all__ = ["ApprovalError", "new_check_key", "user_for_key", "ask_for_steps", "after_decision", "check_write",
           "decide_write", "revoke", "write_note", "wait_reason_for", "report_result"]
