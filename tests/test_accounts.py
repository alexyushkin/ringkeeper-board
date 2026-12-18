"""Accounts: every user sees and changes only their own debates and saved contexts, through the chat
tools and the web page alike. Rows from before accounts existed belong to the owner."""

import asyncio
import base64
import hashlib
import re
import sqlite3

import httpx2
import pytest
from mcp.server.auth.provider import AccessToken

from board import debates, live, tasks, tools
from board.auth import BoardOAuth, Sessions, user_of
from board.models import SavedContext
from board.store import OWNER_ID, NotYours, Store
from conftest import GOOD_BRIEF
from test_server import board, call, sign_in, text  # noqa: F401  (board is a fixture)

NOT_FOUND = (debates.DebateError, NotYours)


def open_live(env, store, title="Garage queue"):
    tools.open_debate(store, env.settings, title=title, brief=GOOD_BRIEF, documents=None, invite=None, focus="",
                      max_rounds=None, mode="live", client=None, caller_app="gpt", other_chat="",
                      notifier=env.notifier)
    return store.list_debates()[0]


def two_users(env):
    pat = env.store.user_for_email("Pat@Example.com", "Pat")
    sam = env.store.user_for_email("sam@example.com", "Sam")
    return env.store.scoped(pat), env.store.scoped(sam)


def test_a_user_never_sees_another_users_debate(env):
    pat, sam = two_users(env)
    d = open_live(env, pat)
    assert [x.id for x in pat.list_debates()] == [d.id]
    assert sam.list_debates() == [] and sam.get_debate(d.id) is None and sam.live_debates() == []
    for read in (sam.turns, sam.seats, sam.comments, sam.documents, sam.tool_calls):
        with pytest.raises(NotYours):
            read(d.id)
    with pytest.raises(NotYours):
        sam.transition(d.id, "user_stop")
    with pytest.raises(NotYours):
        sam.set_seat(d.id, "claude", last_seen=1)
    assert env.store.get_debate(d.id).status != "done"  # untouched
    for act in (lambda: tools.get_status(sam, env.settings, d.id),
                lambda: tools.add_comment(sam, env.settings, d.id, "stop now"),
                lambda: live.join(sam, env.settings, "claude", d.id),
                lambda: live.post_turn(sam, env.settings, env.runner, "gpt", d.id, "## Position\nmine"),
                lambda: debates.stop(sam, d.id),
                lambda: tasks.decide(sam, d.id, approve=True)):
        with pytest.raises(NOT_FOUND):
            act()


def test_joining_without_an_id_only_finds_your_own_waiting_debate(env):
    pat, sam = two_users(env)
    open_live(env, pat)
    assert "No live debate is waiting" in live.join(sam, env.settings, "claude")
    assert "now holds the Claude side" in live.join(pat, env.settings, "claude")


def test_saved_contexts_are_per_user(env):
    pat, sam = two_users(env)
    pat.save_context(SavedContext(name="Spring pricing", app="claude", summary="Pat plan: $149 a month."))
    _, replaced = sam.save_context(SavedContext(name="Spring pricing", app="claude", summary="Sam's plan: $99."))
    assert not replaced  # the same name in another account is a different context
    assert [c.summary for c in pat.list_contexts()] == ["Pat plan: $149 a month."]
    assert [c.summary for c in sam.contexts_named("spring pricing")] == ["Sam's plan: $99."]
    mine = pat.list_contexts()[0]
    assert sam.get_context(mine.id) is None and sam.delete_context(mine.id) is False
    assert pat.get_context(mine.id) is not None


def test_the_runner_and_command_line_see_everything_and_create_for_the_owner(env):
    pat, sam = two_users(env)
    open_live(env, pat, "Pat's")
    open_live(env, sam, "Sam's")
    assert {d.title for d in env.store.list_debates()} == {"Pat's", "Sam's"}
    assert len(env.store.live_debates()) == 2
    open_live(env, env.store, "Owner's")
    assert [d.title for d in env.store.scoped(OWNER_ID).list_debates()] == ["Owner's"]


def test_users_are_found_by_email_whatever_the_case(env):
    a = env.store.user_for_email("Pat@Example.com")
    assert env.store.user_for_email(" pat@example.com ", "Pat B.") == a != OWNER_ID
    assert env.store.user(a)["name"] == "Pat B." and env.store.user(OWNER_ID)["name"] == "Owner"


