"""Team rooms: the Owner brings teammates into a client's debates and task sessions on the board page.

- The Owner is the board's own account (signed in with the board password). Only the Owner invites people,
  changes roles and removes people.
- Roles are per client: Viewer (reads), Commenter (reads and comments), Approver (also approves and revokes that
  client's writes and task steps).
- A person sees only the clients they were invited to. Everything else is "not found", never "forbidden", so a
  teammate can't even tell that another client's session exists.
- Access comes only from memberships on the board's own client id. Ringkeeper Connect's client id, which the board
  learns from write checks, is shown on the Team page and never gives anyone access.
- Teammates use the web page only. The chat tools stay the Owner's.
- A comment is input for the models, never approval: only the Approve button, pressed by the Owner or that client's
  Approver, makes a grant.

The cloud board has the same rules in cloud/src/team.ts. Change both together."""

from __future__ import annotations

import hashlib
import re
import secrets
from dataclasses import dataclass

from board.direct import Direct, can_direct, held_words, read_tags
from board.models import Comment, Debate
from board.store import OWNER_ID, Store, client_key

ROLES = ("Viewer", "Commenter", "Approver")
OWNER = "Owner"
INVITE_TTL = 7 * 24 * 3600
SIGN_IN_TTL = 15 * 60
NOTIFY_CHOICES = ("all", "mentions", "none")
COMMENT_LIMIT = 4000

# What each role may do on the board page. The server checks this on every request; the page only hides buttons.
CAN = {
    "read": {OWNER, "Viewer", "Commenter", "Approver"},
    "comment": {OWNER, "Commenter", "Approver"},
    "approve": {OWNER, "Approver"},
    "control": {OWNER},  # pause, resume, stop, finalize, extend, delete a saved context, the check key
}

COMMENT_HINT = ("Tag a seat by its name to send it to that one, like @claude, @gpt or @code for Claude Code. @bots or no "
                "tag means every seat. @name tells a teammate. Each seat only gets messages from people who can direct "
                "it. A comment is never an approval.")


class NotFound(LookupError):
    """Nothing here for this person: it doesn't exist, or it belongs to a client they weren't invited to."""


class TeamError(ValueError):
    """Something the Owner or a teammate asked for that can't be done, in plain words."""


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def is_owner(user_id: int | None) -> bool:
    """The board's Owner: the only one who manages teams."""
    return user_id == OWNER_ID


def is_teammate(store: Store, user_id: int | None) -> bool:
    """Someone who came in through an invite (still on a team or not). Everyone else signed in is an account of
    their own (the Owner, or an account on a board that hosts several) and sees their own rows as before."""
    return user_id is not None and user_id != OWNER_ID and bool(store.memberships(user_id=user_id, active=False))


def is_account(store: Store, user_id: int | None) -> bool:
    return user_id is not None and not is_teammate(store, user_id)


# --- the one access check --------------------------------------------------------------------------


@dataclass
class Access:
    user_id: int
    role: str  # Owner | Viewer | Commenter | Approver
    client_id: int | None
    store: Store  # scoped to the owner of what was opened, so the usual methods work on it

    def can(self, what: str) -> bool:
        return self.role in CAN[what]

    def need(self, what: str) -> None:
        """Refuse what this role can't do. A role that may read gets a plain refusal; it can see the page anyway."""
        if not self.can(what):
            raise TeamError({
                "comment": f"As a {self.role} you can read this session but not comment on it. Ask the Owner for "
                           "the Commenter role.",
                "approve": f"Only the Owner or this client's Approver can approve or revoke. You are a {self.role}.",
                "control": "Only the Owner can do that.",
            }[what])


def role_for(store: Store, user_id: int, owner_id: int, client_id: int | None, c=None) -> str | None:
    """The only rule for who may see what: the owner of a row sees it; anyone else needs an active membership on its
    board client. Rows with no client are the Owner's only."""
    if user_id == owner_id:
        return OWNER
    if client_id is None:
        return None
    role = store.role_of(user_id, client_id, c=c)
    return role if role in ROLES else None


