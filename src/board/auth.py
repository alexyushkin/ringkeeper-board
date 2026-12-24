"""Sign-in for the chat apps (OAuth 2.1 with dynamic client registration and PKCE) and for the web
page (a session cookie).

Claude, ChatGPT and Grok register themselves, send the person to the board's sign-in page, and get
tokens. Every token and session carries the id of the user who signed in, and the chat tools and web
page only see that user's data. A self-hosted board has one user, the owner, who signs in with the
board password. Tokens are stored hashed in SQLite, so restarts keep apps connected and a copied
database file does not leak working tokens."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import sqlite3
import time
from pathlib import Path

from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    RefreshToken,
    TokenError,
    construct_redirect_uri,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken

from board.models import is_grok
from board.store import OWNER_ID

ACCESS_TTL = 24 * 3600
REFRESH_TTL = 90 * 24 * 3600
CODE_TTL = 300
PENDING_TTL = 900
SESSION_TTL = 30 * 24 * 3600

SCHEMA = """
CREATE TABLE IF NOT EXISTS oauth_clients (client_id TEXT PRIMARY KEY, info_json TEXT NOT NULL, created_at REAL);
CREATE TABLE IF NOT EXISTS oauth_pending (req TEXT PRIMARY KEY, client_id TEXT, params_json TEXT, expires_at REAL);
CREATE TABLE IF NOT EXISTS oauth_codes (code_hash TEXT PRIMARY KEY, data_json TEXT, expires_at REAL);
CREATE TABLE IF NOT EXISTS oauth_tokens (token_hash TEXT PRIMARY KEY, kind TEXT, data_json TEXT, expires_at REAL);
CREATE TABLE IF NOT EXISTS agent_keys (id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL, name TEXT NOT NULL,
    side TEXT NOT NULL, key_hash TEXT NOT NULL UNIQUE, created_at REAL NOT NULL, last_used_at REAL, revoked_at REAL);
"""

# Agent keys: for an always-on agent (OpenClaw or any other MCP client without a browser) that can't do the chat
# apps' sign-in. The person makes one on the Settings page and picks which side it plays; the agent sends it as
# "Authorization: Bearer rbk_...". Only its hash is kept. A key doesn't expire; revoking it stops it at once.
AGENT_KEY_PREFIX = "rbk_"
AGENT_SIDES = {"claude": "Claude", "gpt": "ChatGPT"}
AGENT_CLIENT = "agent-key:"
_APP_SCOPE = "app:"  # added to a sign-in when it is read, from the name the app registered with; never stored
_USED_EVERY = 60  # how often a key's "last used" time is written


def _h(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def agent_side(token: AccessToken | None) -> str | None:
    """The side an agent key plays ("claude" or "gpt"), or None for a chat app's own sign-in."""
    if token is None or not (token.client_id or "").startswith(AGENT_CLIENT):
        return None
    side = next((x.removeprefix("side:") for x in token.scopes if x.startswith("side:")), None)
    return side if side in AGENT_SIDES else None


def signed_in_app(token: AccessToken | None) -> str | None:
    """"grok" when the app signed in under Grok's name. Claude and ChatGPT are recognized by their User-Agent."""
    if token is None or (token.client_id or "").startswith(AGENT_CLIENT):
        return None
    return next((x.removeprefix(_APP_SCOPE) for x in token.scopes if x.startswith(_APP_SCOPE)), None)


def check_password(given: str, expected: str) -> bool:
    return bool(expected) and hmac.compare_digest(given.encode(), expected.encode())


def user_of(token: AccessToken | None) -> int | None:
    """The user a token was issued to. Tokens from before accounts existed belong to the owner."""
    if token is None:
        return None
    subject = token.subject or "owner"
    if subject == "owner":
        return OWNER_ID
    return int(subject) if subject.isdigit() else None


