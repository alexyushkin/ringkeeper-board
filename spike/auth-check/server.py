"""Throwaway spike: does single-user OAuth work from Claude and ChatGPT, can ChatGPT Pro call a
write tool, and how long does each host wait for a tool call?

Run:  BOARD_SPIKE_URL=https://<tunnel-host> uv run python server.py
Everything is in memory; restart = everyone signs in again. Not for real use.
"""

from __future__ import annotations

import asyncio
import hmac
import html
import json
import os
import secrets
import time
from pathlib import Path

import uvicorn
from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    RefreshToken,
    TokenError,
    construct_redirect_uri,
)
from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions, RevocationOptions
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from mcp_types import ToolAnnotations
from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse, Response

HERE = Path(__file__).parent
BASE = os.environ["BOARD_SPIKE_URL"].rstrip("/")
PORT = int(os.environ.get("BOARD_SPIKE_PORT", "8765"))
PASSWORD_FILE = HERE / "password.txt"
LOG_FILE = HERE / "spike.log"

if not PASSWORD_FILE.exists():
    PASSWORD_FILE.write_text(secrets.token_urlsafe(12) + "\n", encoding="utf-8")
PASSWORD = PASSWORD_FILE.read_text(encoding="utf-8").strip()

ACCESS_TTL = 3600
CODE_TTL = 300


def log(event: str, **fields: object) -> None:
    line = json.dumps({"t": time.strftime("%H:%M:%S"), "event": event, **fields}, default=str)
    print(line, flush=True)
    with LOG_FILE.open("a", encoding="utf-8") as f:
        f.write(line + "\n")


class SpikeProvider:
    """Minimal single-user OAuth 2.1 authorization server (DCR + PKCE via the SDK handlers)."""

    def __init__(self) -> None:
        self.clients: dict[str, OAuthClientInformationFull] = {}
        self.pending: dict[str, tuple[str, AuthorizationParams]] = {}
        self.codes: dict[str, AuthorizationCode] = {}
        self.access: dict[str, AccessToken] = {}
        self.refresh: dict[str, RefreshToken] = {}

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        return self.clients.get(client_id)

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        # Accept whatever scopes the host asks for, plus ours, so scope checks never block the spike.
        scopes = set((client_info.scope or "").split()) | {"board", "offline_access"}
        client_info.scope = " ".join(sorted(scopes))
        self.clients[client_info.client_id] = client_info
        log(
            "register",
            client_id=client_info.client_id,
            client_name=client_info.client_name,
            redirect_uris=[str(u) for u in client_info.redirect_uris or []],
            auth_method=client_info.token_endpoint_auth_method,
        )

    async def authorize(self, client: OAuthClientInformationFull, params: AuthorizationParams) -> str:
        req = secrets.token_urlsafe(16)
        self.pending[req] = (client.client_id, params)
        log("authorize", client=client.client_name, redirect=str(params.redirect_uri), resource=params.resource,
            scopes=params.scopes)
        return f"{BASE}/login?req={req}"

    def finish_login(self, req: str) -> str | None:
        item = self.pending.pop(req, None)
        if item is None:
            return None
        client_id, params = item
        code = secrets.token_urlsafe(32)
        self.codes[code] = AuthorizationCode(
            code=code,
            scopes=params.scopes or ["board"],
            expires_at=time.time() + CODE_TTL,
            client_id=client_id,
            code_challenge=params.code_challenge,
            redirect_uri=params.redirect_uri,
            redirect_uri_provided_explicitly=params.redirect_uri_provided_explicitly,
            resource=params.resource,
            subject="owner",
        )
        return construct_redirect_uri(str(params.redirect_uri), code=code, state=params.state)

    async def load_authorization_code(self, client, authorization_code: str) -> AuthorizationCode | None:
        code = self.codes.get(authorization_code)
        return code if code and code.client_id == client.client_id else None

    def _issue(self, client_id: str, scopes: list[str], resource: str | None) -> OAuthToken:
        access = secrets.token_urlsafe(32)
        refresh = secrets.token_urlsafe(32)
        self.access[access] = AccessToken(token=access, client_id=client_id, scopes=scopes,
                                          expires_at=int(time.time()) + ACCESS_TTL, resource=resource,
                                          subject="owner")
        self.refresh[refresh] = RefreshToken(token=refresh, client_id=client_id, scopes=scopes,
                                             resource=resource, subject="owner")
        return OAuthToken(access_token=access, token_type="Bearer", expires_in=ACCESS_TTL,
                          refresh_token=refresh, scope=" ".join(scopes))

    async def exchange_authorization_code(self, client, authorization_code: AuthorizationCode) -> OAuthToken:
        if self.codes.pop(authorization_code.code, None) is None:
            raise TokenError("invalid_grant", "code already used")
        log("token", grant="authorization_code", client=client.client_name, resource=authorization_code.resource)
        return self._issue(client.client_id, authorization_code.scopes, authorization_code.resource)

    async def load_refresh_token(self, client, refresh_token: str) -> RefreshToken | None:
        tok = self.refresh.get(refresh_token)
        return tok if tok and tok.client_id == client.client_id else None

    async def exchange_refresh_token(self, client, refresh_token: RefreshToken, scopes: list[str]) -> OAuthToken:
        self.refresh.pop(refresh_token.token, None)  # rotate
        log("token", grant="refresh_token", client=client.client_name)
        return self._issue(client.client_id, scopes or refresh_token.scopes, refresh_token.resource)

    async def load_access_token(self, token: str) -> AccessToken | None:
        tok = self.access.get(token)
        if tok and tok.expires_at and tok.expires_at < time.time():
            self.access.pop(token, None)
            return None
        return tok

    async def revoke_token(self, token) -> None:
        self.access.pop(token.token, None)
        self.refresh.pop(token.token, None)


