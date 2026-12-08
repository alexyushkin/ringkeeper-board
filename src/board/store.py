"""SQLite storage: one file, WAL mode. Every method opens a short transaction, so the web
server, the runner and the CLI can share the file safely."""

from __future__ import annotations

import copy
import json
import secrets
import sqlite3
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from board.models import Comment, Debate, DebateSettings, Document, SavedContext, Seat, ToolCall, Turn

SCHEMA_VERSION = 3

# Every row belongs to one user. A self-hosted board has a single user, the owner, with id 1; rows from
# before accounts existed belong to the owner too.
OWNER_ID = 1


class NotYours(LookupError):
    """A debate or saved context that doesn't exist for this user (it may belong to someone else)."""


SAVED_CONTEXTS = """
CREATE TABLE IF NOT EXISTS saved_contexts (
    id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL DEFAULT 1,
    app TEXT NOT NULL,
    key TEXT NOT NULL,
    name TEXT NOT NULL,
    project TEXT NOT NULL DEFAULT '',
    chat TEXT NOT NULL DEFAULT '',
    summary TEXT NOT NULL,
    key_points_json TEXT NOT NULL DEFAULT '[]',
    decisions_json TEXT NOT NULL DEFAULT '[]',
    open_questions_json TEXT NOT NULL DEFAULT '[]',
    documents_json TEXT NOT NULL DEFAULT '[]',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    UNIQUE (user_id, app, key)
);
"""

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY,
    email TEXT UNIQUE,
    name TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS debates (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    status TEXT NOT NULL,
    origin TEXT NOT NULL,
    mode TEXT NOT NULL DEFAULT 'handoff',
    brief_json TEXT NOT NULL,
    focus TEXT NOT NULL DEFAULT '',
    client TEXT,
    settings_json TEXT NOT NULL DEFAULT '{}',
    allow_writes INTEGER NOT NULL DEFAULT 0,
    next_run_at REAL NOT NULL DEFAULT 0,
    wait_reason TEXT NOT NULL DEFAULT '',
    failures INTEGER NOT NULL DEFAULT 0,
    limit_waits INTEGER NOT NULL DEFAULT 0,
    last_error TEXT NOT NULL DEFAULT '',
    lease_owner TEXT,
    lease_until REAL NOT NULL DEFAULT 0,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    user_id INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS debates_due ON debates (status, next_run_at);
CREATE TABLE IF NOT EXISTS documents (
    id INTEGER PRIMARY KEY,
    debate_id TEXT NOT NULL REFERENCES debates(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    content TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'document'
);
""" + SAVED_CONTEXTS + """
CREATE TABLE IF NOT EXISTS live_seats (
    debate_id TEXT NOT NULL REFERENCES debates(id) ON DELETE CASCADE,
    author TEXT NOT NULL,
    joined_at REAL,
    last_seen REAL,
    project TEXT NOT NULL DEFAULT '',
    chat TEXT NOT NULL DEFAULT '',
    link TEXT NOT NULL DEFAULT '',
    stand_in INTEGER NOT NULL DEFAULT 0,
    nudged_for INTEGER NOT NULL DEFAULT -1,
    PRIMARY KEY (debate_id, author)
);
CREATE TABLE IF NOT EXISTS turns (
    id INTEGER PRIMARY KEY,
    debate_id TEXT NOT NULL REFERENCES debates(id) ON DELETE CASCADE,
    round INTEGER NOT NULL,
    author TEXT NOT NULL,
    role TEXT NOT NULL,
    kind TEXT NOT NULL,
    content TEXT NOT NULL,
    agree INTEGER,
    open_issues_json TEXT NOT NULL DEFAULT '[]',
    sections_json TEXT NOT NULL DEFAULT '{}',
    tool_log_json TEXT NOT NULL DEFAULT '[]',
    log_path TEXT,
    started_at REAL NOT NULL,
    finished_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS turns_debate ON turns (debate_id, id);
CREATE TABLE IF NOT EXISTS comments (
    id INTEGER PRIMARY KEY,
    debate_id TEXT NOT NULL REFERENCES debates(id) ON DELETE CASCADE,
    text TEXT NOT NULL,
    created_at REAL NOT NULL,
    used_in_turn INTEGER
);
CREATE TABLE IF NOT EXISTS tool_calls (
    id INTEGER PRIMARY KEY,
    debate_id TEXT NOT NULL REFERENCES debates(id) ON DELETE CASCADE,
    round INTEGER NOT NULL,
    author TEXT NOT NULL,
    client TEXT NOT NULL,
    tool TEXT NOT NULL,
    args_summary TEXT NOT NULL,
    result_summary TEXT NOT NULL,
    allowed INTEGER NOT NULL,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS relay_tokens (
    token TEXT PRIMARY KEY,
    debate_id TEXT NOT NULL REFERENCES debates(id) ON DELETE CASCADE,
    round INTEGER NOT NULL,
    author TEXT NOT NULL,
    expires_at REAL NOT NULL
);
"""


def _add_users(conn: sqlite3.Connection) -> None:
    """Files from schema version 2 and older: give debates and saved contexts an owner."""
    if "user_id" not in {r[1] for r in conn.execute("PRAGMA table_info(debates)")}:
        conn.execute(f"ALTER TABLE debates ADD COLUMN user_id INTEGER NOT NULL DEFAULT {OWNER_ID}")
    if "user_id" not in {r[1] for r in conn.execute("PRAGMA table_info(saved_contexts)")}:
        # The unique name rule now holds per user, and SQLite can't change a constraint in place.
        cols = ("id, app, key, name, project, chat, summary, key_points_json, decisions_json, "
                "open_questions_json, documents_json, created_at, updated_at")
        conn.execute("ALTER TABLE saved_contexts RENAME TO saved_contexts_v2")
        conn.execute(SAVED_CONTEXTS)
        conn.execute(f"INSERT INTO saved_contexts ({cols}) SELECT {cols} FROM saved_contexts_v2")
        conn.execute("DROP TABLE saved_contexts_v2")
    conn.execute("CREATE INDEX IF NOT EXISTS debates_user ON debates (user_id, created_at)")


def new_id() -> str:
    return "d" + secrets.token_hex(4)


class Store:
    """All of the board's data. `scoped(user_id)` gives a view that sees and changes only that user's
    debates and saved contexts; the chat tools and the web page always use one. The unscoped store is for
    the background runner and the command line, which work across users."""

    def __init__(self, path: Path | str, clock=time.time):
        self.path = Path(path)
        self.clock = clock
        self.user_id: int | None = None
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.path, timeout=30)
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.executescript(SCHEMA)  # executescript manages its own transaction
            cols = {r[1] for r in conn.execute("PRAGMA table_info(documents)")}
            if "kind" not in cols:  # files from schema version 1
                conn.execute("ALTER TABLE documents ADD COLUMN kind TEXT NOT NULL DEFAULT 'document'")
            _add_users(conn)
            conn.execute("INSERT OR IGNORE INTO users (id, email, name, created_at) VALUES (?, NULL, 'Owner', ?)",
                         (OWNER_ID, clock()))
            conn.execute("INSERT OR REPLACE INTO meta VALUES ('schema_version', ?)", (str(SCHEMA_VERSION),))
            conn.commit()
        finally:
            conn.close()

    @contextmanager
    def _conn(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        try:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("PRAGMA busy_timeout=30000")
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise
        finally:
            conn.close()

    # --- users and scoping ----------------------------------------------------------------

    def scoped(self, user_id: int) -> Store:
        view = copy.copy(self)
        view.user_id = user_id
        return view

    @property
    def owner_id(self) -> int:
        """The user new rows belong to: the scoped user, or the owner for the runner and command line."""
        return OWNER_ID if self.user_id is None else self.user_id

    def _mine(self) -> tuple[str, tuple]:
        return ("", ()) if self.user_id is None else (" AND user_id = ?", (self.user_id,))

    def _guard(self, c: sqlite3.Connection, debate_id: str) -> None:
        if self.user_id is None:
            return
        if not c.execute("SELECT 1 FROM debates WHERE id = ? AND user_id = ?", (debate_id, self.user_id)).fetchone():
            raise NotYours(f"There is no debate {debate_id}.")

    def user_for_email(self, email: str, name: str = "") -> int:
        """The user with this sign-in email, created on first sign-in."""
        email = email.strip().lower()
        with self._conn() as c:
            row = c.execute("SELECT id FROM users WHERE email = ?", (email,)).fetchone()
            if row:
                if name:
                    c.execute("UPDATE users SET name = ? WHERE id = ?", (name, row["id"]))
                return row["id"]
            return c.execute("INSERT INTO users (email, name, created_at) VALUES (?,?,?)",
                             (email, name, self.clock())).lastrowid

    def user(self, user_id: int) -> dict | None:
        with self._conn() as c:
            row = c.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        return dict(row) if row else None

    # --- debates -------------------------------------------------------------------------

    def create_debate(self, debate: Debate, documents: list[Document] | None = None) -> Debate:
        now = self.clock()
        debate.created_at = debate.updated_at = now
        with self._conn() as c:
            c.execute(
                """INSERT INTO debates (id, title, status, origin, mode, brief_json, focus, client,
                   settings_json, allow_writes, next_run_at, created_at, updated_at, user_id)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (debate.id, debate.title, debate.status, debate.origin, debate.mode,
                 json.dumps(debate.brief), debate.focus, debate.client,
                 json.dumps(debate.settings.to_dict()), int(debate.allow_writes),
                 debate.next_run_at, now, now, self.owner_id),
            )
            for doc in documents or []:
                c.execute("INSERT INTO documents (debate_id, name, content, kind) VALUES (?,?,?,?)",
                          (debate.id, doc.name, doc.content, doc.kind))
        return debate

    @staticmethod
    def _debate(row: sqlite3.Row) -> Debate:
        return Debate(
            id=row["id"], title=row["title"], status=row["status"], origin=row["origin"],
            mode=row["mode"], brief=json.loads(row["brief_json"]), focus=row["focus"],
            client=row["client"], settings=DebateSettings.from_dict(json.loads(row["settings_json"])),
            allow_writes=bool(row["allow_writes"]), next_run_at=row["next_run_at"],
            wait_reason=row["wait_reason"], failures=row["failures"], limit_waits=row["limit_waits"],
            last_error=row["last_error"], created_at=row["created_at"], updated_at=row["updated_at"],
        )

    def get_debate(self, debate_id: str) -> Debate | None:
        with self._conn() as c:
            where, args = self._mine()
            row = c.execute("SELECT * FROM debates WHERE id = ?" + where, (debate_id, *args)).fetchone()
        return self._debate(row) if row else None

    def list_debates(self, status: str | None = None) -> list[Debate]:
        where, args = self._mine()
        with self._conn() as c:
            if status:
                rows = c.execute("SELECT * FROM debates WHERE status = ?" + where + " ORDER BY created_at DESC",
                                 (status, *args))
            else:
                rows = c.execute("SELECT * FROM debates WHERE 1" + where + " ORDER BY created_at DESC", args)
            return [self._debate(r) for r in rows.fetchall()]

    def due_debates(self, now: float) -> list[str]:
        with self._conn() as c:
            rows = c.execute(
                """SELECT id FROM debates WHERE status IN ('open','running','finalizing')
                   AND mode = 'handoff' AND next_run_at <= ? ORDER BY next_run_at""",
                (now,),
            ).fetchall()
        return [r["id"] for r in rows]

    _UPDATABLE = {"title", "status", "mode", "focus", "client", "allow_writes", "next_run_at",
                  "wait_reason", "failures", "limit_waits", "last_error"}

    def update_debate(self, debate_id: str, **fields) -> None:
        bad = set(fields) - self._UPDATABLE - {"settings"}
        if bad:
            raise ValueError(f"cannot update {bad}")
        cols, vals = [], []
        for k, v in fields.items():
            if k == "settings":
                cols.append("settings_json = ?")
                vals.append(json.dumps(v.to_dict()))
            else:
                cols.append(f"{k} = ?")
                vals.append(int(v) if isinstance(v, bool) else v)
        cols.append("updated_at = ?")
        vals.append(self.clock())
        where, args = self._mine()
        with self._conn() as c:
            cur = c.execute(f"UPDATE debates SET {', '.join(cols)} WHERE id = ?" + where, (*vals, debate_id, *args))
            if cur.rowcount == 0 and self.user_id is not None:
                raise NotYours(f"There is no debate {debate_id}.")

    # --- per-debate lease: never two turns of one debate at once, even across processes ---

    def acquire_lease(self, debate_id: str, owner: str, seconds: float) -> bool:
        now = self.clock()
        with self._conn() as c:
            cur = c.execute(
                """UPDATE debates SET lease_owner = ?, lease_until = ?
                   WHERE id = ? AND (lease_until < ? OR lease_owner = ?)""",
                (owner, now + seconds, debate_id, now, owner),
            )
            return cur.rowcount == 1

    def release_lease(self, debate_id: str, owner: str) -> None:
        with self._conn() as c:
            c.execute("UPDATE debates SET lease_owner = NULL, lease_until = 0 WHERE id = ? AND lease_owner = ?",
                      (debate_id, owner))

    # --- documents, turns, comments ------------------------------------------------------

    def documents(self, debate_id: str) -> list[Document]:
        with self._conn() as c:
            self._guard(c, debate_id)
            rows = c.execute("SELECT name, content, kind FROM documents WHERE debate_id = ? ORDER BY id",
                             (debate_id,)).fetchall()
        return [Document(r["name"], r["content"], r["kind"]) for r in rows]

    def add_turn(self, turn: Turn) -> Turn:
        with self._conn() as c:
            self._guard(c, turn.debate_id)
            cur = c.execute(
                """INSERT INTO turns (debate_id, round, author, role, kind, content, agree,
                   open_issues_json, sections_json, tool_log_json, log_path, started_at, finished_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (turn.debate_id, turn.round, turn.author, turn.role, turn.kind, turn.content,
                 None if turn.agree is None else int(turn.agree), json.dumps(turn.open_issues),
                 json.dumps(turn.sections), json.dumps(turn.tool_log), turn.log_path,
                 turn.started_at, turn.finished_at),
            )
            turn.id = cur.lastrowid
        return turn

    def turns(self, debate_id: str) -> list[Turn]:
        with self._conn() as c:
            self._guard(c, debate_id)
            rows = c.execute("SELECT * FROM turns WHERE debate_id = ? ORDER BY id", (debate_id,)).fetchall()
        return [
            Turn(debate_id=r["debate_id"], round=r["round"], author=r["author"], role=r["role"],
                 kind=r["kind"], content=r["content"],
                 agree=None if r["agree"] is None else bool(r["agree"]),
                 open_issues=json.loads(r["open_issues_json"]), sections=json.loads(r["sections_json"]),
                 tool_log=json.loads(r["tool_log_json"]), log_path=r["log_path"],
                 started_at=r["started_at"], finished_at=r["finished_at"], id=r["id"])
            for r in rows
        ]

    def add_comment(self, debate_id: str, text: str) -> Comment:
        comment = Comment(debate_id=debate_id, text=text, created_at=self.clock())
        with self._conn() as c:
            self._guard(c, debate_id)
            comment.id = c.execute("INSERT INTO comments (debate_id, text, created_at) VALUES (?,?,?)",
                                   (debate_id, text, comment.created_at)).lastrowid
        return comment

    def comments(self, debate_id: str) -> list[Comment]:
        with self._conn() as c:
            self._guard(c, debate_id)
            rows = c.execute("SELECT * FROM comments WHERE debate_id = ? ORDER BY id", (debate_id,)).fetchall()
        return [Comment(debate_id=r["debate_id"], text=r["text"], created_at=r["created_at"],
                        used_in_turn=r["used_in_turn"], id=r["id"]) for r in rows]

    def mark_comments_used(self, debate_id: str, turn_id: int) -> None:
        with self._conn() as c:
            self._guard(c, debate_id)
            c.execute("UPDATE comments SET used_in_turn = ? WHERE debate_id = ? AND used_in_turn IS NULL",
                      (turn_id, debate_id))

    # --- tool calls and relay tokens -----------------------------------------------------

    def add_tool_call(self, call: ToolCall) -> None:
        with self._conn() as c:
            self._guard(c, call.debate_id)
            c.execute(
                """INSERT INTO tool_calls (debate_id, round, author, client, tool, args_summary,
                   result_summary, allowed, created_at) VALUES (?,?,?,?,?,?,?,?,?)""",
                (call.debate_id, call.round, call.author, call.client, call.tool, call.args_summary,
                 call.result_summary, int(call.allowed), call.created_at),
            )

    def tool_calls(self, debate_id: str) -> list[ToolCall]:
        with self._conn() as c:
            self._guard(c, debate_id)
            rows = c.execute("SELECT * FROM tool_calls WHERE debate_id = ? ORDER BY id", (debate_id,)).fetchall()
        return [ToolCall(debate_id=r["debate_id"], round=r["round"], author=r["author"], client=r["client"],
                         tool=r["tool"], args_summary=r["args_summary"], result_summary=r["result_summary"],
                         allowed=bool(r["allowed"]), created_at=r["created_at"], id=r["id"]) for r in rows]

    def issue_relay_token(self, debate_id: str, round_: int, author: str, seconds: float) -> str:
        token = "rbt_" + secrets.token_urlsafe(24)
        with self._conn() as c:
            c.execute("DELETE FROM relay_tokens WHERE expires_at < ?", (self.clock(),))
            c.execute("INSERT INTO relay_tokens VALUES (?,?,?,?,?)",
                      (token, debate_id, round_, author, self.clock() + seconds))
        return token

    def revoke_relay_token(self, token: str) -> None:
        with self._conn() as c:
            c.execute("DELETE FROM relay_tokens WHERE token = ?", (token,))

    def check_relay_token(self, token: str) -> tuple[str, int, str] | None:
        with self._conn() as c:
            row = c.execute("SELECT * FROM relay_tokens WHERE token = ? AND expires_at >= ?",
                            (token, self.clock())).fetchone()
        return (row["debate_id"], row["round"], row["author"]) if row else None

    # --- saved contexts ------------------------------------------------------------------

    @staticmethod
    def context_key(name: str) -> str:
        return " ".join(name.lower().split())

    @staticmethod
    def _context(r: sqlite3.Row) -> SavedContext:
        return SavedContext(
            id=r["id"], name=r["name"], app=r["app"], project=r["project"], chat=r["chat"], summary=r["summary"],
            key_points=json.loads(r["key_points_json"]), decisions=json.loads(r["decisions_json"]),
            open_questions=json.loads(r["open_questions_json"]),
            documents=[Document(d["name"], d["content"], "document") for d in json.loads(r["documents_json"])],
            created_at=r["created_at"], updated_at=r["updated_at"])

    def save_context(self, ctx: SavedContext) -> tuple[SavedContext, bool]:
        """Insert, or replace the one with the same name saved from the same app. Returns (saved, replaced)."""
        now = self.clock()
        key = self.context_key(ctx.name)
        values = (ctx.name, ctx.project, ctx.chat, ctx.summary, json.dumps(ctx.key_points),
                  json.dumps(ctx.decisions), json.dumps(ctx.open_questions),
                  json.dumps([{"name": d.name, "content": d.content} for d in ctx.documents]))
        with self._conn() as c:
            old = c.execute("SELECT id, created_at FROM saved_contexts WHERE user_id = ? AND app = ? AND key = ?",
                            (self.owner_id, ctx.app, key)).fetchone()
            if old:
                c.execute("""UPDATE saved_contexts SET name=?, project=?, chat=?, summary=?, key_points_json=?,
                             decisions_json=?, open_questions_json=?, documents_json=?, updated_at=? WHERE id=?""",
                          (*values, now, old["id"]))
                ctx.id, ctx.created_at = old["id"], old["created_at"]
            else:
                ctx.id = c.execute(
                    """INSERT INTO saved_contexts (name, project, chat, summary, key_points_json, decisions_json,
                       open_questions_json, documents_json, app, key, created_at, updated_at, user_id)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (*values, ctx.app, key, now, now, self.owner_id)).lastrowid
                ctx.created_at = now
        ctx.updated_at = now
        return ctx, old is not None

    def list_contexts(self) -> list[SavedContext]:
        where, args = self._mine()
        with self._conn() as c:
            rows = c.execute("SELECT * FROM saved_contexts WHERE 1" + where + " ORDER BY updated_at DESC, id DESC",
                             args).fetchall()
        return [self._context(r) for r in rows]

    def contexts_named(self, name: str) -> list[SavedContext]:
        where, args = self._mine()
        with self._conn() as c:
            rows = c.execute("SELECT * FROM saved_contexts WHERE key = ?" + where + " ORDER BY updated_at DESC",
                             (self.context_key(name), *args)).fetchall()
        return [self._context(r) for r in rows]

    def get_context(self, context_id: int) -> SavedContext | None:
        where, args = self._mine()
        with self._conn() as c:
            row = c.execute("SELECT * FROM saved_contexts WHERE id = ?" + where, (context_id, *args)).fetchone()
        return self._context(row) if row else None

    def delete_context(self, context_id: int) -> bool:
        where, args = self._mine()
        with self._conn() as c:
            return c.execute("DELETE FROM saved_contexts WHERE id = ?" + where, (context_id, *args)).rowcount == 1

    # --- live debates: which chat holds each side ----------------------------------------

    def seats(self, debate_id: str) -> dict[str, Seat]:
        with self._conn() as c:
            self._guard(c, debate_id)
            rows = c.execute("SELECT * FROM live_seats WHERE debate_id = ?", (debate_id,)).fetchall()
        return {r["author"]: Seat(debate_id=r["debate_id"], author=r["author"], joined_at=r["joined_at"],
                                  last_seen=r["last_seen"], project=r["project"], chat=r["chat"], link=r["link"],
                                  stand_in=bool(r["stand_in"]), nudged_for=r["nudged_for"]) for r in rows}

    _SEAT_FIELDS = {"joined_at", "last_seen", "project", "chat", "link", "stand_in", "nudged_for"}

    def set_seat(self, debate_id: str, author: str, **fields) -> None:
        bad = set(fields) - self._SEAT_FIELDS
        if bad:
            raise ValueError(f"cannot set {bad}")
        with self._conn() as c:
            self._guard(c, debate_id)
            c.execute("INSERT OR IGNORE INTO live_seats (debate_id, author) VALUES (?, ?)", (debate_id, author))
            if fields:
                cols = ", ".join(f"{k} = ?" for k in fields)
                vals = [int(v) if isinstance(v, bool) else v for v in fields.values()]
                c.execute(f"UPDATE live_seats SET {cols} WHERE debate_id = ? AND author = ?",
                          (*vals, debate_id, author))

    def live_debates(self) -> list[str]:
        with self._conn() as c:
            where, args = self._mine()
            rows = c.execute("""SELECT id FROM debates WHERE mode IN ('live', 'tasks')
                                AND status IN ('open','running','finalizing')""" + where, args).fetchall()
        return [r["id"] for r in rows]
