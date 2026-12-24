"""Always-on agents (OpenClaw and other MCP clients without a chat window): an agent key instead of the chat apps'
sign-in, the session-free /agent/mcp endpoint, and the webhook when a debate is done. Claude and ChatGPT keep
working exactly as before."""

import asyncio
import json
import re

import httpx2
import pytest

from board import live, tools
from board.auth import BoardOAuth
from board.notify import WEBHOOK_GIVE_UP, LogNotifier, Notifiers, WebhookSender
from conftest import GOOD_BRIEF
from test_live import CONCLUSION, SIGNOFF, turn_text
from test_server import PASSWORD, board, call, sign_in, text  # noqa: F401  (board is a fixture)

BOT = "openclaw/2026.4 node"  # a User-Agent the board doesn't know as Claude or ChatGPT


def web(base: str) -> httpx2.Client:
    c = httpx2.Client(timeout=10, follow_redirects=False)
    assert c.post(f"{base}/login", data={"password": PASSWORD}).status_code == 303
    return c


def make_key(c: httpx2.Client, base: str, name: str = "OpenClaw on the office PC", side: str = "gpt") -> str:
    r = c.post(f"{base}/me/agent-keys", data={"name": name, "side": side})
    assert r.status_code == 200, r.text
    return re.search(r"<code>(rbk_[A-Za-z0-9_-]+)</code>", r.text).group(1)


async def agent_call(base: str, key: str, name: str, args: dict, path: str = "/agent/mcp"):
    from mcp import Client
    from mcp.client.streamable_http import streamable_http_client
    from mcp.shared._httpx_utils import create_mcp_http_client

    http = create_mcp_http_client(headers={"Authorization": f"Bearer {key}", "User-Agent": BOT})
    async with Client(streamable_http_client(f"{base}{path}", http_client=http)) as c:
        return await c.call_tool(name, args)


def raw_call(base: str, key: str, name: str, args: dict, path: str = "/agent/mcp") -> httpx2.Response:
    """One tools/call with no initialize first: what an agent sends after it, or the board, restarted."""
    return httpx2.post(f"{base}{path}", timeout=10,
                       headers={"Authorization": f"Bearer {key}", "User-Agent": BOT,
                                "Accept": "application/json, text/event-stream", "MCP-Protocol-Version": "2025-06-18"},
                       json={"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": name, "arguments": args}})


# --- agent keys ------------------------------------------------------------------------------------


def test_a_key_is_shown_once_listed_by_name_and_stops_when_revoked(board):
    base, _ = board
    c = web(base)
    assert "No agent keys yet" in c.get(f"{base}/me").text
    key = make_key(c, base)
    page = c.get(f"{base}/me").text
    assert "OpenClaw on the office PC" in page and "ChatGPT side" in page and key not in page  # shown only once
    assert not asyncio.run(agent_call(base, key, "list_debates", {})).is_error
    key_id = re.search(r"/me/agent-keys/(\d+)/revoke", page).group(1)
    assert c.post(f"{base}/me/agent-keys/{key_id}/revoke").status_code == 303
    assert raw_call(base, key, "list_debates", {}).status_code == 401
    assert httpx2.post(f"{base}/mcp", json={}, headers={"Authorization": f"Bearer {key}"}).status_code == 401


def test_a_key_needs_a_name_and_a_side_and_signing_in(board):
    base, _ = board
    c = web(base)
    assert "Give the agent a name" in c.post(f"{base}/me/agent-keys", data={"name": " ", "side": "gpt"}).text
    assert "Pick the side" in c.post(f"{base}/me/agent-keys", data={"name": "Bot", "side": "gemini"}).text
    anon = httpx2.Client(timeout=10, follow_redirects=False)
    assert anon.post(f"{base}/me/agent-keys", data={"name": "Bot", "side": "gpt"}).status_code == 303
    assert anon.post(f"{base}/me/agent-keys/1/revoke").status_code == 303
    assert c.post(f"{base}/me/agent-keys/999/revoke").status_code == 404
    assert raw_call(base, "rbk_made-up", "list_debates", {}).status_code == 401


def test_keys_are_stored_hashed_and_scoped_to_their_person(tmp_path):
    oauth = BoardOAuth(tmp_path / "board.db", "http://localhost")
    key = oauth.make_agent_key(1, "OpenClaw", "claude")
    assert key not in (tmp_path / "board.db").read_bytes().decode("latin-1")
    tok = asyncio.run(oauth.load_access_token(key))
    assert tok.subject == "1" and "side:claude" in tok.scopes and tok.expires_at is None
    [listed] = oauth.agent_keys(1)
    assert oauth.agent_keys(2) == [] and not oauth.revoke_agent_key(2, listed["id"])  # not theirs
    assert asyncio.run(oauth.load_access_token(key)) is not None