def test_an_existing_board_file_moves_to_the_owner(tmp_path):
    path = tmp_path / "board.db"
    old = sqlite3.connect(path)  # schema version 2, before accounts
    old.executescript("""
        CREATE TABLE debates (id TEXT PRIMARY KEY, title TEXT NOT NULL, status TEXT NOT NULL, origin TEXT NOT NULL,
            mode TEXT NOT NULL DEFAULT 'handoff', brief_json TEXT NOT NULL, focus TEXT NOT NULL DEFAULT '',
            client TEXT, settings_json TEXT NOT NULL DEFAULT '{}', allow_writes INTEGER NOT NULL DEFAULT 0,
            next_run_at REAL NOT NULL DEFAULT 0, wait_reason TEXT NOT NULL DEFAULT '',
            failures INTEGER NOT NULL DEFAULT 0, limit_waits INTEGER NOT NULL DEFAULT 0,
            last_error TEXT NOT NULL DEFAULT '', lease_owner TEXT, lease_until REAL NOT NULL DEFAULT 0,
            created_at REAL NOT NULL, updated_at REAL NOT NULL);
        CREATE TABLE saved_contexts (id INTEGER PRIMARY KEY, app TEXT NOT NULL, key TEXT NOT NULL, name TEXT NOT NULL,
            project TEXT NOT NULL DEFAULT '', chat TEXT NOT NULL DEFAULT '', summary TEXT NOT NULL,
            key_points_json TEXT NOT NULL DEFAULT '[]', decisions_json TEXT NOT NULL DEFAULT '[]',
            open_questions_json TEXT NOT NULL DEFAULT '[]', documents_json TEXT NOT NULL DEFAULT '[]',
            created_at REAL NOT NULL, updated_at REAL NOT NULL, UNIQUE (app, key));
        INSERT INTO debates (id, title, status, origin, brief_json, created_at, updated_at)
            VALUES ('d00000001', 'Old debate', 'done', 'claude', '{}', 1, 1);
        INSERT INTO saved_contexts (app, key, name, summary, created_at, updated_at)
            VALUES ('claude', 'old plan', 'Old plan', 'From before accounts.', 1, 1);
    """)
    old.commit()
    old.close()
    store = Store(path)
    owner = store.scoped(OWNER_ID)
    assert [d.title for d in owner.list_debates()] == ["Old debate"]
    assert [c.name for c in owner.list_contexts()] == ["Old plan"]
    other = store.scoped(store.user_for_email("pat@example.com"))
    assert other.list_debates() == [] and other.list_contexts() == []
    other.save_context(SavedContext(name="Old plan", app="claude", summary="Pat's own."))  # unique per user now
    Store(path)  # opening again changes nothing
    assert len(store.list_contexts()) == 2


def test_tokens_and_cookies_carry_the_user(tmp_path):
    def token(subject):
        return AccessToken(token="t", client_id="c", scopes=["board"], subject=subject)

    assert user_of(token("7")) == 7 and user_of(token("owner")) == OWNER_ID and user_of(token(None)) == OWNER_ID
    assert user_of(token("someone")) is None and user_of(None) is None
    sessions = Sessions(tmp_path / "session.key")
    assert sessions.user(sessions.make(7)) == 7 and sessions.user(sessions.make()) == OWNER_ID
    good = sessions.make(7)
    forged = good[:-1] + ("0" if good[-1] != "0" else "1")  # always a different signature
    assert sessions.user(forged) is None and sessions.user("junk") is None


def sign_in_as(base: str, store: Store, user_id: int) -> str:
    """Like sign_in, but the sign-in page approves as user_id (what a Google sign-in will do)."""
    c = httpx2.Client(timeout=10, follow_redirects=False)
    redirect = "https://claude.ai/api/mcp/auth_callback"
    reg = c.post(f"{base}/register", json={"client_name": "Claude", "redirect_uris": [redirect],
                                           "grant_types": ["authorization_code", "refresh_token"],
                                           "response_types": ["code"], "token_endpoint_auth_method": "none"}).json()
    verifier = "v" * 48
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    r = c.get(f"{base}/authorize", params={"response_type": "code", "client_id": reg["client_id"],
                                           "redirect_uri": redirect, "code_challenge": challenge,
                                           "code_challenge_method": "S256", "state": "s1"})
    req = re.search(r"req=([^&]+)", r.headers["location"]).group(1)
    target = BoardOAuth(store.path, base).approve(req, user_id)
    code = re.search(r"code=([^&]+)", target).group(1)
    tok = c.post(f"{base}/token", data={"grant_type": "authorization_code", "code": code, "redirect_uri": redirect,
                                        "code_verifier": verifier, "client_id": reg["client_id"]}).json()
    refreshed = c.post(f"{base}/token", data={"grant_type": "refresh_token", "client_id": reg["client_id"],
                                              "refresh_token": tok["refresh_token"]}).json()
    return refreshed["access_token"]  # a refreshed token must still belong to the same user


def test_over_the_real_app_each_account_sees_only_its_own(board, env):  # noqa: F811
    base, store = board
    owner = sign_in(base, "Claude-User")
    _, res = asyncio.run(call(base, owner, "Claude-User", "open_debate",
                              {"title": "Owner pricing", "brief": GOOD_BRIEF}))
    assert not res.is_error, text(res)
    mine = store.list_debates()[0]
    pat_id = store.user_for_email("pat@example.com", "Pat")
    pat = sign_in_as(base, store, pat_id)
    _, res = asyncio.run(call(base, pat, "Claude-User", "list_debates", {}))
    assert mine.id not in text(res)
    for name in ("get_status", "get_conclusion", "join_debate"):
        _, res = asyncio.run(call(base, pat, "Claude-User", name, {"debate_id": mine.id}))
        assert res.is_error, (name, text(res))
    _, res = asyncio.run(call(base, pat, "Claude-User", "open_debate", {"title": "Pat plan", "brief": GOOD_BRIEF}))
    assert not res.is_error, text(res)
    assert [d.title for d in store.scoped(pat_id).list_debates()] == ["Pat plan"]
    _, res = asyncio.run(call(base, owner, "Claude-User", "list_debates", {}))
    assert "Owner pricing" in text(res) and "Pat plan" not in text(res)

    cookie = Sessions(env.settings.data_dir / "session.key").make(pat_id)
    web = httpx2.Client(base_url=base, cookies={"board_session": cookie}, follow_redirects=False)
    assert "Pat plan" in web.get("/").text and "Owner pricing" not in web.get("/").text
    assert web.get(f"/d/{mine.id}").status_code == 404
    assert web.post(f"/d/{mine.id}/stop").status_code == 404  # the same "not found" as a debate that doesn't exist
    assert store.get_debate(mine.id).status != "done"