provider = SpikeProvider()

mcp = MCPServer(
    name="board-spike",
    instructions="Test server for Ringkeeper Board. Tools: check_read (read), save_note (write), "
    "wait_seconds (waits, then answers).",
    auth_server_provider=provider,
    auth=AuthSettings(
        issuer_url=BASE,
        resource_server_url=f"{BASE}/mcp",
        validate_token_resource=False,
        client_registration_options=ClientRegistrationOptions(enabled=True, default_scopes=["board"]),
        revocation_options=RevocationOptions(enabled=True),
    ),
)

notes: list[str] = []


@mcp.tool(annotations=ToolAnnotations(title="Check read", readOnlyHint=True, openWorldHint=False))
async def check_read() -> str:
    """Read-only test. Returns the server time and how many notes are saved."""
    log("tool", name="check_read")
    return f"Read tool works. Server time {time.strftime('%Y-%m-%d %H:%M:%S')}. Notes saved: {len(notes)}."


@mcp.tool(
    annotations=ToolAnnotations(title="Save note", readOnlyHint=False, destructiveHint=False,
                                idempotentHint=False, openWorldHint=False)
)
async def save_note(text: str) -> str:
    """Write test. Saves a short note on the test server."""
    notes.append(text)
    log("tool", name="save_note", text=text[:200])
    return f"Write tool works. Saved note #{len(notes)}."


@mcp.tool(annotations=ToolAnnotations(title="Wait seconds", readOnlyHint=True, openWorldHint=False))
async def wait_seconds(seconds: int) -> str:
    """Timeout test. Waits the given number of seconds (max 300), then answers."""
    seconds = max(0, min(int(seconds), 300))
    start = time.monotonic()
    log("tool", name="wait_seconds", phase="start", seconds=seconds)
    try:
        await asyncio.sleep(seconds)
    except asyncio.CancelledError:
        log("tool", name="wait_seconds", phase="cancelled", after=round(time.monotonic() - start, 1))
        raise
    log("tool", name="wait_seconds", phase="done", after=round(time.monotonic() - start, 1))
    return f"Waited {seconds} seconds."


LOGIN_PAGE = """<!doctype html><meta name=viewport content="width=device-width">
<title>Ringkeeper Board test sign-in</title>
<body style="font-family:system-ui;max-width:28rem;margin:4rem auto;padding:0 1rem">
<h1 style="font-size:1.3rem">Ringkeeper Board test</h1>
<p>{msg}</p>
<form method=post action="{base}/login">
<input type=hidden name=req value="{req}">
<label>Password<br><input type=password name=password autofocus style="width:100%;padding:.5rem"></label>
<p><button style="padding:.5rem 1rem">Allow access</button></p>
</form></body>"""


@mcp.custom_route("/login", methods=["GET", "POST"])
async def login(request: Request) -> Response:
    if request.method == "GET":
        req = request.query_params.get("req", "")
        return HTMLResponse(LOGIN_PAGE.format(msg="An app wants to use this test server. Enter the password to allow it.",
                                              base=BASE, req=html.escape(req)))
    form = await request.form()
    req = str(form.get("req", ""))
    if not hmac.compare_digest(str(form.get("password", "")), PASSWORD):
        log("login", ok=False)
        return HTMLResponse(LOGIN_PAGE.format(msg="Wrong password. Try again.", base=BASE, req=html.escape(req)),
                            status_code=401)
    target = provider.finish_login(req)
    log("login", ok=target is not None)
    if target is None:
        return HTMLResponse("This sign-in link has expired. Start again from the app.", status_code=400)
    return RedirectResponse(target, status_code=302)


host = BASE.split("://", 1)[1]
app = mcp.streamable_http_app(
    transport_security=TransportSecuritySettings(
        allowed_hosts=[host, f"127.0.0.1:{PORT}", f"localhost:{PORT}"],
        allowed_origins=[BASE, "https://claude.ai", "https://chatgpt.com"],
    ),
)


async def access_log(scope, receive, send):
    if scope["type"] == "http":
        headers = {k.decode(): v.decode() for k, v in scope["headers"]}
        status = {}

        async def send_wrap(message):
            if message["type"] == "http.response.start":
                status["code"] = message["status"]
            await send(message)

        start = time.monotonic()
        try:
            await app(scope, receive, send_wrap)
        finally:
            log("http", method=scope["method"], path=scope["path"], status=status.get("code"),
                ms=round((time.monotonic() - start) * 1000), ua=headers.get("user-agent", "")[:80],
                auth="yes" if "authorization" in headers else "no")
    else:
        await app(scope, receive, send)


if __name__ == "__main__":
    log("start", base=BASE, mcp_url=f"{BASE}/mcp")
    uvicorn.run(access_log, host="127.0.0.1", port=PORT, log_level="warning", proxy_headers=True,
                forwarded_allow_ips="127.0.0.1")