# --- a whole live debate from a headless agent ----------------------------------------------------


def test_an_agent_holds_a_side_of_a_live_debate_through_reconnects(board):
    base, store = board
    claude = sign_in(base, "Claude-User")
    key = make_key(web(base), base, side="gpt")
    _, res = asyncio.run(call(base, claude, "Claude-User", "open_debate",
                              {"title": "After-hours calls", "brief": GOOD_BRIEF, "max_rounds": 1}))
    assert not res.is_error, text(res)
    d = store.list_debates()[0]
    assert d.origin == "claude"  # the agent plays the other side

    joined = asyncio.run(agent_call(base, key, "join_debate", {"debate_id": d.id}))
    assert "holds the ChatGPT side" in text(joined)
    handle = re.search(r"handle for \w+: (\S+)\.", text(joined)).group(1)

    # A wait answers in one plain JSON response (no open stream for a proxy to cut), and needs no session:
    # the agent can reconnect, or the board restart, between any two calls.
    r = raw_call(base, key, "wait_for_turn", {"debate_id": d.id, "handle": handle})
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/json")
    assert "Still this chat's turn" in r.text or "Still your Claude chat's turn" in r.text

    _, res = asyncio.run(call(base, claude, "Claude-User", "post_turn",
                              {"debate_id": d.id, "content": turn_text(), "handle": store.seats(d.id)["claude"].handle}))
    assert "Posted" in text(res), text(res)
    turn = json.loads(raw_call(base, key, "wait_for_turn", {"debate_id": d.id, "handle": handle}).text)
    assert "you are the **critic**" in turn["result"]["content"][0]["text"]
    posted = raw_call(base, key, "post_turn", {"debate_id": d.id, "handle": handle,
                                                "content": turn_text(agree=True, issues=())})
    assert "Posted" in posted.text
    assert store.turns(d.id)[-1].author == "gpt"

    # Claude writes the conclusion, the agent signs off, and the outcome reaches both.
    claude_handle = store.seats(d.id)["claude"].handle
    _, res = asyncio.run(call(base, claude, "Claude-User", "post_turn",
                              {"debate_id": d.id, "content": CONCLUSION, "handle": claude_handle}))
    assert "Posted" in text(res), text(res)
    assert "sign off" in raw_call(base, key, "wait_for_turn", {"debate_id": d.id, "handle": handle}).text
    done = raw_call(base, key, "post_turn", {"debate_id": d.id, "handle": handle, "content": SIGNOFF}).text
    assert "OUTCOME: AGREED" in done and store.get_debate(d.id).status == "done"
    concl = raw_call(base, key, "get_conclusion", {"debate_id": d.id, "handle": handle}).text
    assert "answering service" in concl


def test_chat_apps_are_unchanged(board):
    """/mcp still needs a session, and an app the board doesn't know still can't take a side there."""
    base, store = board
    other = sign_in(base, BOT)
    assert raw_call(base, other, "list_debates", {}, path="/mcp").status_code == 400  # no session yet
    _, res = asyncio.run(call(base, other, BOT, "open_debate", {"title": "x", "brief": GOOD_BRIEF}))
    assert res.is_error and "Live debates work from Claude, ChatGPT and Grok" in text(res)
    claude = sign_in(base, "Claude-User")
    asyncio.run(call(base, claude, "Claude-User", "open_debate", {"title": "x", "brief": GOOD_BRIEF}))
    d = store.list_debates()[0]
    _, res = asyncio.run(call(base, other, BOT, "join_debate", {"debate_id": d.id}))
    assert res.is_error and "wasn't recognized" in text(res)
    # A chat app's own sign-in works on the agent endpoint too.
    assert not asyncio.run(agent_call(base, claude, "list_debates", {})).is_error


def test_the_tools_and_their_descriptions_are_the_same_on_both_endpoints(board):
    base, _ = board
    key = make_key(web(base), base)
    claude = sign_in(base, "Claude-User")
    tools_chat, _ = asyncio.run(call(base, claude, "Claude-User", "list_debates", {}))

    async def listed():
        from mcp import Client
        from mcp.client.streamable_http import streamable_http_client
        from mcp.shared._httpx_utils import create_mcp_http_client

        http = create_mcp_http_client(headers={"Authorization": f"Bearer {key}", "User-Agent": BOT})
        async with Client(streamable_http_client(f"{base}/agent/mcp", http_client=http)) as c:
            return {t.name: t for t in (await c.list_tools()).tools}

    tools_agent = asyncio.run(listed())
    assert {n: t.description for n, t in tools_agent.items()} == {n: t.description for n, t in tools_chat.items()}


