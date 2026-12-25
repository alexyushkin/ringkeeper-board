"""The real HTTP app: sign-in the way Claude and ChatGPT do it, then the tools over MCP."""

import asyncio
import base64
import hashlib
import re
import secrets
import socket
import threading
import time

import httpx2
import pytest
import uvicorn
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.shared._httpx_utils import create_mcp_http_client

from board.server import build_app
from board.store import Store
from conftest import GOOD_BRIEF

PASSWORD = "correct horse battery"


@pytest.fixture
def board(env):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    env.settings.port = port
    env.settings.public_url = f"http://127.0.0.1:{port}"
    env.settings.password = PASSWORD
    env.settings.follow_wait = 1
    store = Store(env.settings.db_path)  # real clock for the server
    app = build_app(store, env.settings, env.runner)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    for _ in range(200):
        if server.started:
            break
        time.sleep(0.02)
    yield env.settings.public_url, store
    server.should_exit = True


def sign_in(base: str, user_agent: str, password: str = PASSWORD, name: str = "Claude", scope: str = "") -> str:
    """Walk discovery, registration, the password page and the token exchange like a chat app."""
    c = httpx2.Client(timeout=10, follow_redirects=False)
    r = c.post(f"{base}/mcp", json={})
    assert r.status_code == 401 and "resource_metadata=" in r.headers["www-authenticate"]
    meta = c.get(f"{base}/.well-known/oauth-protected-resource/mcp").json()
    assert meta["resource"] == f"{base}/mcp"
    redirect = "https://claude.ai/api/mcp/auth_callback"
    reg = c.post(f"{base}/register", json={"client_name": name, "redirect_uris": [redirect],
                                           "grant_types": ["authorization_code", "refresh_token"],
                                           "response_types": ["code"], "token_endpoint_auth_method": "none",
                                           **({"scope": scope} if scope else {})}).json()
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    r = c.get(f"{base}/authorize", params={"response_type": "code", "client_id": reg["client_id"],
                                           "redirect_uri": redirect, "code_challenge": challenge,
                                           "code_challenge_method": "S256", "state": "s1",
                                           **({"scope": scope} if scope else {})})
    req = re.search(r"req=([^&]+)", r.headers["location"]).group(1)
    page = c.get(f"{base}/oauth/login?req={req}")
    assert f"{name} wants to use your board" in page.text
    r = c.post(f"{base}/oauth/login", data={"req": req, "password": password})
    if r.status_code != 302:
        return ""
    code = re.search(r"code=([^&]+)", r.headers["location"]).group(1)
    tok = c.post(f"{base}/token", data={"grant_type": "authorization_code", "code": code, "redirect_uri": redirect,
                                        "code_verifier": verifier, "client_id": reg["client_id"]}).json()
    return tok["access_token"]


async def call(base: str, token: str, user_agent: str, name: str, args: dict):
    http = create_mcp_http_client(headers={"Authorization": f"Bearer {token}", "User-Agent": user_agent})
    async with Client(streamable_http_client(f"{base}/mcp", http_client=http)) as c:
        tools = {t.name: t for t in (await c.list_tools()).tools}
        return tools, await c.call_tool(name, args)


def text(result) -> str:
    return " ".join(b.text for b in result.content if getattr(b, "text", None))


def test_wrong_password_gets_no_token(board):
    base, _ = board
    assert sign_in(base, "Claude-User", password="nope nope nope") == ""


def test_chat_app_can_open_and_follow_a_debate(board):
    base, store = board
    token = sign_in(base, "Claude-User")
    tools, res = asyncio.run(call(base, token, "Claude-User", "open_debate",
                                  {"title": "After-hours calls", "brief": GOOD_BRIEF, "mode": "handoff"}))
    assert set(tools) == {"open_debate", "follow_debate", "get_status", "get_conclusion", "add_comment",
                          "list_debates", "save_context", "list_contexts", "read_context", "extend_debate", "join_debate", "wait_for_turn",
                          "post_turn", "share_file", "list_files", "read_file", "compare_versions",
                         "set_my_job", "set_seat_job", "add_seat", "post_as_me", "start_round"}
    assert tools["read_context"].annotations.read_only_hint is True
    assert tools["follow_debate"].annotations.read_only_hint is True
    assert tools["open_debate"].annotations.destructive_hint is False
    assert not res.is_error, text(res)
    d = store.list_debates()[0]
    assert d.origin == "claude"  # it came from Claude, so ChatGPT is the one brought in
    _, res = asyncio.run(call(base, token, "Claude-User", "follow_debate", {"debate_id": d.id}))
    assert "Still in progress" in text(res)
    _, res = asyncio.run(call(base, token, "Claude-User", "open_debate", {"title": "x", "brief": {"goal": "y"}}))
    assert res.is_error and "summary is missing" in text(res)


SUMMARY = ("Spring pricing for Brightline Cleaning: a flat monthly fee of $149 with a 10% discount for annual "
           "prepay, because churn is highest in month two.")