def debate_access(store: Store, user_id: int | None, debate_id: str) -> Access:
    """Who may open this debate or task session, and as what. Raises NotFound for everyone else."""
    if user_id is None:
        raise NotFound("not signed in")
    found = store.debate_owner(str(debate_id))
    if found is None:
        raise NotFound(f"There is no debate {debate_id}.")
    owner_id, client_id = found
    role = role_for(store, user_id, owner_id, client_id)
    if role is None:
        raise NotFound(f"There is no debate {debate_id}.")
    return Access(user_id, role, client_id, store.scoped(owner_id))


def context_access(store: Store, user_id: int | None, context_id: int) -> Access:
    found = store.context_owner(context_id) if user_id is not None else None
    if found is None:
        raise NotFound("There is no such saved context.")
    owner_id, client_id = found
    role = role_for(store, user_id, owner_id, client_id)
    if role is None:
        raise NotFound("There is no such saved context.")
    return Access(user_id, role, client_id, store.scoped(owner_id))


def grant_access(store: Store, user_id: int | None, grant_id: int) -> Access:
    """An approval is reached through its session's client. One with no session (a write a chat tried outside a
    debate) is the Owner's only, whatever client id Ringkeeper Connect sent with it."""
    found = store.grant_owner(grant_id) if user_id is not None else None
    if found is None:
        raise NotFound("There is no such approval.")
    owner_id, debate_id = found
    if user_id == owner_id:
        return Access(user_id, OWNER, None, store.scoped(owner_id))
    if not debate_id:
        raise NotFound("There is no such approval.")
    a = debate_access(store, user_id, debate_id)
    if a.store.owner_id != owner_id:
        raise NotFound("There is no such approval.")
    return a


def my_clients(store: Store, user_id: int, c=None) -> list[dict]:
    """The clients a teammate was invited to, with their role there."""
    return [{"id": m["client_id"], "name": m["client_name"], "role": m["role"]}
            for m in store.memberships(user_id=user_id, c=c) if m["role"] in ROLES]


def visible_debates(store: Store, user_id: int) -> list[Debate]:
    """Their own debates (an account's), and those of the clients they were invited to."""
    own = store.scoped(user_id).list_debates()
    seen = {d.id for d in own}
    shared = [d for d in store.debates_for_clients([c["id"] for c in my_clients(store, user_id)]) if d.id not in seen]
    return sorted(own + shared, key=lambda d: d.created_at, reverse=True)


def visible_contexts(store: Store, user_id: int):
    own = store.scoped(user_id).list_contexts()
    seen = {c.id for c in own}
    shared = [c for c in store.contexts_for_clients([c["id"] for c in my_clients(store, user_id)]) if c.id not in seen]
    return sorted(own + shared, key=lambda c: c.updated_at, reverse=True)


def approver_clients(store: Store, user_id: int) -> list[int]:
    return [c["id"] for c in my_clients(store, user_id) if c["role"] == "Approver"]


# --- signing in --------------------------------------------------------------------------------------


def session_ok(store: Store, user_id: int | None, issued_at: float | None) -> bool:
    """A web session is good while its person still exists, and (for a teammate) was made after they were last
    signed out (removal signs them out) and they still belong to some client."""
    if user_id is None:
        return False
    if not is_teammate(store, user_id):
        return True
    u = store.user(user_id)
    if u is None or issued_at is None:
        return False
    if u["signed_out_at"] is not None and issued_at <= u["signed_out_at"]:
        return False
    return bool(my_clients(store, user_id))


def _new_link(store: Store, kind: str, email: str, client_id: int | None, role: str, by: int, ttl: float) -> str:
    token = secrets.token_urlsafe(32)
    store.add_invite(hash_token(token), kind, email, client_id, role, by, ttl)
    return token


def check_email(email: str) -> str:
    email = (email or "").strip().lower()
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email) or len(email) > 200:
        raise TeamError("That doesn't look like an email address. Check it and try again.")
    return email