# --- the done webhook -----------------------------------------------------------------------------


class Capture:
    def __init__(self, fail: int = 0):
        self.fail, self.calls = fail, []

    def __call__(self, data: bytes, headers: dict) -> None:
        self.calls.append((json.loads(data), headers))
        if len(self.calls) <= self.fail:
            raise OSError("connection refused")


def finish_live(env):
    tools.open_debate(env.store, env.settings, title="After-hours calls", brief=GOOD_BRIEF, documents=None,
                      invite=None, focus="", max_rounds=1, mode="live", client=None, caller_app="gpt",
                      notifier=env.notifier)
    d = env.store.list_debates()[0]
    live.join(env.store, env.settings, "claude", d.id)
    for app, body in (("gpt", turn_text()), ("claude", turn_text(agree=True, issues=())), ("gpt", CONCLUSION),
                      ("claude", SIGNOFF)):
        asyncio.run(live.wait_for_turn(env.store, env.settings, app, d.id, wait=0, poll=0.01))
        live.post_turn(env.store, env.settings, env.runner, app, d.id, body)
    assert env.store.get_debate(d.id).status == "done"
    return d


def with_webhook(env, post, fields=None):
    env.settings.webhook_url = "http://127.0.0.1:18789/hooks/agent"
    env.settings.webhook_token = "hook-secret"
    env.settings.webhook_fields = fields or {}
    log = LogNotifier(env.settings.data_dir / "n.log", echo=False)
    env.runner.notifier = Notifiers(log, log=log, webhook=WebhookSender(
        env.settings.webhook_url, env.settings.webhook_token, env.settings.webhook_fields, post=post))


def test_a_done_debate_sends_one_webhook_with_status_and_link_only(env):
    post = Capture()
    with_webhook(env, post, {"channel": "telegram", "to": "12345", "agentId": "main"})
    d = finish_live(env)
    env.runner.flush_outbox()
    env.runner.flush_outbox()
    [(body, headers)] = post.calls
    assert headers["Authorization"] == "Bearer hook-secret"
    assert body["event"] == "debate_done" and body["debate_id"] == d.id and body["name"] == "Ringkeeper Board"
    assert body["channel"] == "telegram" and body["to"] == "12345" and body["agentId"] == "main"
    assert body["link"].endswith(f"/d/{d.id}") and body["idempotencyKey"].startswith(f"webhook:done:{d.id}:")
    assert "Debate done: After-hours calls" in body["message"] and "get_conclusion" in body["message"]
    assert "answering service" not in json.dumps(body)  # the conclusion stays on the board
    # The phone and log notification still went out as before.
    assert any(s.startswith("Debate done") for s, _ in env.runner.notifier.sent)


def test_a_failing_webhook_is_retried_then_dropped_and_never_stops_the_debate(env):
    post = Capture(fail=10**6)
    with_webhook(env, post)
    d = finish_live(env)
    item = next(i for i in env.store.outbox(d.id) if i["channel"] == "webhook")
    for _ in range(WEBHOOK_GIVE_UP + 3):
        env.store.retry_outbox_now()
        env.runner.flush_outbox()
    assert len(post.calls) == WEBHOOK_GIVE_UP
    item = next(i for i in env.store.outbox(d.id) if i["id"] == item["id"])
    assert item["sent_at"] and "Gave up on the webhook" in item["last_error"] and "hook-secret" not in item["last_error"]
    assert env.store.get_debate(d.id).status == "done"


def test_no_webhook_without_a_url(env):
    d = finish_live(env)
    assert all(i["channel"] != "webhook" for i in env.store.outbox(d.id))


def test_webhook_fields_must_be_a_json_object(monkeypatch):
    from board.config import Settings

    monkeypatch.setenv("BOARD_WEBHOOK_FIELDS", '["telegram"]')
    with pytest.raises(SystemExit, match="must be a JSON object"):
        Settings.from_env()
    monkeypatch.setenv("BOARD_WEBHOOK_FIELDS", '{"channel": "telegram"}')
    assert Settings.from_env().webhook_fields == {"channel": "telegram"}