class BoardOAuth:
    """OAuthAuthorizationServerProvider for the MCP SDK, backed by the board's SQLite file."""

    def __init__(self, db_path: Path, public_url: str, clock=time.time):
        self.db_path = db_path
        self.public_url = public_url.rstrip("/")
        self.clock = clock
        with self._db() as c:
            c.executescript(SCHEMA)

    def _db(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=30, isolation_level=None)
        conn.execute("PRAGMA busy_timeout=30000")
        return _Closing(conn)

    # --- clients -----------------------------------------------------------------------

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        with self._db() as c:
            row = c.execute("SELECT info_json FROM oauth_clients WHERE client_id = ?", (client_id,)).fetchone()
        return OAuthClientInformationFull.model_validate_json(row[0]) if row else None

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        # Hosts ask for different scopes; accept theirs plus ours so scope checks never block sign-in.
        scopes = set((client_info.scope or "").split()) | {"board", "offline_access"}
        client_info.scope = " ".join(sorted(scopes))
        with self._db() as c:
            c.execute("INSERT OR REPLACE INTO oauth_clients VALUES (?,?,?)",
                      (client_info.client_id, client_info.model_dump_json(), self.clock()))

    # --- authorization: send the owner to the password page -----------------------------

    async def authorize(self, client: OAuthClientInformationFull, params: AuthorizationParams) -> str:
        req = secrets.token_urlsafe(24)
        with self._db() as c:
            c.execute("DELETE FROM oauth_pending WHERE expires_at < ?", (self.clock(),))
            c.execute("INSERT INTO oauth_pending VALUES (?,?,?,?)",
                      (req, client.client_id, params.model_dump_json(), self.clock() + PENDING_TTL))
        return f"{self.public_url}/oauth/login?req={req}"

    def pending_client_name(self, req: str) -> str | None:
        with self._db() as c:
            row = c.execute("SELECT client_id FROM oauth_pending WHERE req = ? AND expires_at >= ?",
                            (req, self.clock())).fetchone()
            if not row:
                return None
            info = c.execute("SELECT info_json FROM oauth_clients WHERE client_id = ?", (row[0],)).fetchone()
        name = json.loads(info[0]).get("client_name") if info else None
        return name or "An app"

    def approve(self, req: str, user_id: int = OWNER_ID) -> str | None:
        """The person signed in as user_id: issue a one-time code and return where to send the browser."""
        with self._db() as c:
            row = c.execute("SELECT client_id, params_json FROM oauth_pending WHERE req = ? AND expires_at >= ?",
                            (req, self.clock())).fetchone()
            c.execute("DELETE FROM oauth_pending WHERE req = ?", (req,))
            if not row:
                return None
            params = AuthorizationParams.model_validate_json(row[1])
            code = secrets.token_urlsafe(32)
            data = AuthorizationCode(
                code=code, scopes=params.scopes or ["board"], expires_at=self.clock() + CODE_TTL,
                client_id=row[0], code_challenge=params.code_challenge, redirect_uri=params.redirect_uri,
                redirect_uri_provided_explicitly=params.redirect_uri_provided_explicitly,
                resource=params.resource, subject=str(user_id))
            c.execute("INSERT INTO oauth_codes VALUES (?,?,?)", (_h(code), data.model_dump_json(), data.expires_at))
        return construct_redirect_uri(str(params.redirect_uri), code=code, state=params.state)

    async def load_authorization_code(self, client, authorization_code: str) -> AuthorizationCode | None:
        with self._db() as c:
            row = c.execute("SELECT data_json FROM oauth_codes WHERE code_hash = ?", (_h(authorization_code),)).fetchone()
        if not row:
            return None
        code = AuthorizationCode.model_validate_json(row[0])
        return code if code.client_id == client.client_id else None

    async def exchange_authorization_code(self, client, authorization_code: AuthorizationCode) -> OAuthToken:
        with self._db() as c:
            gone = c.execute("DELETE FROM oauth_codes WHERE code_hash = ?", (_h(authorization_code.code),)).rowcount
        if not gone:
            raise TokenError("invalid_grant", "This sign-in code was already used.")
        return self._issue(client.client_id, authorization_code.scopes, authorization_code.resource,
                           authorization_code.subject or "owner")

    # --- tokens ------------------------------------------------------------------------

    def _issue(self, client_id: str, scopes: list[str], resource: str | None, subject: str) -> OAuthToken:
        now = self.clock()
        access, refresh = "rba_" + secrets.token_urlsafe(32), "rbr_" + secrets.token_urlsafe(32)
        a = AccessToken(token="", client_id=client_id, scopes=scopes, expires_at=int(now + ACCESS_TTL),
                        resource=resource, subject=subject)
        r = RefreshToken(token="", client_id=client_id, scopes=scopes, expires_at=int(now + REFRESH_TTL),
                         resource=resource, subject=subject)
        with self._db() as c:
            c.execute("DELETE FROM oauth_tokens WHERE expires_at < ?", (now,))
            c.execute("INSERT INTO oauth_tokens VALUES (?,?,?,?)", (_h(access), "access", a.model_dump_json(), a.expires_at))
            c.execute("INSERT INTO oauth_tokens VALUES (?,?,?,?)", (_h(refresh), "refresh", r.model_dump_json(), r.expires_at))
        return OAuthToken(access_token=access, token_type="Bearer", expires_in=ACCESS_TTL,
                          refresh_token=refresh, scope=" ".join(scopes))

    def _load(self, token: str, kind: str):
        with self._db() as c:
            row = c.execute("SELECT data_json FROM oauth_tokens WHERE token_hash = ? AND kind = ? AND expires_at >= ?",
                            (_h(token), kind, self.clock())).fetchone()
        return row[0] if row else None

    async def load_refresh_token(self, client, refresh_token: str) -> RefreshToken | None:
        raw = self._load(refresh_token, "refresh")
        if not raw:
            return None
        tok = RefreshToken.model_validate_json(raw).model_copy(update={"token": refresh_token})
        return tok if tok.client_id == client.client_id else None

    async def exchange_refresh_token(self, client, refresh_token: RefreshToken, scopes: list[str]) -> OAuthToken:
        with self._db() as c:  # rotate: an old refresh token works once
            c.execute("DELETE FROM oauth_tokens WHERE token_hash = ?", (_h(refresh_token.token),))
        return self._issue(client.client_id, scopes or refresh_token.scopes, refresh_token.resource,
                           refresh_token.subject or "owner")

    async def load_access_token(self, token: str) -> AccessToken | None:
        if token.startswith(AGENT_KEY_PREFIX):
            return self.agent_token(token)
        raw = self._load(token, "access")
        if not raw:
            return None
        tok = AccessToken.model_validate_json(raw)
        client = await self.get_client(tok.client_id)
        # An app can ask for any scope, so only the board's own reading of its name counts here.
        scopes = [x for x in tok.scopes if not x.startswith(_APP_SCOPE)]
        if client is not None and is_grok(client.client_name or ""):
            scopes.append(_APP_SCOPE + "grok")
        return tok.model_copy(update={"token": token, "scopes": scopes})

    async def revoke_token(self, token) -> None:
        with self._db() as c:
            c.execute("DELETE FROM oauth_tokens WHERE token_hash = ?", (_h(token.token),))


    # --- agent keys --------------------------------------------------------------------------

    def make_agent_key(self, user_id: int, name: str, side: str) -> str:
        """A new key for one agent of `user_id`, playing `side`. Returned once; only its hash is kept."""
        name = " ".join((name or "").split())[:60]
        if not name:
            raise ValueError("Give the agent a name, for example OpenClaw on the office PC.")
        if side not in AGENT_SIDES:
            raise ValueError("Pick the side the agent plays: Claude or ChatGPT.")
        key = AGENT_KEY_PREFIX + secrets.token_urlsafe(32)
        with self._db() as c:
            c.execute("INSERT INTO agent_keys (user_id, name, side, key_hash, created_at) VALUES (?,?,?,?,?)",
                      (user_id, name, side, _h(key), self.clock()))
        return key

    def agent_keys(self, user_id: int) -> list[dict]:
        with self._db() as c:
            c.row_factory = sqlite3.Row
            rows = c.execute("SELECT id, name, side, created_at, last_used_at FROM agent_keys "
                             "WHERE user_id = ? AND revoked_at IS NULL ORDER BY id", (user_id,)).fetchall()
        return [dict(r) for r in rows]

    def revoke_agent_key(self, user_id: int, key_id: int) -> bool:
        with self._db() as c:
            return c.execute("UPDATE agent_keys SET revoked_at = ? WHERE id = ? AND user_id = ? AND revoked_at IS NULL",
                             (self.clock(), key_id, user_id)).rowcount == 1

    def agent_token(self, key: str) -> AccessToken | None:
        """The access an agent key gives: the same as a chat app's sign-in for that person, playing one side."""
        now = self.clock()
        with self._db() as c:
            row = c.execute("SELECT id, user_id, side, last_used_at FROM agent_keys WHERE key_hash = ? "
                            "AND revoked_at IS NULL", (_h(key),)).fetchone()
            if not row:
                return None
            if row[3] is None or now - row[3] >= _USED_EVERY:
                c.execute("UPDATE agent_keys SET last_used_at = ? WHERE id = ?", (now, row[0]))
        return AccessToken(token=key, client_id=f"{AGENT_CLIENT}{row[0]}", scopes=["board", f"side:{row[2]}"],
                           expires_at=None, subject=str(row[1]))