def invite(store: Store, by: int, client_id: int, email: str, name: str, role: str) -> str:
    """The Owner invites a person to one client with one role. Returns the one-time link's token (valid 7 days)."""
    if not is_owner(by):
        raise TeamError("Only the Owner can invite people.")
    if role not in ROLES:
        raise TeamError("Pick a role: Viewer, Commenter or Approver.")
    if store.client(client_id) is None:
        raise NotFound("There is no such client.")
    email = check_email(email)
    name = " ".join((name or "").split())[:80]
    if not name:
        raise TeamError("Give the person's name, so comments show who wrote them.")
    found = store.user_by_email(email)
    if found and found["id"] == OWNER_ID:
        raise TeamError("That is your own email. You are already the Owner of every client.")
    store.ensure_user(email, name)
    return _new_link(store, "invite", email, client_id, role, by, INVITE_TTL)


def sign_in_link(store: Store, email: str) -> tuple[str, dict] | None:
    """A one-time sign-in link (15 minutes) for a teammate who is still on a team. None for anyone else, so the
    page can say the same thing either way."""
    try:
        email = check_email(email)
    except TeamError:
        return None
    u = store.user_by_email(email)
    if u is None or u["id"] == OWNER_ID or not my_clients(store, u["id"]):
        return None
    return _new_link(store, "sign_in", email, None, "", u["id"], SIGN_IN_TTL), u


def sign_in_for(store: Store, by: int, client_id: int, user_id: int) -> tuple[str, dict]:
    """The Owner makes a sign-in link for a teammate, to copy and send when the board has no email."""
    if not is_owner(by):
        raise TeamError("Only the Owner can make sign-in links.")
    if store.role_of(user_id, client_id) is None:
        raise NotFound("That person isn't on this client's team.")
    u = store.user(user_id)
    return _new_link(store, "sign_in", u["email"], None, "", user_id, SIGN_IN_TTL), u


def use_link(store: Store, token: str, kind: str) -> int:
    """Use an invite or sign-in link: once, before it expires. Returns the person's user id."""
    h = hash_token(token or "")
    row = store.invite(h)
    if row is None or row["kind"] != kind:
        raise TeamError("This link isn't valid. Ask the Owner for a new one.")
    if row["used_at"] is not None:
        raise TeamError("This link was already used. Each link works once. Ask the Owner for a new one, or get a "
                        "sign-in link on the sign-in page.")
    if row["expires_at"] <= store.clock():
        raise TeamError("This link has expired. Ask the Owner for a new one, or get a sign-in link on the sign-in "
                        "page.")
    with store.tx() as c:
        row = store.use_invite(h, c=c)
        if row is None:
            raise TeamError("This link was already used. Each link works once. Ask the Owner for a new one.")
        u = store.user_by_email(row["email"], c=c)
        if u is None:
            raise TeamError("This link isn't valid any more. Ask the Owner for a new one.")
        if kind == "invite":
            if store.client(row["client_id"], c=c) is None:
                raise TeamError("The client this link was for is gone. Ask the Owner for a new link.")
            store.add_membership(u["id"], row["client_id"], row["role"], row["invited_by"] or OWNER_ID, c=c)
        elif not my_clients(store, u["id"], c=c):
            raise TeamError("You aren't on any client's team any more. Ask the Owner to invite you again.")
        store.update_user(u["id"], c=c, last_seen_at=store.clock())
    return u["id"]


def link_info(store: Store, token: str) -> dict | None:
    """What a link is for, to show before it's used (a mail scanner opening the link mustn't use it up)."""
    row = store.invite(hash_token(token or ""))
    if row is None:
        return None
    c = store.client(row["client_id"]) if row["client_id"] else None
    u = store.user_by_email(row["email"])
    return {"kind": row["kind"], "client": c["name"] if c else "", "role": row["role"],
            "name": (u or {}).get("name", ""), "used": row["used_at"] is not None,
            "expired": row["expires_at"] <= store.clock()}


# --- changing the team ------------------------------------------------------------------------------