def test_one_app_saves_and_the_other_reads_and_debates_with_it(board):
    base, store = board
    claude, chatgpt = sign_in(base, "Claude-User"), sign_in(base, "openai-mcp/1.0.0")
    _, res = asyncio.run(call(base, claude, "Claude-User", "save_context",
                              {"name": "Business: spring pricing", "summary": SUMMARY, "project": "Business"}))
    assert not res.is_error, text(res)
    _, res = asyncio.run(call(base, chatgpt, "openai-mcp/1.0.0", "list_contexts", {"search": "business"}))
    assert "from Claude, project Business" in text(res)
    _, res = asyncio.run(call(base, chatgpt, "openai-mcp/1.0.0", "read_context",
                              {"name": "Business: spring pricing"}))
    assert "$149" in text(res)
    _, res = asyncio.run(call(base, chatgpt, "openai-mcp/1.0.0", "open_debate",
                              {"title": "Pricing", "brief": GOOD_BRIEF,
                               "saved_contexts": ["Business: spring pricing"]}))
    assert not res.is_error, text(res)
    d = store.list_debates()[0]
    assert d.origin == "gpt" and store.documents(d.id)[0].kind == "context"


def test_web_page_lists_and_deletes_saved_contexts(board):
    base, store = board
    from board.models import SavedContext
    saved, _ = store.save_context(SavedContext(name="Hiring plan", app="gpt", summary=SUMMARY))
    c = httpx2.Client(timeout=10, follow_redirects=False)
    assert c.get(f"{base}/contexts").status_code == 303
    c.post(f"{base}/login", data={"password": PASSWORD})
    assert "Hiring plan" in c.get(f"{base}/contexts").text
    assert "$149" in c.get(f"{base}/contexts/{saved.id}").text
    assert c.post(f"{base}/contexts/{saved.id}/delete").status_code == 303
    assert store.list_contexts() == []
    assert c.get(f"{base}/contexts/{saved.id}").status_code == 404


def test_icons_are_served_without_signing_in(board):
    base, _ = board
    c = httpx2.Client(timeout=10)
    for path, media in (("/favicon.ico", "image/x-icon"), ("/static/icon-512.png", "image/png"),
                        ("/apple-touch-icon.png", "image/png")):
        r = c.get(f"{base}{path}")
        assert r.status_code == 200 and r.headers["content-type"] == media and len(r.content) > 500


def test_web_page_needs_the_password(board):
    base, store = board
    c = httpx2.Client(timeout=10, follow_redirects=False)
    assert c.get(f"{base}/").status_code == 303
    assert c.post(f"{base}/login", data={"password": "wrong"}).status_code == 401
    r = c.post(f"{base}/login", data={"password": PASSWORD})
    assert r.status_code == 303
    assert "No debates yet" in c.get(f"{base}/").text


def test_a_phone_link_signs_in_then_opens_that_page(board):
    base, _ = board
    c = httpx2.Client(timeout=10, follow_redirects=False)
    r = c.get(f"{base}/d/d0a1b2c3d")
    assert r.status_code == 303 and r.headers["location"] == "/login?next=/d/d0a1b2c3d"
    form = c.get(f"{base}{r.headers['location']}").text
    assert '<input type="hidden" name="next" value="/d/d0a1b2c3d">' in form and "open this page" in form
    wrong = c.post(f"{base}/login", data={"password": "wrong", "next": "/d/d0a1b2c3d"})
    assert wrong.status_code == 401 and 'value="/d/d0a1b2c3d"' in wrong.text  # a typo keeps the link
    r = c.post(f"{base}/login", data={"password": PASSWORD, "next": "/d/d0a1b2c3d"})
    assert r.status_code == 303 and r.headers["location"] == "/d/d0a1b2c3d"
    assert "There is no such debate" in c.get(f"{base}/d/d0a1b2c3d").text  # signed in: the page itself


def test_sign_in_never_sends_the_browser_off_the_board(board):
    base, _ = board
    for bad in ("https://evil.example/", "//evil.example", "/\\evil.example", "/d/d0a1b2c3d/approve", "/logout"):
        c = httpx2.Client(timeout=10, follow_redirects=False)
        assert 'name="next"' not in c.get(f"{base}/login", params={"next": bad}).text
        r = c.post(f"{base}/login", data={"password": PASSWORD, "next": bad})
        assert r.status_code == 303 and r.headers["location"] == "/"
    r = httpx2.Client(timeout=10, follow_redirects=False).get(f"{base}/contexts/7")
    assert r.headers["location"] == "/login?next=/contexts/7"


def test_phone_card_shows_the_topic_only_after_signing_in(board, env):
    base, _ = board
    env.settings.ntfy_topic = "rb-private-topic"
    c = httpx2.Client(timeout=10, follow_redirects=False)
    assert "rb-private-topic" not in c.get(f"{base}/login").text
    c.post(f"{base}/login", data={"password": PASSWORD})
    home = c.get(f"{base}/").text
    assert "ntfy://ntfy.sh/rb-private-topic" in home and "Send a test" in home


