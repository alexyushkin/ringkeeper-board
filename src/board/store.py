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
from typing import TYPE_CHECKING

from board import transitions
from board.grants import Check, Grant
from board.models import Comment, Debate, DebateSettings, Decision, Document, SavedContext, Seat, ToolCall, Turn
from board.transitions import TransitionRefused

if TYPE_CHECKING:
    from board.sleep import Sleep

SCHEMA_VERSION = 5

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
CREATE TABLE IF NOT EXISTS deliveries (
    id INTEGER PRIMARY KEY,
    debate_id TEXT NOT NULL REFERENCES debates(id) ON DELETE CASCADE,
    result_id TEXT NOT NULL,
    target TEXT NOT NULL,
    content TEXT NOT NULL DEFAULT '',
    delivered_at REAL NOT NULL,
    UNIQUE (debate_id, result_id, target)
);
CREATE TABLE IF NOT EXISTS outbox (
    id INTEGER PRIMARY KEY,
    debate_id TEXT NOT NULL REFERENCES debates(id) ON DELETE CASCADE,
    key TEXT NOT NULL UNIQUE,
    result_id TEXT NOT NULL DEFAULT '',
    subject TEXT NOT NULL,
    body TEXT NOT NULL,
    link TEXT NOT NULL DEFAULT '',
    urgent INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL,
    next_try_at REAL NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    last_error TEXT NOT NULL DEFAULT '',
    sent_at REAL
);
CREATE INDEX IF NOT EXISTS outbox_due ON outbox (sent_at, next_try_at);
CREATE TABLE IF NOT EXISTS grants (
    id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL DEFAULT 1,
    debate_id TEXT NOT NULL DEFAULT '',
    client_id TEXT NOT NULL DEFAULT '',
    client TEXT NOT NULL DEFAULT '',
    connection TEXT NOT NULL DEFAULT '',
    connection_name TEXT NOT NULL DEFAULT '',
    environment TEXT NOT NULL DEFAULT '',
    action TEXT NOT NULL,
    scope TEXT NOT NULL DEFAULT 'once',
    state TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT '',
    request_text TEXT NOT NULL DEFAULT '',
    requested_at REAL NOT NULL,
    granted_by TEXT NOT NULL DEFAULT '',
    granted_at REAL,
    note TEXT NOT NULL DEFAULT '',
    decided_turns INTEGER,
    revoked_at REAL,
    revoked_by TEXT NOT NULL DEFAULT '',
    used_at REAL,
    args_hash TEXT NOT NULL DEFAULT '',
    env_from TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS grants_debate ON grants (debate_id, id);
CREATE TABLE IF NOT EXISTS grant_checks (
    id TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL DEFAULT 1,
    debate_id TEXT NOT NULL DEFAULT '',
    grant_id INTEGER,
    client_id TEXT NOT NULL DEFAULT '',
    client TEXT NOT NULL,
    connection TEXT NOT NULL,
    environment TEXT NOT NULL,
    action TEXT NOT NULL,
    args_hash TEXT NOT NULL DEFAULT '',
    allowed INTEGER NOT NULL,
    message TEXT NOT NULL,
    created_at REAL NOT NULL,
    result TEXT NOT NULL DEFAULT '',
    result_error TEXT NOT NULL DEFAULT '',
    result_at REAL
);
CREATE INDEX IF NOT EXISTS grant_checks_debate ON grant_checks (debate_id, created_at);
CREATE TABLE IF NOT EXISTS connection_envs (
    user_id INTEGER NOT NULL DEFAULT 1,
    client_id TEXT NOT NULL,
    connection TEXT NOT NULL,
    environment TEXT NOT NULL,
    first_seen_at REAL NOT NULL,
    changed_at REAL,
    PRIMARY KEY (user_id, client_id, connection)
);
CREATE TABLE IF NOT EXISTS check_keys (
    user_id INTEGER PRIMARY KEY,
    key_hash TEXT NOT NULL UNIQUE,
    made_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS sleeps (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL,
    started_at REAL NOT NULL,
    ended_at REAL NOT NULL,
    woke_at REAL NOT NULL,
    detected_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS sleep_debates (
    sleep_id INTEGER NOT NULL REFERENCES sleeps(id) ON DELETE CASCADE,
    debate_id TEXT NOT NULL REFERENCES debates(id) ON DELETE CASCADE,
    PRIMARY KEY (sleep_id, debate_id)
);
"""

DELIVERY_NOTIFY = "notify"  # the delivery target for the phone notification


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


def _add_v4(conn: sqlite3.Connection, now: float) -> None:
    """Files from schema version 3 and older: task outcome, seat handles, and the two new statuses."""
    debate_cols = {r[1] for r in conn.execute("PRAGMA table_info(debates)")}
    if "outcome" not in debate_cols:
        conn.execute("ALTER TABLE debates ADD COLUMN outcome TEXT NOT NULL DEFAULT ''")
    seat_cols = {r[1] for r in conn.execute("PRAGMA table_info(live_seats)")}
    for col, decl in (("handle", "TEXT"), ("openai_session", "TEXT NOT NULL DEFAULT ''"),
                      ("session_mismatches", "INTEGER NOT NULL DEFAULT 0")):
        if col not in seat_cols:
            conn.execute(f"ALTER TABLE live_seats ADD COLUMN {col} {decl}")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS live_seats_handle ON live_seats (handle) WHERE handle IS NOT NULL")
    turn_cols = {r[1] for r in conn.execute("PRAGMA table_info(turns)")}
    if "superseded" not in turn_cols:
        conn.execute("ALTER TABLE turns ADD COLUMN superseded INTEGER NOT NULL DEFAULT 0")
        # Debates extended before this: their earlier conclusions and sign-offs are superseded.
        for row in conn.execute("SELECT id, settings_json FROM debates").fetchall():
            restart = json.loads(row[1] or "{}").get("restart_at_turn", 0)
            if restart:
                ids = [r[0] for r in conn.execute("SELECT id, kind FROM turns WHERE debate_id = ? ORDER BY id",
                                                   (row[0],)).fetchall()][:restart]
                conn.executemany("UPDATE turns SET superseded = 1 WHERE id = ? AND kind IN ('conclusion', 'signoff')",
                                 [(i,) for i in ids])
    # "failed" used to mean the user pressed Stop; now that is "stopped", and failed is kept for real errors.
    conn.execute("UPDATE debates SET status = 'stopped' WHERE status = 'failed' AND wait_reason = 'Stopped by you.'")
    # Task sessions used "paused" for waiting on the user's approval; usage-limit waits kept the status.
    conn.execute("""UPDATE debates SET status = 'waiting_approval'
                    WHERE mode = 'tasks' AND status = 'paused' AND wait_reason LIKE 'Waiting for your approval%'""")
    conn.execute("""UPDATE debates SET status = 'waiting_limit'
                    WHERE status IN ('open', 'running', 'finalizing') AND limit_waits > 0 AND next_run_at > ?
                    AND wait_reason LIKE '%usage limit%'""", (now,))


_GRANT_COLUMNS = {
    # Not grant columns, but added the same way: when the current lease was taken, and which notifiers already
    # got a queued notification.
    "debates": [("lease_at", "REAL NOT NULL DEFAULT 0")],
    "outbox": [("sent_to", "TEXT NOT NULL DEFAULT ''")],
    "grants": [("client_id", "TEXT NOT NULL DEFAULT ''"), ("args_hash", "TEXT NOT NULL DEFAULT ''"),
               ("env_from", "TEXT NOT NULL DEFAULT ''")],
    "grant_checks": [("client_id", "TEXT NOT NULL DEFAULT ''"), ("args_hash", "TEXT NOT NULL DEFAULT ''"),
                     ("result", "TEXT NOT NULL DEFAULT ''"), ("result_error", "TEXT NOT NULL DEFAULT ''"),
                     ("result_at", "REAL")],
}


def _add_grant_columns(conn: sqlite3.Connection) -> None:
    """Columns a board file from an earlier copy of version 5 (a test build, or one from before sleep handling)
    doesn't have yet."""
    for table, cols in _GRANT_COLUMNS.items():
        have = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
        for name, kind in cols:
            if name not in have:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")


def _add_v5(conn: sqlite3.Connection) -> None:
    """Files from schema version 4 and older: a task session's approval was three fields in its settings. Each
    decision becomes grant rows (one per step the user decided on), a session still waiting gets pending rows, the
    fields go, and so does the never-used allow_writes column."""
    from board.engine import waiting_for_approval

    conn.row_factory = sqlite3.Row
    for row in conn.execute("SELECT * FROM debates WHERE mode = 'tasks'").fetchall():
        raw = json.loads(row["settings_json"] or "{}")
        turns = [Turn(debate_id=r["debate_id"], round=r["round"], author=r["author"], role=r["role"], kind=r["kind"],
                      content=r["content"], open_issues=json.loads(r["open_issues_json"]),
                      sections=json.loads(r["sections_json"]), started_at=r["started_at"],
                      finished_at=r["finished_at"], id=r["id"])
                 for r in conn.execute("SELECT * FROM turns WHERE debate_id = ? ORDER BY id", (row["id"],))]
        idx, word = raw.pop("approval_turn", -1), raw.pop("approval", "")
        decided_at = raw.pop("approval_decided_at", len(turns))
        decision = None
        if word in ("approved", "declined") and 0 <= idx < len(turns):
            res = turns[idx]
            for ask in res.open_issues:
                conn.execute("""INSERT INTO grants (user_id, debate_id, action, state, source, request_text, requested_at,
                                granted_by, granted_at, decided_turns) VALUES (?,?,?,?,?,?,?,?,?,?)""",
                             (row["user_id"], row["id"], ask, "granted" if word == "approved" else "declined",
                              f"turn:{res.id}", ask, res.finished_at, "you on the board page (before grants)",
                              row["updated_at"], decided_at))
            decision = Decision(res.id, word, decided_at)
        if row["status"] == "waiting_approval":
            d = Debate(id=row["id"], title=row["title"], status=row["status"], origin=row["origin"], mode=row["mode"],
                       brief={}, settings=DebateSettings.from_dict(raw), decision=decision)
            pending = waiting_for_approval(d, turns)
            if pending is not None:
                for ask in pending.open_issues:
                    conn.execute("""INSERT INTO grants (user_id, debate_id, action, state, source, request_text,
                                    requested_at) VALUES (?,?,?,'pending',?,?,?)""",
                                 (row["user_id"], row["id"], ask, f"turn:{pending.id}", ask, pending.finished_at))
        conn.execute("UPDATE debates SET settings_json = ? WHERE id = ?", (json.dumps(raw), row["id"]))
    if "allow_writes" in {r[1] for r in conn.execute("PRAGMA table_info(debates)")}:
        conn.execute("ALTER TABLE debates DROP COLUMN allow_writes")
    conn.row_factory = None


def stored_version(path: Path) -> int | None:
    """The schema version a board file was written with: None for a new or empty file, 0 for one older than
    the version marker."""
    if not path.exists() or path.stat().st_size == 0:
        return None
    conn = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True, timeout=30)
    try:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'meta'").fetchone():
            return 0
        row = conn.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()
        return int(row[0]) if row else 0
    finally:
        conn.close()


def backup_board(path: Path, label: str, now: float) -> Path:
    """A consistent copy of the board file (SQLite's own backup, so it includes what's still in the WAL), next
    to it, named for why it was taken."""
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(now))
    dest = path.with_name(f"{path.stem}.{label}-{stamp}{path.suffix}")
    src, dst = sqlite3.connect(path, timeout=30), sqlite3.connect(dest)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    return dest


def new_id() -> str:
    return "d" + secrets.token_hex(4)


def new_handle() -> str:
    """A board-issued key a chat keeps for one side of one debate."""
    return "h-" + secrets.token_hex(5)


class Store:
    """All of the board's data. `scoped(user_id)` gives a view that sees and changes only that user's
    debates and saved contexts; the chat tools and the web page always use one. The unscoped store is for
    the background runner and the command line, which work across users."""

    def __init__(self, path: Path | str, clock=time.time):
        self.path = Path(path)
        self.clock = clock
        self.user_id: int | None = None
        self.backup: Path | None = None
        self.watch = None  # the runner's SleepWatch, when one is running
        self.path.parent.mkdir(parents=True, exist_ok=True)
        version = stored_version(self.path)
        if version is not None and version < SCHEMA_VERSION:
            # Changing an existing board file: keep a copy of it first, so nothing can be lost.
            self.backup = backup_board(self.path, f"before-v{SCHEMA_VERSION}", clock())
            print(f"Updating the board file to version {SCHEMA_VERSION}. A copy of the old file is at {self.backup}",
                  flush=True)
        conn = sqlite3.connect(self.path, timeout=30)
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.executescript(SCHEMA)  # executescript manages its own transaction
            cols = {r[1] for r in conn.execute("PRAGMA table_info(documents)")}
            if "kind" not in cols:  # files from schema version 1
                conn.execute("ALTER TABLE documents ADD COLUMN kind TEXT NOT NULL DEFAULT 'document'")
            _add_users(conn)
            _add_grant_columns(conn)
            _add_v4(conn, clock())
            if version is not None and version < 5:
                _add_v5(conn)
            conn.execute("INSERT OR IGNORE INTO users (id, email, name, created_at) VALUES (?, NULL, 'Owner', ?)",
                         (OWNER_ID, clock()))
            conn.execute("INSERT OR REPLACE INTO meta VALUES ('schema_version', ?)", (str(SCHEMA_VERSION),))
            conn.commit()
        finally:
            conn.close()

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        """One transaction for several changes that must happen together, e.g. storing the sign-off, marking the
        debate done and queueing the notification. Pass the connection as `c=` to the methods below."""
        with self._conn() as c:
            yield c

    @contextmanager
    def _use(self, c: sqlite3.Connection | None) -> Iterator[sqlite3.Connection]:
        if c is not None:
            yield c
        else:
            with self._conn() as conn:
                yield conn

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
                   settings_json, next_run_at, created_at, updated_at, user_id)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (debate.id, debate.title, debate.status, debate.origin, debate.mode,
                 json.dumps(debate.brief), debate.focus, debate.client,
                 json.dumps(debate.settings.to_dict()),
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
            next_run_at=row["next_run_at"],
            wait_reason=row["wait_reason"], failures=row["failures"], limit_waits=row["limit_waits"],
            last_error=row["last_error"], created_at=row["created_at"], updated_at=row["updated_at"],
            outcome=row["outcome"],
        )

    def _with_decision(self, c: sqlite3.Connection, d: Debate) -> Debate:
        if d.mode == "tasks":
            d.decision = self.decision(d.id, c)
        d.asleep = self.asleep_between(d.settings.restarted_at or d.created_at, float("inf"), c=c)
        return d

    def get_debate(self, debate_id: str, c: sqlite3.Connection | None = None) -> Debate | None:
        with self._use(c) as c:
            where, args = self._mine()
            row = c.execute("SELECT * FROM debates WHERE id = ?" + where, (debate_id, *args)).fetchone()
            return self._with_decision(c, self._debate(row)) if row else None

    def list_debates(self, status: str | None = None) -> list[Debate]:
        where, args = self._mine()
        with self._conn() as c:
            if status:
                rows = c.execute("SELECT * FROM debates WHERE status = ?" + where + " ORDER BY created_at DESC",
                                 (status, *args))
            else:
                rows = c.execute("SELECT * FROM debates WHERE 1" + where + " ORDER BY created_at DESC", args)
            return [self._with_decision(c, self._debate(r)) for r in rows.fetchall()]

    def due_debates(self, now: float) -> list[str]:
        with self._conn() as c:
            rows = c.execute(
                """SELECT id FROM debates WHERE status IN ('open','running','finalizing','waiting_limit')
                   AND mode = 'handoff' AND next_run_at <= ? ORDER BY next_run_at""",
                (now,),
            ).fetchall()
        return [r["id"] for r in rows]

    # Status and outcome are not here on purpose: they change only through transition().
    _UPDATABLE = {"title", "mode", "focus", "client", "next_run_at",
                  "wait_reason", "failures", "limit_waits", "last_error"}

    def update_debate(self, debate_id: str, c: sqlite3.Connection | None = None, **fields) -> None:
        bad = set(fields) - self._UPDATABLE - {"settings"}
        if bad:
            raise ValueError(f"cannot update {bad}" + (" (use transition())" if "status" in bad else ""))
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
        with self._use(c) as c:
            cur = c.execute(f"UPDATE debates SET {', '.join(cols)} WHERE id = ?" + where, (*vals, debate_id, *args))
            if cur.rowcount == 0 and self.user_id is not None:
                raise NotYours(f"There is no debate {debate_id}.")

    # --- status changes: the only way a status moves -----------------------------------------

    def transition(self, debate_id: str, trigger: str, to: str | None = None, *, c: sqlite3.Connection | None = None,
                   outcome: str | None = None, **fields) -> str:
        """Move a debate's status through the allowed-transitions table, checked against the status stored
        right now and the trigger's guard, in one transaction with any other `fields`. Returns the new
        status; raises TransitionRefused (plain language) when the table doesn't allow it."""
        where, args = self._mine()
        with self._use(c) as c:
            row = c.execute("SELECT status, mode, settings_json FROM debates WHERE id = ?" + where,
                            (debate_id, *args)).fetchone()
            if row is None:
                raise NotYours(f"There is no debate {debate_id}.")
            target = transitions.check(trigger, row["status"], row["mode"], to)
            guard = transitions.TRIGGERS[trigger].get("guard")
            if guard == "conclusion_and_signoff":
                restart = DebateSettings.from_dict(json.loads(row["settings_json"])).restart_at_turn
                kinds = [r["kind"] for r in c.execute(
                    "SELECT kind FROM turns WHERE debate_id = ? ORDER BY id", (debate_id,)).fetchall()][restart:]
                last_conclusion = max((i for i, k in enumerate(kinds) if k == "conclusion"), default=-1)
                if last_conclusion < 0 or "signoff" not in kinds[last_conclusion + 1:]:
                    raise TransitionRefused("The debate can't be done before its conclusion is signed off or "
                                            "dissented.")
            if guard == "task_outcome" and outcome not in transitions.TASK_OUTCOMES:
                raise TransitionRefused("A task session can only be done when the lead accepted, stopped, or reached "
                                        "the task limit.")
            if "supersede_conclusion" in transitions.TRIGGERS[trigger].get("effects", []):
                # Extending: the earlier conclusion and sign-off stop being the debate's result.
                c.execute("UPDATE turns SET superseded = 1 WHERE debate_id = ? AND kind IN ('conclusion', 'signoff')",
                          (debate_id,))
            self.update_debate(debate_id, c=c, **fields)
            c.execute("UPDATE debates SET status = ?" + (", outcome = ?" if outcome is not None else "") +
                      " WHERE id = ?", (target, *([outcome] if outcome is not None else []), debate_id))
            return target

    def turn_count(self, debate_id: str, c: sqlite3.Connection | None = None) -> int:
        with self._use(c) as c:
            return c.execute("SELECT COUNT(*) FROM turns WHERE debate_id = ?", (debate_id,)).fetchone()[0]

    def status_of(self, debate_id: str, c: sqlite3.Connection | None = None) -> str | None:
        with self._use(c) as c:
            row = c.execute("SELECT status FROM debates WHERE id = ?", (debate_id,)).fetchone()
        return row["status"] if row else None

    # --- per-debate lease: never two turns of one debate at once, even across processes ---

    def acquire_lease(self, debate_id: str, owner: str, seconds: float) -> bool:
        """Take the debate's lease for `seconds` of awake time. A lease taken before the PC slept is still held
        after it wakes: its holder is alive and carries on, so the time asleep doesn't use the lease up."""
        if self.watch is not None:
            self.watch.beat()  # a sleep that just ended is recorded before anyone judges a lease by the clock
        now = self.clock()
        with self._conn() as c:
            row = c.execute("SELECT lease_owner, lease_until, lease_at FROM debates WHERE id = ?",
                            (debate_id,)).fetchone()
            if row is None:
                return False
            if row["lease_owner"] and row["lease_owner"] != owner and row["lease_until"] >= now:
                return False
            if row["lease_owner"] and row["lease_owner"] != owner and row["lease_at"]:
                # Only a sleep this process lived through counts: a holder that died while the board wasn't
                # running ("off") never comes back, so its lease runs out by the clock.
                held = row["lease_until"] - row["lease_at"]
                awake = now - row["lease_at"] - self.asleep_between(row["lease_at"], now, kinds=("asleep",), c=c)
                if awake < held:
                    return False
            c.execute("UPDATE debates SET lease_owner = ?, lease_until = ?, lease_at = ? WHERE id = ?",
                      (owner, now + seconds, now, debate_id))
            return True

    def release_lease(self, debate_id: str, owner: str) -> None:
        with self._conn() as c:
            c.execute("""UPDATE debates SET lease_owner = NULL, lease_until = 0, lease_at = 0
                         WHERE id = ? AND lease_owner = ?""", (debate_id, owner))

    # --- sleeps: time the board's PC was asleep, or the board wasn't running ---------------------

    def heartbeat(self) -> float | None:
        """When the board last saved its heartbeat."""
        with self._conn() as c:
            row = c.execute("SELECT value FROM meta WHERE key = 'heartbeat'").fetchone()
        return float(row["value"]) if row else None

    def save_heartbeat(self, now: float) -> None:
        with self._conn() as c:
            c.execute("INSERT OR REPLACE INTO meta VALUES ('heartbeat', ?)", (repr(now),))

    def record_sleep(self, kind: str, started: float, ended: float, woke: float, public_url: str = "") -> Sleep:
        """Store a sleep, in one transaction with a line for each debate that was running and, when it was long,
        one phone message. A gap that starts just after the last sleep ended (the wall clock catching up late)
        extends that sleep instead of making a second one."""
        from board.sleep import MERGE_WITHIN, NOTIFY_AFTER, Sleep, phone_text

        now = self.clock()
        with self._conn() as c:
            # The same sleep seen again: by a second board process, or as the wall clock catching up late.
            last = c.execute("""SELECT * FROM sleeps WHERE started_at <= ? AND ended_at >= ?
                                ORDER BY id DESC LIMIT 1""", (ended, started - MERGE_WITHIN)).fetchone()
            if last is not None:
                start = min(last["started_at"], started)
                end, wake = max(last["ended_at"], ended), max(last["woke_at"], woke)
                c.execute("UPDATE sleeps SET started_at = ?, ended_at = ?, woke_at = ? WHERE id = ?",
                          (start, end, wake, last["id"]))
                ids = [r[0] for r in c.execute("SELECT debate_id FROM sleep_debates WHERE sleep_id = ?",
                                               (last["id"],))]
                return Sleep(last["id"], last["kind"], start, end, wake, ids, new=False)
            sleep_id = c.execute("""INSERT INTO sleeps (kind, started_at, ended_at, woke_at, detected_at)
                                    VALUES (?,?,?,?,?)""", (kind, started, ended, woke, now)).lastrowid
            ids = [r[0] for r in c.execute("""SELECT id FROM debates
                                              WHERE status IN ('open','running','finalizing','waiting_limit')
                                              ORDER BY created_at""")]
            c.executemany("INSERT INTO sleep_debates (sleep_id, debate_id) VALUES (?, ?)",
                          [(sleep_id, i) for i in ids])
            if ids and woke - started >= NOTIFY_AFTER:
                subject, body = phone_text(kind, started, woke, len(ids))
                self.enqueue(ids[0], f"sleep:{sleep_id}", subject, body, link=f"{public_url}/" if public_url else "",
                             c=c)
        return Sleep(sleep_id, kind, started, ended, woke, ids)

    def asleep_between(self, start: float, end: float, kinds: tuple[str, ...] = ("asleep", "off"),
                       c: sqlite3.Connection | None = None) -> float:
        """Seconds of start..end the board was asleep (or not running)."""
        if end <= start:
            return 0.0
        marks = ",".join("?" * len(kinds))
        with self._use(c) as c:
            rows = c.execute(f"""SELECT started_at, ended_at FROM sleeps WHERE kind IN ({marks})
                                 AND ended_at > ? AND started_at < ?""", (*kinds, start, end)).fetchall()
        total, reach = 0.0, start  # the union of the overlaps, so two records of one sleep never count twice
        for a, b in sorted((max(r["started_at"], start), min(r["ended_at"], end)) for r in rows):
            if b > reach:
                total += b - max(a, reach)
                reach = b
        return total

    def woke_near(self, start: float, end: float, grace: float) -> bool:
        """The board was asleep during start..end, or woke up less than `grace` seconds before start."""
        with self._conn() as c:
            row = c.execute("SELECT 1 FROM sleeps WHERE ended_at >= ? AND started_at <= ? LIMIT 1",
                            (start - grace, end)).fetchone()
        return row is not None

    def sleeps(self, debate_id: str | None = None) -> list[Sleep]:
        """Every sleep, or those a debate was running through, oldest first."""
        from board.sleep import Sleep

        with self._conn() as c:
            if debate_id is None:
                rows = c.execute("SELECT * FROM sleeps ORDER BY id").fetchall()
            else:
                self._guard(c, debate_id)
                rows = c.execute("""SELECT s.* FROM sleeps s JOIN sleep_debates sd ON sd.sleep_id = s.id
                                    WHERE sd.debate_id = ? ORDER BY s.id""", (debate_id,)).fetchall()
        return [Sleep(r["id"], r["kind"], r["started_at"], r["ended_at"], r["woke_at"]) for r in rows]

    def sleep_notes(self, debate_id: str) -> list[tuple[float, str]]:
        """The "Paused while the PC was asleep" lines for a debate's page and transcript."""
        from board.sleep import note_text

        return [(x.started_at, note_text(x.kind, x.started_at, x.woke_at)) for x in self.sleeps(debate_id)]

    # --- documents, turns, comments ------------------------------------------------------

    def documents(self, debate_id: str) -> list[Document]:
        with self._conn() as c:
            self._guard(c, debate_id)
            rows = c.execute("SELECT name, content, kind FROM documents WHERE debate_id = ? ORDER BY id",
                             (debate_id,)).fetchall()
        return [Document(r["name"], r["content"], r["kind"]) for r in rows]

    def add_turn(self, turn: Turn, c: sqlite3.Connection | None = None) -> Turn:
        with self._use(c) as c:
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
                 started_at=r["started_at"], finished_at=r["finished_at"], id=r["id"],
                 superseded=bool(r["superseded"]))
            for r in rows
        ]

    def add_comment(self, debate_id: str, text: str, c: sqlite3.Connection | None = None) -> Comment:
        comment = Comment(debate_id=debate_id, text=text, created_at=self.clock())
        with self._use(c) as c:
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

    def mark_comments_used(self, debate_id: str, turn_id: int, c: sqlite3.Connection | None = None) -> None:
        with self._use(c) as c:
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

    # --- grants and write checks -----------------------------------------------------------

    @staticmethod
    def _grant(r: sqlite3.Row) -> Grant:
        return Grant(id=r["id"], debate_id=r["debate_id"], client_id=r["client_id"], client=r["client"],
                     connection=r["connection"],
                     connection_name=r["connection_name"], environment=r["environment"], action=r["action"],
                     scope="until_revoked" if r["scope"] == "until_revoked" else "once", state=r["state"],
                     source=r["source"], request_text=r["request_text"], requested_at=r["requested_at"],
                     granted_at=r["granted_at"], granted_by=r["granted_by"], note=r["note"],
                     decided_turns=r["decided_turns"], revoked_at=r["revoked_at"], revoked_by=r["revoked_by"],
                     used_at=r["used_at"], args_hash=r["args_hash"], env_from=r["env_from"])

    def add_grant(self, c: sqlite3.Connection | None = None, **f) -> int:
        f.setdefault("requested_at", self.clock())
        cols = ["user_id", *f]
        with self._use(c) as c:
            return c.execute(f"INSERT INTO grants ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
                             (self.owner_id, *f.values())).lastrowid

    def grant(self, grant_id: int, c: sqlite3.Connection | None = None) -> Grant | None:
        where, args = self._mine()
        with self._use(c) as c:
            row = c.execute("SELECT * FROM grants WHERE id = ?" + where, (grant_id, *args)).fetchone()
        return self._grant(row) if row else None

    def grants(self, debate_id: str | None = None, writes: bool = False, c: sqlite3.Connection | None = None) -> list[Grant]:
        """This user's grants, oldest first: one debate's, or all; writes only (a task step has no connection)."""
        where, args = self._mine()
        q = "SELECT * FROM grants WHERE 1" + where
        if debate_id is not None:
            q, args = q + " AND debate_id = ?", (*args, debate_id)
        if writes:
            q += " AND connection != ''"
        with self._use(c) as c:
            return [self._grant(r) for r in c.execute(q + " ORDER BY id", args).fetchall()]

    def update_grant(self, grant_id: int, c: sqlite3.Connection | None = None, **f) -> None:
        with self._use(c) as c:
            c.execute(f"UPDATE grants SET {', '.join(f'{k} = ?' for k in f)} WHERE id = ?", (*f.values(), grant_id))

    def decide_steps(self, debate_id: str, result_turn_id: int, approve: bool, note: str, turns: int,
                     c: sqlite3.Connection | None = None) -> None:
        with self._use(c) as c:
            c.execute("""UPDATE grants SET state = ?, granted_by = 'you on the board page', granted_at = ?, note = ?,
                         decided_turns = ? WHERE debate_id = ? AND source = ? AND state = 'pending'""",
                      ("granted" if approve else "declined", self.clock(), note, turns, debate_id,
                       f"turn:{result_turn_id}"))

    def decision(self, debate_id: str, c: sqlite3.Connection | None = None) -> Decision | None:
        """The user's latest decision on the steps a task result asked for."""
        with self._use(c) as c:
            r = c.execute("""SELECT source, state, decided_turns FROM grants WHERE debate_id = ? AND source LIKE 'turn:%'
                             AND state != 'pending' ORDER BY granted_at DESC, id DESC LIMIT 1""", (debate_id,)).fetchone()
        if r is None:
            return None
        return Decision(int(r["source"][5:]), "approved" if r["state"] == "granted" else "declined",
                        r["decided_turns"] or 0)

    def add_check(self, check: Check, c: sqlite3.Connection | None = None) -> None:
        with self._use(c) as c:
            c.execute("""INSERT INTO grant_checks (id, user_id, debate_id, grant_id, client_id, client, connection,
                         environment, action, args_hash, allowed, message, created_at)
                         VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                      (check.id, self.owner_id, check.debate_id, check.grant_id, check.client_id, check.client,
                       check.connection, check.environment, check.action, check.args_hash, int(check.allowed),
                       check.message, check.created_at))

    def check_row(self, check_id: str, c: sqlite3.Connection | None = None) -> sqlite3.Row | None:
        where, args = self._mine()
        with self._use(c) as c:
            return c.execute("SELECT allowed, result FROM grant_checks WHERE id = ?" + where,
                             (check_id, *args)).fetchone()

    def set_check_result(self, check_id: str, result: str, error: str, c: sqlite3.Connection | None = None) -> None:
        with self._use(c) as c:
            c.execute("UPDATE grant_checks SET result = ?, result_error = ?, result_at = ? WHERE id = ?",
                      (result, error, self.clock(), check_id))

    def connection_env(self, client_id: str, connection: str, c: sqlite3.Connection | None = None) -> str | None:
        """The environment the board first saw for one of Connect's connections (moved only by an approval)."""
        with self._use(c) as c:
            row = c.execute("SELECT environment FROM connection_envs WHERE user_id = ? AND client_id = ? AND "
                            "connection = ?", (self.owner_id, client_id, connection)).fetchone()
        return row["environment"] if row else None

    def pin_connection_env(self, client_id: str, connection: str, env: str, now: float,
                           c: sqlite3.Connection | None = None) -> None:
        with self._use(c) as c:
            c.execute("""INSERT INTO connection_envs (user_id, client_id, connection, environment, first_seen_at)
                         VALUES (?,?,?,?,?) ON CONFLICT (user_id, client_id, connection)
                         DO UPDATE SET environment = excluded.environment, changed_at = excluded.first_seen_at""",
                      (self.owner_id, client_id, connection, env, now))

    def checks(self, debate_id: str | None = None, limit: int = 200) -> list[Check]:
        """One debate's checks, oldest first, or this user's latest checks, newest first."""
        where, args = self._mine()
        with self._conn() as c:
            if debate_id is not None:
                rows = c.execute("SELECT * FROM grant_checks WHERE debate_id = ?" + where +
                                 " ORDER BY created_at, rowid LIMIT ?", (debate_id, *args, limit)).fetchall()
            else:
                rows = c.execute("SELECT * FROM grant_checks WHERE 1" + where +
                                 " ORDER BY created_at DESC, rowid DESC LIMIT ?", (*args, limit)).fetchall()
        return [Check(id=r["id"], debate_id=r["debate_id"], grant_id=r["grant_id"], client_id=r["client_id"],
                      client=r["client"], connection=r["connection"], environment=r["environment"],
                      action=r["action"], args_hash=r["args_hash"], allowed=bool(r["allowed"]), message=r["message"],
                      created_at=r["created_at"], result=r["result"], result_error=r["result_error"],
                      result_at=r["result_at"]) for r in rows]

    def set_check_key(self, key_hash: str) -> None:
        with self._conn() as c:
            c.execute("INSERT OR REPLACE INTO check_keys VALUES (?,?,?)", (self.owner_id, key_hash, self.clock()))

    def check_key_made(self) -> float | None:
        with self._conn() as c:
            row = c.execute("SELECT made_at FROM check_keys WHERE user_id = ?", (self.owner_id,)).fetchone()
        return row["made_at"] if row else None

    def user_for_check_key(self, key_hash: str) -> int | None:
        with self._conn() as c:
            row = c.execute("SELECT user_id FROM check_keys WHERE key_hash = ?", (key_hash,)).fetchone()
        return row["user_id"] if row else None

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
        return {r["author"]: self._seat(r) for r in rows}

    @staticmethod
    def _seat(r: sqlite3.Row) -> Seat:
        return Seat(debate_id=r["debate_id"], author=r["author"], joined_at=r["joined_at"], last_seen=r["last_seen"],
                    project=r["project"], chat=r["chat"], link=r["link"], stand_in=bool(r["stand_in"]),
                    nudged_for=r["nudged_for"], handle=r["handle"] or "", openai_session=r["openai_session"],
                    session_mismatches=r["session_mismatches"])

    def seat_by_handle(self, handle: str) -> Seat | None:
        """The seat a chat's handle belongs to, in any of this user's debates."""
        with self._conn() as c:
            row = c.execute("SELECT * FROM live_seats WHERE handle = ?", ((handle or "").strip(),)).fetchone()
            if row is None:
                return None
            self._guard(c, row["debate_id"])
        return self._seat(row)

    def issue_handle(self, debate_id: str, author: str, c: sqlite3.Connection | None = None) -> str:
        """A new handle for this side: whoever takes the side now holds the debate's results for it."""
        handle = new_handle()
        self.set_seat(debate_id, author, c=c, handle=handle)
        return handle

    _SEAT_FIELDS = {"joined_at", "last_seen", "project", "chat", "link", "stand_in", "nudged_for", "handle",
                    "openai_session", "session_mismatches"}

    def set_seat(self, debate_id: str, author: str, c: sqlite3.Connection | None = None, **fields) -> None:
        bad = set(fields) - self._SEAT_FIELDS
        if bad:
            raise ValueError(f"cannot set {bad}")
        with self._use(c) as c:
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
                                AND status IN ('open','running','finalizing','waiting_limit')""" + where, args).fetchall()
        return [r["id"] for r in rows]

    # --- deliveries: each result reaches each target once ---------------------------------------

    def record_delivery(self, debate_id: str, result_id: str, target: str, content: str = "",
                        c: sqlite3.Connection | None = None) -> bool:
        """Note that `result_id` reached `target` (a seat handle, or "notify" for the phone). Returns True the
        first time only; later calls change nothing, so delivering again is harmless."""
        with self._use(c) as c:
            cur = c.execute("""INSERT OR IGNORE INTO deliveries (debate_id, result_id, target, content, delivered_at)
                               VALUES (?,?,?,?,?)""", (debate_id, result_id, target, content, self.clock()))
            return cur.rowcount == 1

    def deliveries(self, debate_id: str) -> list[dict]:
        with self._conn() as c:
            self._guard(c, debate_id)
            rows = c.execute("SELECT * FROM deliveries WHERE debate_id = ? ORDER BY id", (debate_id,)).fetchall()
        return [dict(r) for r in rows]

    # --- the notification outbox: written with the change it announces, sent until it goes through ------

    def enqueue(self, debate_id: str, key: str, subject: str, body: str, link: str = "", urgent: bool = False,
                result_id: str = "", c: sqlite3.Connection | None = None) -> bool:
        """Queue a notification once per key. Returns False when that key was already queued."""
        now = self.clock()
        with self._use(c) as c:
            cur = c.execute("""INSERT OR IGNORE INTO outbox (debate_id, key, result_id, subject, body, link, urgent,
                               created_at, next_try_at) VALUES (?,?,?,?,?,?,?,?,?)""",
                            (debate_id, key, result_id, subject, body, link, int(urgent), now, now))
            return cur.rowcount == 1

    def due_outbox(self, now: float) -> list[dict]:
        with self._conn() as c:
            rows = c.execute("SELECT * FROM outbox WHERE sent_at IS NULL AND next_try_at <= ? ORDER BY id",
                             (now,)).fetchall()
        return [dict(r) for r in rows]

    def claim_outbox(self, item_id: int, now: float, hold: float = 120) -> bool:
        """Take one queued notification to send, so two senders never send the same one."""
        with self._conn() as c:
            cur = c.execute("UPDATE outbox SET next_try_at = ? WHERE id = ? AND sent_at IS NULL AND next_try_at <= ?",
                            (now + hold, item_id, now))
            return cur.rowcount == 1

    def outbox_sent(self, item: dict) -> None:
        with self._conn() as c:
            c.execute("UPDATE outbox SET sent_at = ?, attempts = attempts + 1, last_error = '' WHERE id = ?",
                      (self.clock(), item["id"]))
            self.record_delivery(item["debate_id"], item["result_id"] or item["key"], DELIVERY_NOTIFY, item["subject"], c=c)

    def outbox_failed(self, item: dict, error: str, retry_in: float, sent_to: str | None = None) -> None:
        """A send that didn't fully go through. `sent_to` names the notifiers that did get it, so the retry
        goes only to the others."""
        with self._conn() as c:
            c.execute("""UPDATE outbox SET attempts = attempts + 1, last_error = ?, next_try_at = ?,
                         sent_to = COALESCE(?, sent_to) WHERE id = ?""",
                      (error[:300], self.clock() + retry_in, sent_to, item["id"]))

    def retry_outbox_now(self) -> None:
        with self._conn() as c:
            c.execute("UPDATE outbox SET next_try_at = ? WHERE sent_at IS NULL", (self.clock(),))

    def outbox(self, debate_id: str) -> list[dict]:
        with self._conn() as c:
            rows = c.execute("SELECT * FROM outbox WHERE debate_id = ? ORDER BY id", (debate_id,)).fetchall()
        return [dict(r) for r in rows]