def set_role(store: Store, by: int, client_id: int, user_id: int, role: str) -> None:
    if not is_owner(by):
        raise TeamError("Only the Owner can change roles.")
    if role not in ROLES:
        raise TeamError("Pick a role: Viewer, Commenter or Approver.")
    if store.role_of(user_id, client_id) is None:
        raise NotFound("That person isn't on this client's team.")
    was = store.role_of(user_id, client_id)
    with store.tx() as c:
        store.add_membership(user_id, client_id, role, by, c=c)
        if was == "Approver" and role != "Approver":
            _revoke_theirs(store, by, client_id, user_id, f"{store.display_name(user_id, c=c)} is no longer an "
                           f"Approver for {store.client(client_id, c=c)['name']}", c)
        store.hold_for_client(client_id, c=c)


def remove(store: Store, by: int, client_id: int, user_id: int) -> int:
    """Remove a person from a client, at once: their web sessions end, and every until-revoked approval they gave for
    this client is revoked, with the removal quoted as the reason. Returns how many approvals were revoked."""
    if not is_owner(by):
        raise TeamError("Only the Owner can remove people.")
    if user_id == OWNER_ID:
        raise TeamError("The Owner can't be removed.")
    with store.tx() as c:
        cl = store.client(client_id, c=c)
        if cl is None or not store.end_membership(user_id, client_id, by, c=c):
            raise NotFound("That person isn't on this client's team.")
        store.update_user(user_id, c=c, signed_out_at=store.clock())
        reason = f"{store.display_name(user_id, c=c)} was removed from {cl['name']}"
        store.hold_for_client(client_id, c=c)
        return _revoke_theirs(store, by, client_id, user_id, reason, c)


def _revoke_theirs(store: Store, by: int, client_id: int, user_id: int, reason: str, c) -> int:
    """Revoke the until-revoked approvals a person gave in this client's sessions. One-time ones that weren't used
    yet go too: nobody stands behind them any more."""
    n = 0
    for g in store.grants(c=c):
        if g.granted_by_user != user_id or g.state != "granted" or g.revoked_at is not None or not g.debate_id:
            continue
        found = store.debate_owner(g.debate_id, c=c)
        if found is None or found[1] != client_id:
            continue
        if g.scope == "once" and g.used_at is not None:
            continue
        store.update_grant(g.id, c=c, revoked_at=store.clock(), revoked_by=store.display_name(by, c=c),
                           revoked_by_user=by, revoke_reason=reason[:300])
        n += 1
    return n


def rename_client(store: Store, by: int, client_id: int, name: str) -> None:
    if not is_owner(by):
        raise TeamError("Only the Owner can rename a client.")
    name = " ".join((name or "").split())[:120]
    if not client_key(name):
        raise TeamError("Give the client a name.")
    other_id = store.client_for_name(name, create=False)
    if other_id is not None and other_id != client_id:
        raise TeamError("Another client already has that name.")
    with store.tx() as c:
        c.execute("UPDATE clients SET name = ?, key = ? WHERE id = ?", (name, client_key(name), client_id))


def add_client(store: Store, by: int, name: str) -> int:
    if not is_owner(by):
        raise TeamError("Only the Owner can add a client.")
    if not client_key(name):
        raise TeamError("Give the client a name.")
    return store.client_for_name(name)


# --- comments -------------------------------------------------------------------------------------------

def people_on(store: Store, client_id: int | None, owner_id: int = OWNER_ID) -> list[dict]:
    """Everyone a comment on this client's sessions can @mention: the Owner and the client's team."""
    out = [{"user_id": owner_id, "name": store.display_name(owner_id), "role": OWNER}]
    if client_id is not None:
        out += [{"user_id": m["user_id"], "name": m["name"], "role": m["role"]}
                for m in store.memberships(client_id=client_id) if m["user_id"] != owner_id]
    return out