def test_connects_check_is_blocked_approved_and_revoked_over_http(board):
    """The headline case through the real app: approve "yes, but only in staging", then revoke it; after that the
    staging write and the production write are both blocked, and the answer quotes both events."""
    base, _ = board
    c = httpx2.Client(timeout=10, follow_redirects=False)
    assert c.get(f"{base}/approvals").headers["location"] == "/login?next=/approvals"
    c.post(f"{base}/login", data={"password": PASSWORD})
    key = re.search(r"rkb_[0-9a-f]{48}", c.post(f"{base}/me/check-key").text).group(0)
    assert key not in c.get(f"{base}/me").text  # shown once, on the page that made it
    assert "Ringkeeper Connect's check key" in c.get(f"{base}/me").text
    assert "Make a new key" not in c.get(f"{base}/approvals").text
    staging = {"client": {"id": "client-7f3a9c", "name": "Harbor Bakery"},
               "connection": {"id": "orders-staging", "name": "Orders (staging)", "env": "staging"},
               "action": "update_records", "args_hash": "a" * 64,
               "purpose": "Mark the test orders shipped, only in staging", "scope": "until_revoked"}
    prod = {**staging, "connection": {"id": "orders-prod", "name": "Orders (production)", "env": "production"}}

    def check(body, k=key):
        return httpx2.post(f"{base}/grants/check", json=body, headers={"Authorization": f"Bearer {k}"}, timeout=10)

    assert check(staging, "rkb_" + "0" * 48).status_code == 401
    assert httpx2.post(f"{base}/grants/check", content=b"x", headers={"Authorization": f"Bearer {key}"}).status_code == 400
    assert check({**staging, "connection": {"id": "x", "env": "qa"}}).status_code == 400
    first = check(staging).json()
    assert not first["allowed"] and first["message"].startswith("Blocked: nothing approves update_records")
    page = c.get(f"{base}/approvals").text
    gid = re.search(r"/grants/(\d+)/approve", page).group(1)
    assert "Orders (staging)" in page and "<strong>staging</strong>" in page
    r = c.post(f"{base}/grants/{gid}/approve", data={"scope": "until_revoked", "note": "yes, but only in staging",
                                                       "back": "/approvals"})
    assert r.status_code == 303 and r.headers["location"] == "/approvals"
    ran = check(staging).json()
    assert ran["allowed"]

    def report(check_id, body, k=key):
        return httpx2.post(f"{base}/grants/checks/{check_id}/result", json=body,
                           headers={"Authorization": f"Bearer {k}"}, timeout=10)

    assert report(ran["check_id"], {"ran": "ok"}, "rkb_" + "0" * 48).status_code == 401
    assert report(first["check_id"], {"ran": "ok"}).status_code == 409
    assert report("chk_nothing", {"ran": "ok"}).status_code == 404
    assert report(ran["check_id"], {"ran": "maybe"}).status_code == 400
    assert report(ran["check_id"], {"ran": "ok"}).json() == {"recorded": True}
    assert report(ran["check_id"], {"ran": "failed"}).status_code == 409
    blocked = check(prod).json()
    assert not blocked["allowed"] and "Blocked: production isn't covered" in blocked["message"]
    assert "'yes, but only in staging'" in blocked["message"]
    c.post(f"{base}/grants/{gid}/revoke", data={"back": "/approvals"})
    for body in (staging, prod):
        after = check(body).json()
        assert not after["allowed"]
        assert "'yes, but only in staging'" in after["message"] and "Revoked" in after["message"]
    assert "Revoked" in c.get(f"{base}/approvals").text
    assert httpx2.post(f"{base}/grants/{gid}/revoke").headers["location"] == "/login"  # signed out: nothing changes


def test_html_from_a_chat_is_shown_as_text_and_never_run():
    """A chat may repeat a web page or a file; a script on this page could press Approve."""
    from board import web

    kept = web.Kept()
    evil = ("<script>fetch('/d/x/approve',{method:'POST'})</script>\n\n<img src=x onerror=alert(1)> <b onclick=x>hi</b>\n\n"
            "[a](javascript:alert(1)) [b](JaVaScript&#58;alert(1)) [c]( data:text/html,x) <javascript:alert(1)>\n\n"
            "[ref]\n\n[ref]: javascript:alert(1)\n\n<details><summary>s</summary>\n\n```\n<script>1 < 2</script>\n```\n\n"
            "[fine](https://example.test/a?b=1&c=2) and [here](/d/d1)\n\nkept0123n0")
    out = kept.back(web.to_html(evil + kept("<details><summary>Tools used</summary>") + "- one" + kept("</details>")))
    for bad in ("<script", "<img", "<b ", "javascript:alert(1)\"", "href=\"java", "href=\"JaVa", "href=\"data", "href=\" data"):
        assert bad.lower() not in out.lower(), (bad, out)
    assert out.count("<details>") == 1 and out.count("</details>") == 1  # the board's own
    assert "&lt;script&gt;1 &lt; 2&lt;/script&gt;" in out  # code reads as it was written
    assert 'href="https://example.test/a?b=1&amp;c=2"' in out and 'href="/d/d1"' in out