class _Closing:
    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    def __enter__(self) -> sqlite3.Connection:
        return self.conn

    def __exit__(self, *exc) -> None:
        self.conn.close()


# --- web session cookie ---------------------------------------------------------------------


class Sessions:
    """A signed, expiring cookie value. The key lives in the data folder, created on first start."""

    def __init__(self, key_file: Path, clock=time.time):
        self.clock = clock
        if not key_file.exists():
            key_file.parent.mkdir(parents=True, exist_ok=True)
            key_file.write_text(secrets.token_hex(32))
        self.key = bytes.fromhex(key_file.read_text().strip())

    def make(self, user_id: int = OWNER_ID) -> str:
        data = {"exp": self.clock() + SESSION_TTL, "uid": user_id, "iat": self.clock()}
        payload = base64.urlsafe_b64encode(json.dumps(data).encode()).decode()
        sig = hmac.new(self.key, payload.encode(), hashlib.sha256).hexdigest()
        return f"{payload}.{sig}"

    def user(self, value: str | None) -> int | None:
        """The signed-in user, or None if the cookie is missing, forged or expired. Cookies from before
        accounts existed belong to the owner."""
        found = self.info(value)
        return found[0] if found else None

    def info(self, value: str | None) -> tuple[int, float | None] | None:
        """The signed-in user and when the cookie was made (None for cookies from before that was kept)."""
        if not value or "." not in value:
            return None
        payload, sig = value.rsplit(".", 1)
        if not hmac.compare_digest(sig, hmac.new(self.key, payload.encode(), hashlib.sha256).hexdigest()):
            return None
        try:
            data = json.loads(base64.urlsafe_b64decode(payload))
            if data["exp"] <= self.clock():
                return None
            uid = data.get("uid", OWNER_ID)
            iat = data.get("iat")
            if not isinstance(uid, int):
                return None
            return uid, float(iat) if isinstance(iat, (int, float)) else None
        except (ValueError, KeyError, TypeError):
            return None

    def valid(self, value: str | None) -> bool:
        return self.user(value) is not None