def add_comment(store: Store, a: Access, debate_id: str, text: str) -> Comment:
    """A comment from the board page or the Owner's chat. It never approves, never turns on write tools, never
    changes a connection or environment and never widens a grant: it is only stored and shown to the models as
    input."""
    from board.debates import ENDED, DebateError

    a.need("comment")
    text = (text or "").strip()
    if not text:
        raise DebateError("The comment is empty.")
    if len(text) > COMMENT_LIMIT:
        raise DebateError(f"The comment is too long: keep it under {COMMENT_LIMIT} characters.")
    st = a.store
    d = st.get_debate(debate_id)
    if d is None:
        raise NotFound(f"There is no debate {debate_id}.")
    if d.status in ENDED:
        raise DebateError("This session has ended, so a comment would not be read.")
    people = people_on(store, d.client_id, st.owner_id)
    to, mentions, problem = read_tags(text, people, [(k, x.label) for k, x in st.bot_seats(d.id).items()])
    if problem:
        raise DebateError(problem)
    mentions = [m for m in mentions if m != a.user_id]
    with st.tx() as c:
        cid = st.add_comment(d.id, text, c=c, author_id=a.user_id, author_role=a.role, addressed_to=to,
                             mentions=mentions).id
        # Reading it back is the check at posting: the store holds it for the seats this person can't direct.
        return next(x for x in st.comments(d.id, c=c) if x.id == cid)


def add_their_note(store: Store, debate_id: str, by: int, text: str, c=None, via: str = "", via_seat: str = "") -> None:
    """The words of an Approver's note go in as their own message, so the check on who can direct a seat covers them
    too. It is a record of the decision (answered_turn 0): no seat has to answer it. The decision itself is the
    board's note."""
    found = store.debate_owner(debate_id, c=c)
    role = role_for(store, by, found[0], found[1], c=c) if found else None
    store.add_comment(debate_id, text[:COMMENT_LIMIT], c=c, author_id=by, author_role=role or "", via=via,
                      via_seat=via_seat, answered_turn=0)


def direct_team(store: Store, d: Debate, c=None) -> list[dict]:
    """Who can be picked by name to direct a seat of this session."""
    if d.client_id is None:
        return []
    return [{"user_id": m["user_id"], "name": m["name"] or m["email"] or "", "role": m["role"]}
            for m in store.memberships(client_id=d.client_id, c=c) if m["role"] in ("Commenter", "Approver")]


def picked_names(set_: Direct, crew: list[dict]) -> list[str]:
    return [m["name"] for m in crew if m["user_id"] in set_.people] if set_.mode == "custom" else []


def may_send_on(a: Access, seat) -> bool:
    """The Owner, or an Approver who can direct this seat themselves."""
    return a.role == OWNER or (a.role == "Approver" and can_direct(a.user_id, a.role, seat.direct))


def held_lines(a: Access, d: Debate, comments: list[Comment]) -> dict[int, dict]:
    """For the page: per comment, the seats it wasn't sent to and why (and whether this person can send it on), and the
    seats someone sent it on to."""
    from board.debates import ENDED

    st = a.store
    seats = st.bot_seats(d.id)
    crew, roles, owner = direct_team(st, d), st.client_roles(d.client_id), st.owner_name()
    out = {}
    for c in comments:
        mine = [x for k, x in seats.items() if c.for_side(k)]
        held = [{"key": x.key, "can_send": d.status not in ENDED and may_send_on(a, x),
                 "why": held_words(x.label, x.direct, owner, picked_names(x.direct, crew),
                                   can_direct(c.author_id or 0, roles.get(c.author_id or 0), x.direct))}
                for x in mine if c.is_held(x.key)]
        on = [{"label": x.label, **c.sent_on[x.key]} for x in mine if x.key in c.sent_on]
        if held or on:
            out[c.id] = {"held": held, "sent_on": on, "nowhere": len(held) == len(mine)}
    return out


def side_word(side: str) -> str:
    return {"claude": "Claude", "gpt": "GPT", "grok": "Grok", "both": "both"}.get(side, side)


def comment_label(c: Comment, side: str = "") -> str:
    """[c12] Dana (Commenter, 14:05, to GPT): the line the models and the page show for a comment. For a seat it was sent
    on to: [c12] From Dana, sent on by the Owner (...)."""
    from datetime import datetime

    when = datetime.fromtimestamp(c.created_at).strftime("%H:%M")
    if c.author_id is None:
        return f"[{c.ref}] Note from the board ({when})"
    word = side_word(c.addressed_to)
    to = "to both" if c.addressed_to == "both" else f"to {c.to_name if word == c.addressed_to and c.to_name else word}"
    via = f", via {c.via}" if c.via else ""
    on = c.sent_on.get(side)
    who = f"From {c.author or 'someone'}, sent on by {on['name']}" if on else c.author or "Someone"
    return f"[{c.ref}] {who} ({c.author_role or 'Owner'}{via}, {when}, {to})"


def comment_status(c: Comment, turns_by_id: dict[int, object], name=None) -> str:
    """"waiting", "read by Claude", "answered by GPT": what happened to a comment, for the page."""
    from board.models import key_name

    name = name or key_name
    if c.answered_turn is not None and c.answered_turn in turns_by_id:
        return f"answered by {name(turns_by_id[c.answered_turn].author)}"
    readers = [name(k) for k, v in c.read_by.items() if v is not None]
    if readers:
        return "read by " + " and ".join(readers)
    return "waiting"


# --- email to the team ----------------------------------------------------------------------------------
# Every message says only who, which client and what kind of thing happened, with a link. Never a comment's words,
# a turn, a title or anything else from the session: those stay on the board, behind the sign-in.


def _wants(person: dict, kind: str) -> bool:
    choice = person.get("notify") or "all"
    return choice == "all" or (choice == "mentions" and kind == "mention")


def _email(store: Store, debate_id: str, key: str, user_id: int, subject: str, body: str, link: str, c,
           kind: str) -> None:
    u = store.user(user_id) if c is None else dict(c.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone() or {})
    if not u or not u.get("email") or not _wants(u, kind):
        return
    store.enqueue(debate_id, key, subject, body, link=link, c=c, to_user=user_id, channel="email")


def notify_mention(store: Store, public_url: str, d: Debate, comment: Comment, c=None) -> None:
    client = (store.client(d.client_id, c=c) or {}).get("name", "a client")
    who = store.display_name(comment.author_id, c=c)
    for uid in comment.mentions:
        if role_for(store, uid, store.debate_owner(d.id, c=c)[0], d.client_id, c=c) is None:
            continue
        _email(store, d.id, f"mention:{comment.id}:{uid}", uid, f"{who} mentioned you ({client})",
               f"{who} mentioned you in a comment on a {client} session on Ringkeeper Board. Open it to read the "
               "comment.", f"{public_url}/d/{d.id}", c, "mention")


def notify_approval(store: Store, public_url: str, d: Debate, key: str, c=None) -> None:
    """An approval is waiting: the Owner (by email, when they gave one) and the client's Approvers."""
    client = (store.client(d.client_id, c=c) or {}).get("name", "")
    where = f" for {client}" if client else ""
    people = [OWNER_ID] + ([m["user_id"] for m in store.memberships(client_id=d.client_id, c=c)
                            if m["role"] == "Approver"] if d.client_id is not None else [])
    for uid in dict.fromkeys(people):
        _email(store, d.id, f"{key}:email:{uid}", uid, f"Approval waiting{where}",
               f"A session{where} on Ringkeeper Board is waiting for an approval. Only the Owner or an Approver can "
               "approve it, on the board page.", f"{public_url}/d/{d.id}", c, "approval")


def notify_done(store: Store, public_url: str, d: Debate, key: str, c=None) -> None:
    if d.client_id is None:
        return
    client = (store.client(d.client_id, c=c) or {}).get("name", "a client")
    for m in store.memberships(client_id=d.client_id, c=c):
        _email(store, d.id, f"{key}:email:{m['user_id']}", m["user_id"], f"Session done ({client})",
               f"A {client} session on Ringkeeper Board is done. Open it to read the result.",
               f"{public_url}/d/{d.id}", c, "done")


__all__ = ["ROLES", "OWNER", "CAN", "COMMENT_HINT", "Access", "NotFound", "TeamError", "debate_access",
           "context_access", "grant_access", "invite", "sign_in_link", "use_link", "remove", "set_role",
           "add_comment", "add_their_note", "direct_team", "picked_names", "may_send_on", "held_lines", "comment_label", "comment_status", "visible_debates", "visible_contexts"]
