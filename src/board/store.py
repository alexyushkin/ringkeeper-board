"""SQLite storage: one file, WAL mode. Every method opens a short transaction, so the web
server, the runner and the CLI can share the file safely."""

from __future__ import annotations

import copy
import functools
import json
import secrets
import sqlite3
import time
from collections.abc import Iterator
from contextlib import contextmanager, nullcontext
from pathlib import Path
from typing import TYPE_CHECKING

from board import transitions
from board.grants import Check, Grant
from board.direct import Direct, can_direct, default_direct, to_direct
from board.models import (Comment, Debate, DebateSettings, Decision, Document, SavedContext, Seat, SharedFile,
                          ToolCall, Turn)
from board.several import Task
from board.transitions import TransitionRefused

if TYPE_CHECKING:
    from board.sleep import Sleep

SCHEMA_VERSION = 13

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
    client_id INTEGER,
    UNIQUE (user_id, app, key)
);
"""

# The programs on the user's computer, each key kept only as a hash. kind worker: tied to one seat of one session.
# kind runner: tied to one project, and to no session. A worker's key with a project is for a seat of its saved setup: seat_key is
# that seat's id, and it goes on from session to session.
WORKER_KEYS = """
CREATE TABLE IF NOT EXISTS worker_keys (
    id INTEGER PRIMARY KEY,
    debate_id TEXT REFERENCES debates(id) ON DELETE CASCADE,
    seat_key TEXT NOT NULL,
    key_hash TEXT NOT NULL UNIQUE,
    created_at REAL NOT NULL,
    revoked_at REAL,
    instance TEXT NOT NULL DEFAULT '',
    lease_until REAL NOT NULL DEFAULT 0,
    seen_at REAL,
    state TEXT NOT NULL DEFAULT '',
    until REAL,
    kind TEXT NOT NULL DEFAULT 'worker',
    project_id INTEGER
);
"""

SCHEMA = WORKER_KEYS + """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY,
    email TEXT UNIQUE,
    name TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    last_seen_at REAL,
    signed_out_at REAL,
    notify TEXT NOT NULL DEFAULT 'all'
);
CREATE TABLE IF NOT EXISTS clients (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    key TEXT NOT NULL UNIQUE,
    connect_id TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS memberships (
    id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id),
    client_id INTEGER NOT NULL REFERENCES clients(id),
    role TEXT NOT NULL,
    invited_by INTEGER,
    invited_at REAL NOT NULL,
    removed_at REAL,
    removed_by INTEGER
);
CREATE INDEX IF NOT EXISTS memberships_user ON memberships (user_id, client_id);
CREATE TABLE IF NOT EXISTS invites (
    id INTEGER PRIMARY KEY,
    token_hash TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL,
    email TEXT NOT NULL,
    client_id INTEGER,
    role TEXT NOT NULL DEFAULT '',
    invited_by INTEGER,
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL,
    used_at REAL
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
    user_id INTEGER NOT NULL DEFAULT 1,
    client_id INTEGER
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
    used_in_turn INTEGER,
    author_id INTEGER,
    author_role TEXT NOT NULL DEFAULT '',
    addressed_to TEXT NOT NULL DEFAULT 'both',
    mentions_json TEXT NOT NULL DEFAULT '[]',
    read_by_claude_turn INTEGER,
    read_by_gpt_turn INTEGER,
    answered_turn INTEGER,
    shown_claude_at REAL,
    shown_gpt_at REAL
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
    sent_at REAL,
    sent_to TEXT NOT NULL DEFAULT '',
    to_user INTEGER,
    channel TEXT NOT NULL DEFAULT 'phone'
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
    env_from TEXT NOT NULL DEFAULT '',
    granted_by_user INTEGER,
    revoked_by_user INTEGER,
    revoke_reason TEXT NOT NULL DEFAULT ''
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
-- Shared files (version 7): each version is a row; its bytes are a blob kept in 1 MB pieces, shared by copies.
CREATE TABLE IF NOT EXISTS file_blobs (
    id INTEGER PRIMARY KEY,
    size INTEGER NOT NULL,
    chunks INTEGER NOT NULL,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS file_chunks (
    blob_id INTEGER NOT NULL,
    n INTEGER NOT NULL,
    data BLOB NOT NULL,
    PRIMARY KEY (blob_id, n)
);
CREATE TABLE IF NOT EXISTS files (
    id INTEGER PRIMARY KEY,
    owner_kind TEXT NOT NULL,
    owner_id TEXT NOT NULL,
    name TEXT NOT NULL,
    key TEXT NOT NULL,
    version INTEGER NOT NULL,
    kind TEXT NOT NULL,
    mime TEXT NOT NULL,
    size INTEGER NOT NULL,
    blob_id INTEGER,
    url TEXT NOT NULL DEFAULT '',
    created_by TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    from_context TEXT NOT NULL DEFAULT '',
    UNIQUE (owner_kind, owner_id, key, version)
);
CREATE INDEX IF NOT EXISTS files_owner ON files (owner_kind, owner_id, key, version);
-- Projects (version 11): the actions of each, which list the Owner put them in, and every change to that.
CREATE TABLE IF NOT EXISTS projects (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    client_id INTEGER,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS project_actions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    place TEXT NOT NULL,
    command TEXT NOT NULL DEFAULT '',
    list TEXT NOT NULL DEFAULT 'ask',
    changed_by TEXT NOT NULL DEFAULT '',
    changed_at REAL NOT NULL,
    removed_at REAL,
    UNIQUE (project_id, place, name)
);
CREATE TABLE IF NOT EXISTS project_changes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    at REAL NOT NULL,
    by TEXT NOT NULL,
    what TEXT NOT NULL
);
-- One row per step a worker posted, so the same answer sent twice is taken once.
CREATE TABLE IF NOT EXISTS worker_posts (
    debate_id TEXT NOT NULL REFERENCES debates(id) ON DELETE CASCADE,
    seat_key TEXT NOT NULL,
    step TEXT NOT NULL,
    answer TEXT NOT NULL,
    posted_at REAL NOT NULL,
    PRIMARY KEY (debate_id, seat_key, step)
);
-- Multi-seat (version 8): any number of seats per session (up to MAX_SEATS), each with its own id, found by handle.
CREATE TABLE IF NOT EXISTS session_seats (
    id INTEGER PRIMARY KEY,
    debate_id TEXT NOT NULL REFERENCES debates(id) ON DELETE CASCADE,
    key TEXT NOT NULL,
    app TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'chat',
    label TEXT NOT NULL DEFAULT '',
    job TEXT NOT NULL DEFAULT '',
    job_by TEXT NOT NULL DEFAULT '',
    job_at REAL,
    job_undo TEXT,
    gives_work INTEGER NOT NULL DEFAULT 0,
    must_pass INTEGER NOT NULL DEFAULT 0,
    runs_headless INTEGER NOT NULL DEFAULT 0,
    sees_every_version INTEGER NOT NULL DEFAULT 0,
    user_id INTEGER,
    joined_at REAL,
    last_seen REAL,
    project TEXT NOT NULL DEFAULT '',
    chat TEXT NOT NULL DEFAULT '',
    link TEXT NOT NULL DEFAULT '',
    stand_in INTEGER NOT NULL DEFAULT 0,
    nudged_for INTEGER NOT NULL DEFAULT -1,
    handle TEXT,
    openai_session TEXT NOT NULL DEFAULT '',
    session_mismatches INTEGER NOT NULL DEFAULT 0,
    failures INTEGER NOT NULL DEFAULT 0,
    limit_waits INTEGER NOT NULL DEFAULT 0,
    next_try_at REAL NOT NULL DEFAULT 0,
    wait_reason TEXT NOT NULL DEFAULT '',
    lease_owner TEXT,
    lease_until REAL NOT NULL DEFAULT 0,
    created_at REAL NOT NULL DEFAULT 0,
    UNIQUE (debate_id, key)
);
CREATE UNIQUE INDEX IF NOT EXISTS session_seats_handle ON session_seats (handle) WHERE handle IS NOT NULL;
-- Which seat read, or was shown, which comment.
CREATE TABLE IF NOT EXISTS comment_reads (
    comment_id INTEGER NOT NULL REFERENCES comments(id) ON DELETE CASCADE,
    seat_key TEXT NOT NULL,
    read_turn INTEGER,
    shown_at REAL,
    PRIMARY KEY (comment_id, seat_key)
);
-- Several tasks at once: each task with its seat, what it waits for and where it stands (several.py).
CREATE TABLE IF NOT EXISTS session_tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    debate_id TEXT NOT NULL REFERENCES debates(id) ON DELETE CASCADE,
    n INTEGER NOT NULL,
    round INTEGER NOT NULL DEFAULT 1,
    seat_key TEXT NOT NULL,
    waits_json TEXT NOT NULL DEFAULT '[]',
    state TEXT NOT NULL DEFAULT 'open',
    outcome TEXT NOT NULL DEFAULT '',
    text TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    turn_id INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL,
    started_at REAL,
    ended_at REAL,
    UNIQUE (debate_id, n)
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


_V6_COLUMNS = {
    "users": [("last_seen_at", "REAL"), ("signed_out_at", "REAL"), ("notify", "TEXT NOT NULL DEFAULT 'all'")],
    "debates": [("client_id", "INTEGER")],
    "saved_contexts": [("client_id", "INTEGER")],
    "comments": [("author_id", "INTEGER"), ("author_role", "TEXT NOT NULL DEFAULT ''"),
                 ("addressed_to", "TEXT NOT NULL DEFAULT 'both'"), ("mentions_json", "TEXT NOT NULL DEFAULT '[]'"),
                 ("read_by_claude_turn", "INTEGER"), ("read_by_gpt_turn", "INTEGER"), ("answered_turn", "INTEGER"),
                 ("shown_claude_at", "REAL"), ("shown_gpt_at", "REAL")],
    "outbox": [("to_user", "INTEGER"), ("channel", "TEXT NOT NULL DEFAULT 'phone'")],
    "grants": [("granted_by_user", "INTEGER"), ("revoked_by_user", "INTEGER"),
               ("revoke_reason", "TEXT NOT NULL DEFAULT ''")],
}


def client_key(name: str) -> str:
    """A client's name, compared without case or extra spaces."""
    return " ".join(str(name or "").lower().split())


def _add_v6(conn: sqlite3.Connection, now: float, upgrading: bool) -> None:
    """Files from schema version 5 and older: team rooms. Each client name a debate used becomes a client, so the
    Owner can bring people in."""
    for table, cols in _V6_COLUMNS.items():
        have = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
        for name, kind in cols:
            if name not in have:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")
    conn.execute("CREATE INDEX IF NOT EXISTS debates_client ON debates (client_id)")
    if not upgrading:
        return
    for (name,) in conn.execute("SELECT DISTINCT client FROM debates WHERE client IS NOT NULL AND client != '' "
                                "AND client_id IS NULL").fetchall():
        key = client_key(name)
        if not key:
            continue
        conn.execute("INSERT OR IGNORE INTO clients (name, key, created_at) VALUES (?,?,?)", (name.strip(), key, now))
        cid = conn.execute("SELECT id FROM clients WHERE key = ?", (key,)).fetchone()[0]
        conn.execute("UPDATE debates SET client_id = ? WHERE client = ? AND client_id IS NULL", (cid, name))
    # Comments from before were notes with no author (the Owner's, or the board's own): already read ones stay read
    # by both sides, and none of them needs a reply.
    conn.execute("""UPDATE comments SET read_by_claude_turn = used_in_turn, read_by_gpt_turn = used_in_turn
                    WHERE used_in_turn IS NOT NULL AND read_by_claude_turn IS NULL AND read_by_gpt_turn IS NULL""")


_V8_COLUMNS = {
    "debates": [("partner", "TEXT NOT NULL DEFAULT ''")],
    "turns": [("seat_id", "INTEGER")],
    "comments": [("via", "TEXT NOT NULL DEFAULT ''"), ("via_seat", "TEXT NOT NULL DEFAULT ''")],
}


def _add_v8(conn: sqlite3.Connection, now: float, upgrading: bool) -> dict | None:
    """Files from schema version 7 and older: multi-seat. Each (session, app) seat becomes a seat with its own id
    (the opener of a task session gives out work), turns point at their seat's id, and who read or was shown each
    comment moves to comment_reads. Returns what moved, for the migration note."""
    for table, cols in _V8_COLUMNS.items():
        have = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
        for name, kind in cols:
            if name not in have:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")
    if not upgrading:
        return None
    count = lambda q: conn.execute(q).fetchone()[0]  # noqa: E731
    before = {"live_seats": count("SELECT COUNT(*) FROM live_seats"), "turns": count("SELECT COUNT(*) FROM turns")}
    conn.execute("""INSERT OR IGNORE INTO session_seats (debate_id, key, app, kind, label, gives_work, joined_at, last_seen,
                    project, chat, link, stand_in, nudged_for, handle, openai_session, session_mismatches, created_at)
                    SELECT s.debate_id, s.author, s.author, 'chat', CASE s.author WHEN 'claude' THEN 'Claude' ELSE 'ChatGPT' END,
                    CASE WHEN d.mode = 'tasks' AND d.origin = s.author THEN 1 ELSE 0 END, s.joined_at, s.last_seen,
                    s.project, s.chat, s.link, s.stand_in, s.nudged_for, s.handle, s.openai_session, s.session_mismatches, ?
                    FROM live_seats s JOIN debates d ON d.id = s.debate_id ORDER BY s.rowid""", (now,))
    conn.execute("""UPDATE turns SET seat_id = (SELECT x.id FROM session_seats x WHERE x.debate_id = turns.debate_id
                    AND x.key = turns.author) WHERE seat_id IS NULL""")
    for side in ("claude", "gpt"):
        conn.execute(f"""INSERT OR IGNORE INTO comment_reads (comment_id, seat_key, read_turn, shown_at)
                         SELECT id, ?, read_by_{side}_turn, shown_{side}_at FROM comments
                         WHERE read_by_{side}_turn IS NOT NULL OR shown_{side}_at IS NOT NULL""", (side,))
    after = {"seats": count("SELECT COUNT(*) FROM session_seats"),
             "turns_with_seat": count("SELECT COUNT(*) FROM turns WHERE seat_id IS NOT NULL"),
             "comment_reads": count("SELECT COUNT(*) FROM comment_reads")}
    return {"before": before, "after": after}


_V9_COLUMNS = {
    "turns": [("revision", "TEXT NOT NULL DEFAULT ''"), ("files_json", "TEXT NOT NULL DEFAULT '[]'"),
              ("stale", "INTEGER NOT NULL DEFAULT 0")],
    "files": [("sha256", "TEXT NOT NULL DEFAULT ''")],
    "session_seats": [("handed_revision", "TEXT NOT NULL DEFAULT ''")],
}


def _add_v9(conn: sqlite3.Connection, upgrading: bool) -> dict | None:
    """Files from schema version 8 and older: every verdict is tied to the exact version it checked. Each result
    gets its version id (from its text; results from before name no files), and each check the id of the result it
    followed, so sessions from before read the same. File hashes are filled in when they are first needed."""
    from board.revision import revision_hash, revision_id

    for table, cols in _V9_COLUMNS.items():
        have = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
        for name, kind in cols:
            if name not in have:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")
    if not upgrading:
        return None
    for (debate_id,) in conn.execute("SELECT id FROM debates WHERE mode = 'tasks'").fetchall():
        version, last = 0, ""
        for tid, kind, content, sections in conn.execute(
                "SELECT id, kind, content, sections_json FROM turns WHERE debate_id = ? ORDER BY id", (debate_id,)).fetchall():
            if kind == "task" or (kind == "review" and json.loads(sections).get("Verdict") == "accept"):
                version = 0
            if kind == "result":
                version += 1
                last = revision_id(version, revision_hash(content, []))
                conn.execute("UPDATE turns SET revision = ?, files_json = '[]' WHERE id = ?", (last, tid))
            elif kind == "check" and last:
                conn.execute("UPDATE turns SET revision = ? WHERE id = ?", (last, tid))
    count = lambda q: conn.execute(q).fetchone()[0]  # noqa: E731
    return {"results_with_revision": count("SELECT COUNT(*) FROM turns WHERE kind = 'result' AND revision != ''"),
            "checks_with_revision": count("SELECT COUNT(*) FROM turns WHERE kind = 'check' AND revision != ''")}


_V10_COLUMNS = {
    "session_seats": [("direct", "TEXT NOT NULL DEFAULT 'everyone'"), ("direct_people", "TEXT NOT NULL DEFAULT '[]'")],
    "comment_reads": [("held_at", "REAL"), ("sent_by", "INTEGER"), ("sent_at", "REAL")],
}


def _add_v10(conn: sqlite3.Connection, upgrading: bool) -> dict | None:
    """Files from schema version 9 and older: who can direct each seat. Seats from before keep "everyone" (the
    column's default), so their sessions work as they did; a new seat's own default is set in set_seat."""
    for table, cols in _V10_COLUMNS.items():
        have = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
        for name, kind in cols:
            if name not in have:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")
    if not upgrading:
        return None
    return {"seats_everyone_directs": conn.execute("SELECT COUNT(*) FROM session_seats WHERE direct = 'everyone'")
            .fetchone()[0]}


_V11_COLUMNS = {
    "debates": [("project_id", "INTEGER")],
    # A grant with a project approves one action: its exact command, commit and result version.
    "grants": [("project_id", "INTEGER"), ("action_id", "INTEGER"), ("command", "TEXT NOT NULL DEFAULT ''"),
               ("commit_id", "TEXT NOT NULL DEFAULT ''"), ("revision", "TEXT NOT NULL DEFAULT ''"),
               ("seat_key", "TEXT NOT NULL DEFAULT ''"), ("expires_at", "REAL"), ("finished_at", "REAL"),
               ("outcome", "TEXT NOT NULL DEFAULT ''")],
}


def _add_v11(conn: sqlite3.Connection, upgrading: bool) -> dict | None:
    """Files from schema version 10 and older: projects, and approvals of single actions. Sessions from before belong to
    no project and work as they did. worker_keys is made again, with the same rows: a runner's key has no session."""
    for table, cols in _V11_COLUMNS.items():
        have = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
        for name, kind in cols:
            if name not in have:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")
    old = [r[1] for r in conn.execute("PRAGMA table_info(worker_keys)")]
    if "kind" not in old:
        if not conn.in_transaction:
            conn.execute("BEGIN")  # all of it or nothing, if the board stops halfway
        conn.execute("ALTER TABLE worker_keys RENAME TO worker_keys_v10")
        conn.execute(WORKER_KEYS)
        names = ", ".join(old)
        conn.execute(f"INSERT INTO worker_keys ({names}) SELECT {names} FROM worker_keys_v10")
        conn.execute("DROP TABLE worker_keys_v10")
    if not upgrading:
        return None
    return {"worker_keys_kept": conn.execute("SELECT COUNT(*) FROM worker_keys").fetchone()[0]}


_V12_COLUMNS = {
    "turns": [("task_id", "INTEGER")],
    "session_seats": [("handed_step", "TEXT NOT NULL DEFAULT ''")],  # the piece of work this seat was last given
}


def _add_v12(conn: sqlite3.Connection, upgrading: bool) -> dict | None:
    """Files from schema version 11 and older: several tasks at once, questions and rounds. Sessions from before have no
    tasks of their own and go on in one line, as they did."""
    for table, cols in _V12_COLUMNS.items():
        have = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
        for name, kind in cols:
            if name not in have:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")
    if not upgrading:
        return None
    return {"task_sessions_in_one_line": conn.execute("SELECT COUNT(*) FROM debates WHERE mode = 'tasks'").fetchone()[0]}


_V13_COLUMNS = {
    "projects": [("setup_json", "TEXT NOT NULL DEFAULT ''")],  # the saved setup (setup.py)
    "session_seats": [("saved_seat", "TEXT NOT NULL DEFAULT ''")],  # which of its seats a session's seat was made from
}


def _add_v13(conn: sqlite3.Connection, upgrading: bool) -> dict | None:
    """Files from schema version 12 and older: a project's saved setup. Projects from before have none, and no session
    changes."""
    for table, cols in _V13_COLUMNS.items():
        have = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
        for name, kind in cols:
            if name not in have:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")
    conn.execute("CREATE INDEX IF NOT EXISTS debates_going ON debates (project_id) WHERE status NOT IN ('done', 'stopped', "
                 "'failed')")
    if not upgrading:
        return None
    return {"projects_without_a_setup": conn.execute("SELECT COUNT(*) FROM projects").fetchone()[0]}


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
        self._page = False  # True in the view that `reading` gives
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
            _add_v6(conn, clock(), version is not None and version < 6)
            moved = _add_v8(conn, clock(), version is not None and version < 8)
            revisions = _add_v9(conn, version is not None and version < 9)
            directs = _add_v10(conn, version is not None and version < 10)
            projects = _add_v11(conn, version is not None and version < 11)
            several = _add_v12(conn, version is not None and version < 12)
            setups = _add_v13(conn, version is not None and version < 13)
            if any(x is not None for x in (moved, revisions, directs, projects, several, setups)):
                note = {"from": version, "to": SCHEMA_VERSION, "at": clock(),
                        "backup": str(self.backup) if self.backup else "", **(moved or {}),
                        "revisions": revisions or {}, **(directs or {}), **(projects or {}), **(several or {}),
                        **(setups or {})}
                conn.execute("INSERT OR REPLACE INTO meta VALUES (?, ?)", (f"migration_v{SCHEMA_VERSION}", json.dumps(note)))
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
    def reading(self) -> Iterator[Store]:
        """A view of the board for putting one page together: every read sees the same moment and uses one connection, so
        an open page that refreshes by itself never holds up a chat or a worker that writes. It can't write."""
        if self._page:
            yield self
            return
        conn = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        try:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA busy_timeout=30000")
            conn.execute("PRAGMA query_only=ON")
            conn.execute("BEGIN")
            view = copy.copy(self)
            view._page, view._conn = True, functools.partial(nullcontext, conn)
            yield view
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

    # --- team rooms: people, clients, memberships, one-time links -------------------------------

    def owner_name(self, c: sqlite3.Connection | None = None) -> str:
        """The Owner as texts name them: their name, or "the Owner" while they haven't given one."""
        name = self.display_name(OWNER_ID, c=c)
        return "the Owner" if name == "Owner" else name

    def display_name(self, user_id: int | None, c: sqlite3.Connection | None = None) -> str:
        if user_id is None:
            return "the board"
        with self._use(c) as c:
            row = c.execute("SELECT name FROM users WHERE id = ?", (user_id,)).fetchone()
        name = (row["name"] if row else "") or ""
        return name.strip() or ("the Owner" if user_id == OWNER_ID else "someone")

    def user_by_email(self, email: str, c: sqlite3.Connection | None = None) -> dict | None:
        with self._use(c) as c:
            row = c.execute("SELECT * FROM users WHERE email = ?", (email.strip().lower(),)).fetchone()
        return dict(row) if row else None

    def ensure_user(self, email: str, name: str, c: sqlite3.Connection | None = None) -> int:
        """The person with this email, created when the Owner first invites them. A name given later replaces the
        old one."""
        email = email.strip().lower()
        with self._use(c) as c:
            row = c.execute("SELECT id FROM users WHERE email = ?", (email,)).fetchone()
            if row:
                if name.strip():
                    c.execute("UPDATE users SET name = ? WHERE id = ?", (name.strip(), row["id"]))
                return row["id"]
            return c.execute("INSERT INTO users (email, name, created_at) VALUES (?,?,?)",
                             (email, name.strip(), self.clock())).lastrowid

    def update_user(self, user_id: int, c: sqlite3.Connection | None = None, **f) -> None:
        bad = set(f) - {"name", "email", "notify", "last_seen_at", "signed_out_at"}
        if bad:
            raise ValueError(f"cannot update {bad}")
        if not f:
            return
        with self._use(c) as c:
            c.execute(f"UPDATE users SET {', '.join(f'{k} = ?' for k in f)} WHERE id = ?", (*f.values(), user_id))

    def clients(self, c: sqlite3.Connection | None = None) -> list[dict]:
        with self._use(c) as c:
            return [dict(r) for r in c.execute("SELECT * FROM clients ORDER BY name COLLATE NOCASE").fetchall()]

    def client(self, client_id: int | None, c: sqlite3.Connection | None = None) -> dict | None:
        if client_id is None:
            return None
        with self._use(c) as c:
            row = c.execute("SELECT * FROM clients WHERE id = ?", (client_id,)).fetchone()
        return dict(row) if row else None

    def client_for_name(self, name: str, c: sqlite3.Connection | None = None, create: bool = True) -> int | None:
        """The board's client with this name (case and spacing don't matter), made the first time it's used."""
        key = client_key(name)
        if not key:
            return None
        with self._use(c) as c:
            row = c.execute("SELECT id FROM clients WHERE key = ?", (key,)).fetchone()
            if row or not create:
                return row["id"] if row else None
            return c.execute("INSERT INTO clients (name, key, created_at) VALUES (?,?,?)",
                             (" ".join(name.split())[:120], key, self.clock())).lastrowid

    def learn_connect_id(self, client_id: int, connect_id: str, c: sqlite3.Connection | None = None) -> None:
        """Ringkeeper Connect's id for a client, noted from a write check. Shown on the Team page only: it never
        gives anyone access."""
        with self._use(c) as c:
            c.execute("UPDATE clients SET connect_id = ? WHERE id = ? AND connect_id = ''", (connect_id[:200], client_id))

    def memberships(self, client_id: int | None = None, user_id: int | None = None, active: bool = True,
                    c: sqlite3.Connection | None = None) -> list[dict]:
        q = """SELECT m.*, u.name, u.email, u.notify, u.last_seen_at, cl.name AS client_name FROM memberships m
               JOIN users u ON u.id = m.user_id JOIN clients cl ON cl.id = m.client_id WHERE 1"""
        args: list = []
        if client_id is not None:
            q, args = q + " AND m.client_id = ?", [*args, client_id]
        if user_id is not None:
            q, args = q + " AND m.user_id = ?", [*args, user_id]
        if active:
            q += " AND m.removed_at IS NULL"
        with self._use(c) as c:
            return [dict(r) for r in c.execute(q + " ORDER BY m.id", args).fetchall()]

    def role_of(self, user_id: int, client_id: int | None, c: sqlite3.Connection | None = None) -> str | None:
        """A person's role for one client: their active membership's, or None."""
        if client_id is None:
            return None
        with self._use(c) as c:
            row = c.execute("""SELECT role FROM memberships WHERE user_id = ? AND client_id = ? AND removed_at IS NULL
                               ORDER BY id DESC LIMIT 1""", (user_id, client_id)).fetchone()
        return row["role"] if row else None

    def add_membership(self, user_id: int, client_id: int, role: str, by: int,
                       c: sqlite3.Connection | None = None) -> None:
        """Bring someone into a client (or give them a new role there): one active membership per person and
        client."""
        with self._use(c) as c:
            now = self.clock()
            cur = c.execute("UPDATE memberships SET role = ? WHERE user_id = ? AND client_id = ? AND removed_at IS NULL",
                            (role, user_id, client_id))
            if cur.rowcount == 0:
                c.execute("""INSERT INTO memberships (user_id, client_id, role, invited_by, invited_at)
                             VALUES (?,?,?,?,?)""", (user_id, client_id, role, by, now))

    def end_membership(self, user_id: int, client_id: int, by: int, c: sqlite3.Connection | None = None) -> bool:
        with self._use(c) as c:
            return c.execute("""UPDATE memberships SET removed_at = ?, removed_by = ? WHERE user_id = ? AND client_id = ?
                                AND removed_at IS NULL""", (self.clock(), by, user_id, client_id)).rowcount > 0

    def add_invite(self, token_hash: str, kind: str, email: str, client_id: int | None, role: str, by: int,
                   ttl: float, c: sqlite3.Connection | None = None) -> None:
        now = self.clock()
        with self._use(c) as c:
            c.execute("""INSERT INTO invites (token_hash, kind, email, client_id, role, invited_by, created_at,
                         expires_at) VALUES (?,?,?,?,?,?,?,?)""",
                      (token_hash, kind, email.strip().lower(), client_id, role, by, now, now + ttl))

    def invite(self, token_hash: str, c: sqlite3.Connection | None = None) -> dict | None:
        with self._use(c) as c:
            row = c.execute("SELECT * FROM invites WHERE token_hash = ?", (token_hash,)).fetchone()
        return dict(row) if row else None

    def use_invite(self, token_hash: str, c: sqlite3.Connection | None = None) -> dict | None:
        """Use a one-time link: only once, and only before it expires. Returns the link's row, or None."""
        with self._use(c) as c:
            cur = c.execute("UPDATE invites SET used_at = ? WHERE token_hash = ? AND used_at IS NULL AND expires_at > ?",
                            (self.clock(), token_hash, self.clock()))
            if cur.rowcount != 1:
                return None
            return dict(c.execute("SELECT * FROM invites WHERE token_hash = ?", (token_hash,)).fetchone())

    def open_invites(self, client_id: int, c: sqlite3.Connection | None = None) -> list[dict]:
        with self._use(c) as c:
            return [dict(r) for r in c.execute(
                """SELECT * FROM invites WHERE client_id = ? AND kind = 'invite' AND used_at IS NULL AND expires_at > ?
                   ORDER BY id""", (client_id, self.clock())).fetchall()]

    def debates_for_clients(self, client_ids: list[int]) -> list[Debate]:
        if not client_ids:
            return []
        marks = ",".join("?" * len(client_ids))
        with self._conn() as c:
            rows = c.execute(f"SELECT * FROM debates WHERE client_id IN ({marks}) ORDER BY created_at DESC",
                             client_ids).fetchall()
            return [self._with_decision(c, self._debate(r)) for r in rows]

    def debate_owner(self, debate_id: str, c: sqlite3.Connection | None = None) -> tuple[int, int | None] | None:
        """Who a debate belongs to and its client: for the access check, which never looks further."""
        with self._use(c) as c:
            row = c.execute("SELECT user_id, client_id FROM debates WHERE id = ?", (debate_id,)).fetchone()
        return (row["user_id"], row["client_id"]) if row else None

    def contexts_for_clients(self, client_ids: list[int]) -> list[SavedContext]:
        if not client_ids:
            return []
        marks = ",".join("?" * len(client_ids))
        with self._conn() as c:
            rows = c.execute(f"""SELECT * FROM saved_contexts WHERE client_id IN ({marks})
                                 ORDER BY updated_at DESC, id DESC""", client_ids).fetchall()
        return [self._context(r) for r in rows]

    def context_owner(self, context_id: int) -> tuple[int, int | None] | None:
        with self._conn() as c:
            row = c.execute("SELECT user_id, client_id FROM saved_contexts WHERE id = ?", (context_id,)).fetchone()
        return (row["user_id"], row["client_id"]) if row else None

    def grant_owner(self, grant_id: int, c: sqlite3.Connection | None = None) -> tuple[int, str] | None:
        with self._use(c) as c:
            row = c.execute("SELECT user_id, debate_id FROM grants WHERE id = ?", (grant_id,)).fetchone()
        return (row["user_id"], row["debate_id"]) if row else None

    # --- debates -------------------------------------------------------------------------

    def create_debate(self, debate: Debate, documents: list[Document] | None = None,
                      c: sqlite3.Connection | None = None) -> Debate:
        now = self.clock()
        debate.created_at = debate.updated_at = now
        with self._use(c) as c:
            if debate.client_id is None and debate.client and client_key(debate.client):
                debate.client_id = self.client_for_name(debate.client, c=c)
            c.execute(
                """INSERT INTO debates (id, title, status, origin, mode, brief_json, focus, client,
                   settings_json, next_run_at, created_at, updated_at, user_id, client_id, partner, project_id)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (debate.id, debate.title, debate.status, debate.origin, debate.mode,
                 json.dumps(debate.brief), debate.focus, debate.client,
                 json.dumps(debate.settings.to_dict()),
                 debate.next_run_at, now, now, self.owner_id, debate.client_id, debate.partner, debate.project_id),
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
            outcome=row["outcome"], client_id=row["client_id"], partner=row["partner"] or "",
            project_id=row["project_id"],
        )

    def _with_decision(self, c: sqlite3.Connection, d: Debate) -> Debate:
        from board.models import USER_KEY, partner_of

        seats = c.execute("SELECT key, label, must_pass, sees_every_version FROM session_seats WHERE debate_id = ? "
                          "ORDER BY id", (d.id,)).fetchall()
        d.labels = {r["key"]: r["label"] for r in seats if r["label"]}
        d.labels[USER_KEY] = self.owner_name(c=c)
        if d.mode == "tasks":
            d.decision = None if d.settings.per_task else self.decision(d.id, c)  # threads.py: one for each task
            # The seats that must pass results, besides the lead (who reviews anyway) and the worker (who can't
            # pass its own).
            d.checkers = [(r["key"], bool(r["sees_every_version"])) for r in seats if r["must_pass"]
                          and r["key"] not in (d.origin, partner_of(d))]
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
        """The turns that count (verdicts on versions that were no longer current are left out, as in turns())."""
        with self._use(c) as c:
            return c.execute("SELECT COUNT(*) FROM turns WHERE debate_id = ? AND stale = 0", (debate_id,)).fetchone()[0]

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

    def meta_value(self, key: str) -> str | None:
        with self._conn() as c:
            row = c.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else None

    def set_meta_value(self, key: str, value: str) -> None:
        with self._conn() as c:
            c.execute("INSERT OR REPLACE INTO meta VALUES (?, ?)", (key, value))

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
                                              WHERE status IN ('open','running','finalizing','waiting_limit','in_review')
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
                   open_issues_json, sections_json, tool_log_json, log_path, started_at, finished_at, seat_id,
                   revision, files_json, stale, task_id)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,
                   COALESCE(?, (SELECT id FROM session_seats WHERE debate_id = ? AND key = ?)),?,?,?,?)""",
                (turn.debate_id, turn.round, turn.author, turn.role, turn.kind, turn.content,
                 None if turn.agree is None else int(turn.agree), json.dumps(turn.open_issues),
                 json.dumps(turn.sections), json.dumps(turn.tool_log), turn.log_path,
                 turn.started_at, turn.finished_at, turn.seat_id, turn.debate_id, turn.author,
                 turn.revision, json.dumps([f.as_dict() for f in turn.files]), int(turn.stale),
                 turn.task_id),
            )
            turn.id = cur.lastrowid
        return turn

    def turns(self, debate_id: str, c: sqlite3.Connection | None = None) -> list[Turn]:
        """A session's turns, without the verdicts on versions that were no longer current (all_turns has those)."""
        return [t for t in self.all_turns(debate_id, c=c) if not t.stale]

    def all_turns(self, debate_id: str, c: sqlite3.Connection | None = None) -> list[Turn]:
        """Every turn, with the verdicts on versions that were no longer current (kept and shown, never counted)."""
        from board.models import USER_KEY
        from board.revision import FileRef

        with self._use(c) as c:
            self._guard(c, debate_id)
            rows = c.execute("""SELECT t.*, s.label AS seat_label FROM turns t LEFT JOIN session_seats s
                                ON s.debate_id = t.debate_id AND s.key = t.author
                                WHERE t.debate_id = ? ORDER BY t.id""", (debate_id,)).fetchall()
            owner = self.owner_name(c=c)
        return [
            Turn(debate_id=r["debate_id"], round=r["round"], author=r["author"], role=r["role"],
                 kind=r["kind"], content=r["content"],
                 agree=None if r["agree"] is None else bool(r["agree"]),
                 open_issues=json.loads(r["open_issues_json"]), sections=json.loads(r["sections_json"]),
                 tool_log=json.loads(r["tool_log_json"]), log_path=r["log_path"],
                 started_at=r["started_at"], finished_at=r["finished_at"], id=r["id"],
                 superseded=bool(r["superseded"]), seat_id=r["seat_id"],
                 name=owner if r["author"] == USER_KEY else (r["seat_label"] or ""),
                 revision=r["revision"] or "", files=[FileRef(**f) for f in json.loads(r["files_json"] or "[]")],
                 stale=bool(r["stale"]), task_id=r["task_id"])
            for r in rows
        ]

    def add_comment(self, debate_id: str, text: str, c: sqlite3.Connection | None = None, *,
                    author_id: int | None = None, author_role: str = "", addressed_to: str = "both",
                    mentions: list[int] | tuple = (), via: str = "", via_seat: str = "",
                    answered_turn: int | None = None) -> Comment:
        """A comment, or (with no author) a note the board adds itself. `via`: a chat posted the user's words
        (post_as_me); answered_turn 0: words kept on record that need no answer."""
        comment = Comment(debate_id=debate_id, text=text, created_at=self.clock(), author_id=author_id,
                          author_role=author_role, addressed_to=addressed_to, mentions=list(mentions), via=via,
                          via_seat=via_seat, answered_turn=answered_turn)
        with self._use(c) as c:
            self._guard(c, debate_id)
            comment.id = c.execute(
                """INSERT INTO comments (debate_id, text, created_at, author_id, author_role, addressed_to,
                   mentions_json, via, via_seat, answered_turn) VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (debate_id, text, comment.created_at, author_id, author_role, addressed_to,
                 json.dumps(list(mentions)), via, via_seat, answered_turn)).lastrowid
        return comment

    def comments(self, debate_id: str, c: sqlite3.Connection | None = None) -> list[Comment]:
        """A session's comments. The one check on who can direct a seat runs here (see _hold), so every way a message
        reaches a seat passes it."""
        with self._use(c) as c:
            self._guard(c, debate_id)
            rows = c.execute("""SELECT m.*, u.name AS author_name FROM comments m LEFT JOIN users u ON u.id = m.author_id
                                WHERE m.debate_id = ? ORDER BY m.id""", (debate_id,)).fetchall()
            read: dict[int, dict] = {}
            shown: dict[int, dict] = {}
            held: dict[int, dict] = {}
            sent: dict[int, dict] = {}
            for r in c.execute("""SELECT x.* FROM comment_reads x JOIN comments m ON m.id = x.comment_id
                                  WHERE m.debate_id = ?""", (debate_id,)).fetchall():
                read.setdefault(r["comment_id"], {})[r["seat_key"]] = r["read_turn"]
                shown.setdefault(r["comment_id"], {})[r["seat_key"]] = r["shown_at"]
                if r["held_at"] is not None:
                    held.setdefault(r["comment_id"], {})[r["seat_key"]] = r["held_at"]
                if r["sent_at"] is not None:
                    sent.setdefault(r["comment_id"], {})[r["seat_key"]] = {
                        "by": r["sent_by"], "at": r["sent_at"],
                        "name": self.owner_name(c) if r["sent_by"] == OWNER_ID else self.display_name(r["sent_by"], c=c)}
            seats = self.bot_seats(debate_id, c=c)
            found = [Comment(debate_id=r["debate_id"], text=r["text"], created_at=r["created_at"],
                            used_in_turn=r["used_in_turn"], id=r["id"], author_id=r["author_id"],
                            author=(r["author_name"] or "") if r["author_id"] is not None else "",
                            author_role=r["author_role"], addressed_to=r["addressed_to"],
                            mentions=json.loads(r["mentions_json"] or "[]"),
                            read_by=read.get(r["id"], {}), answered_turn=r["answered_turn"],
                            shown=shown.get(r["id"], {}), via=r["via"] or "", via_seat=r["via_seat"] or "",
                             held=held.get(r["id"], {}), sent_on=sent.get(r["id"], {}),
                             to_name=seats[r["addressed_to"]].label if r["addressed_to"] in seats else "")
                     for r in rows]
            self._hold(debate_id, seats, found, c)
        return found

    def bot_seats(self, debate_id: str, c: sqlite3.Connection | None = None) -> dict[str, Seat]:
        """The seats a message can go to: every seat but the people's. A background debate has no seats of its own, so
        its two sides stand in for them until the Owner changes who can direct one."""
        with self._use(c) as c:
            out = {k: x for k, x in self.seats(debate_id, c=c).items() if x.kind != "person"}
            d = c.execute("SELECT origin, partner FROM debates WHERE id = ?", (debate_id,)).fetchone()
        if d is not None:
            for key in (d["origin"], d["partner"] or ("gpt" if d["origin"] == "claude" else "claude")):
                if key not in out:
                    out[key] = Seat(debate_id=debate_id, key=key)
        return out

    def client_roles(self, client_id: int | None, c: sqlite3.Connection | None = None) -> dict[int, str]:
        """Who is on a client's team right now, by user id, with their role."""
        if client_id is None:
            return {}
        with self._use(c) as c:
            return {r["user_id"]: r["role"] for r in c.execute(
                "SELECT user_id, role FROM memberships WHERE client_id = ? AND removed_at IS NULL ORDER BY id",
                (client_id,)).fetchall()}

    def _hold(self, debate_id: str, seats: dict[str, Seat], comments: list[Comment], c: sqlite3.Connection) -> None:
        """The one check on who can direct a seat. Every read of a session's comments passes here first, so a message
        is checked when it is posted and again before it is delivered, with the person's role and the seat's setting
        as they are now. What isn't allowed is marked held, and stays held until someone sends it on. A message a seat
        was already shown stays delivered."""
        d = c.execute("SELECT user_id, mode, origin, client_id FROM debates WHERE id = ?", (debate_id,)).fetchone()
        mine = {OWNER_ID, d["user_id"]} if d is not None else {OWNER_ID}
        theirs = [x for x in comments if x.author_id is not None and x.author_id not in mine]
        if d is None or not theirs:
            return
        roles = self.client_roles(d["client_id"], c=c)
        now = self.clock()
        for k, seat in seats.items():
            for x in theirs:
                if x.shown.get(k) is not None or x.read_by.get(k) is not None or x.is_held(k):
                    continue
                if d["mode"] == "tasks" and k != d["origin"] and not x.for_side(k):
                    continue  # this seat never sees it anyway
                who = x.sent_on[k]["by"] if k in x.sent_on else x.author_id
                if who in mine or can_direct(who, roles.get(who), seat.direct):
                    continue
                c.execute("""INSERT INTO comment_reads (comment_id, seat_key, held_at) VALUES (?,?,?)
                             ON CONFLICT (comment_id, seat_key) DO UPDATE
                             SET held_at = excluded.held_at, sent_by = NULL, sent_at = NULL""", (x.id, k, now))
                x.held[k] = now
                x.sent_on.pop(k, None)

    def hold_for_client(self, client_id: int, c: sqlite3.Connection | None = None) -> None:
        """After someone's role changes: hold what they posted that no seat has been given yet."""
        with self._use(c) as c:
            for r in c.execute("SELECT id FROM debates WHERE client_id = ? AND status NOT IN ('done', 'stopped', 'failed')",
                               (client_id,)).fetchall():
                self.comments(r["id"], c=c)

    def send_on(self, debate_id: str, comment_id: int, key: str, by: int, c: sqlite3.Connection | None = None) -> None:
        """A held message goes to this seat after all. Pressing it again changes nothing."""
        with self._use(c) as c:
            self._guard(c, debate_id)
            c.execute("""UPDATE comment_reads SET sent_by = ?, sent_at = ? WHERE comment_id = ? AND seat_key = ?
                         AND held_at IS NOT NULL AND sent_at IS NULL""", (by, self.clock(), comment_id, key))

    def comment_count_since(self, debate_id: str, since: float) -> int:
        with self._conn() as c:
            return c.execute("SELECT COUNT(*) FROM comments WHERE debate_id = ? AND created_at >= ?",
                             (debate_id, since)).fetchone()[0]

    def mark_shown(self, debate_id: str, side: str, ids: list[int], c: sqlite3.Connection | None = None) -> None:
        """These comments were put in front of this seat (a live chat's turn text or wait result)."""
        if not side or not ids:
            return
        with self._use(c) as c:
            self._guard(c, debate_id)
            now = self.clock()
            for i in ids:
                if c.execute("SELECT 1 FROM comments WHERE id = ? AND debate_id = ?", (i, debate_id)).fetchone():
                    c.execute("""INSERT INTO comment_reads (comment_id, seat_key, shown_at) VALUES (?,?,?)
                                 ON CONFLICT (comment_id, seat_key) DO UPDATE
                                 SET shown_at = COALESCE(comment_reads.shown_at, excluded.shown_at)""", (i, side, now))

    def mark_comments_read(self, debate_id: str, side: str, turn_id: int, read: list[int], answered: list[int],
                           c: sqlite3.Connection | None = None) -> None:
        """A turn by this seat was stored: the comments it was given are read by this seat, and those it answered
        under "Replies to comments" are answered."""
        if not side:
            return
        with self._use(c) as c:
            self._guard(c, debate_id)
            for i in read:
                if not c.execute("SELECT 1 FROM comments WHERE id = ? AND debate_id = ?", (i, debate_id)).fetchone():
                    continue
                c.execute("""INSERT INTO comment_reads (comment_id, seat_key, read_turn) VALUES (?,?,?)
                             ON CONFLICT (comment_id, seat_key) DO UPDATE
                             SET read_turn = COALESCE(comment_reads.read_turn, excluded.read_turn)""", (i, side, turn_id))
                c.execute("UPDATE comments SET used_in_turn = COALESCE(used_in_turn, ?) WHERE id = ? AND debate_id = ?",
                          (turn_id, i, debate_id))
            c.executemany("UPDATE comments SET answered_turn = ? WHERE id = ? AND debate_id = ? AND answered_turn IS NULL",
                          [(turn_id, i, debate_id) for i in answered])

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
                     used_at=r["used_at"], args_hash=r["args_hash"], env_from=r["env_from"],
                     granted_by_user=r["granted_by_user"], revoked_by_user=r["revoked_by_user"],
                     revoke_reason=r["revoke_reason"], finished_at=r["finished_at"], outcome=r["outcome"],
                     revision=r["revision"])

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

    def grants(self, debate_id: str | None = None, writes: bool = False, c: sqlite3.Connection | None = None, *,
               steps: bool = False) -> list[Grant]:
        """This user's grants, oldest first: one debate's, or all; writes only (a task step has no connection), or only
        the steps of sessions outside a project."""
        where, args = self._mine()
        q = "SELECT * FROM grants WHERE 1" + where
        if debate_id is not None:
            q, args = q + " AND debate_id = ?", (*args, debate_id)
        if writes:
            q += " AND connection != ''"
        if steps:
            q += " AND connection = '' AND project_id IS NULL"
        with self._use(c) as c:
            return [self._grant(r) for r in c.execute(q + " ORDER BY id", args).fetchall()]

    def update_grant(self, grant_id: int, c: sqlite3.Connection | None = None, **f) -> None:
        with self._use(c) as c:
            c.execute(f"UPDATE grants SET {', '.join(f'{k} = ?' for k in f)} WHERE id = ?", (*f.values(), grant_id))

    def decide_steps(self, debate_id: str, result_turn_id: int, approve: bool, note: str, turns: int,
                     c: sqlite3.Connection | None = None, by: int | None = OWNER_ID, by_name: str = "") -> None:
        """`by` None: no person decided, but the lead the user lets approve publishing (publish.py)."""
        with self._use(c) as c:
            name = by_name or self.display_name(by, c=c)
            c.execute("""UPDATE grants SET state = ?, granted_by = ?, granted_by_user = ?, granted_at = ?, note = ?,
                         decided_turns = ? WHERE debate_id = ? AND source = ? AND state = 'pending'""",
                      ("granted" if approve else "declined", name, by, self.clock(), note, turns, debate_id,
                       f"turn:{result_turn_id}"))

    def decision(self, debate_id: str, c: sqlite3.Connection | None = None, posts: set[int] | None = None) -> Decision | None:
        """The user's latest decision on the steps a task result asked for; with `posts`, on a result among those."""
        with self._use(c) as c:
            rows = c.execute("""SELECT source, state, decided_turns FROM grants WHERE debate_id = ? AND source LIKE 'turn:%'
                                AND state != 'pending' ORDER BY granted_at DESC, id DESC""", (debate_id,)).fetchall()
            r = next((x for x in rows if posts is None or int(x["source"][5:]) in posts), None)
            if r is None:
                return None
            from board.project_board import action_grants
            from board.projects import unsettled

            actions = action_grants(self, "debate_id = ? AND source = ?", (debate_id, r["source"]), c)
        if actions:
            # In a project each action is decided, and run, by itself: the session goes on once none is left.
            if any(unsettled(g) for g in actions):
                return None
            some = any(g.state == "granted" and (g.used_at is not None or g.revoked_at is None) for g in actions)
            return Decision(int(r["source"][5:]), "approved" if some else "declined", r["decided_turns"] or 0)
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
            created_at=r["created_at"], updated_at=r["updated_at"], client_id=r["client_id"])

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
                             decisions_json=?, open_questions_json=?, documents_json=?, updated_at=?, client_id=?
                             WHERE id=?""",
                          (*values, now, ctx.client_id, old["id"]))
                ctx.id, ctx.created_at = old["id"], old["created_at"]
            else:
                ctx.id = c.execute(
                    """INSERT INTO saved_contexts (name, project, chat, summary, key_points_json, decisions_json,
                       open_questions_json, documents_json, app, key, created_at, updated_at, user_id, client_id)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (*values, ctx.app, key, now, now, self.owner_id, ctx.client_id)).lastrowid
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
        """Deletes a saved context with its files (and the stored bytes no other file uses)."""
        where, args = self._mine()
        with self._conn() as c:
            gone = c.execute("DELETE FROM saved_contexts WHERE id = ?" + where, (context_id, *args)).rowcount == 1
            if gone:
                self.delete_files_of("context", str(context_id), c=c)
            return gone

    # --- shared files and images (files.py has the checks) -------------------------------------

    CHUNK = 1024 * 1024  # bytes per stored piece

    @staticmethod
    def _file(r: sqlite3.Row) -> SharedFile:
        return SharedFile(id=r["id"], owner_kind=r["owner_kind"], owner_id=r["owner_id"], name=r["name"],
                          version=r["version"], kind=r["kind"], mime=r["mime"], size=r["size"], url=r["url"],
                          created_by=r["created_by"], created_at=r["created_at"], note=r["note"],
                          from_context=r["from_context"], sha256=r["sha256"] or "")

    def file_sha(self, f: SharedFile, c: sqlite3.Connection | None = None) -> str:
        """A file version's content hash; a file from before version 9 gets it now, once."""
        from board.revision import sha256_hex

        if f.sha256:
            return f.sha256
        with self._use(c) as c:
            if f.kind == "link":
                data: bytes | str = f.url
            else:
                row = c.execute("SELECT blob_id FROM files WHERE id = ?", (f.id,)).fetchone()
                parts = c.execute("SELECT data FROM file_chunks WHERE blob_id = ? ORDER BY n",
                                  (row["blob_id"],)).fetchall() if row and row["blob_id"] is not None else []
                data = b"".join(bytes(p["data"]) for p in parts)
            f.sha256 = sha256_hex(data)
            c.execute("UPDATE files SET sha256 = ? WHERE id = ?", (f.sha256, f.id))
        return f.sha256

    def files_of(self, kind: str, owner_id: str, c: sqlite3.Connection | None = None) -> list[SharedFile]:
        """Every version of the files of one session or saved context, newest version of each name first. The
        caller has already checked that this user may see that session or context."""
        with self._use(c) as c:
            rows = c.execute("SELECT * FROM files WHERE owner_kind = ? AND owner_id = ? ORDER BY key, version DESC",
                             (kind, str(owner_id))).fetchall()
        return [self._file(r) for r in rows]

    def file_named(self, kind: str, owner_id: str, key: str, version: int | None = None) -> SharedFile | None:
        with self._conn() as c:
            if version:
                row = c.execute("SELECT * FROM files WHERE owner_kind = ? AND owner_id = ? AND key = ? AND version = ?",
                                (kind, str(owner_id), key, version)).fetchone()
            else:
                row = c.execute("""SELECT * FROM files WHERE owner_kind = ? AND owner_id = ? AND key = ?
                                   ORDER BY version DESC LIMIT 1""", (kind, str(owner_id), key)).fetchone()
        return self._file(row) if row else None

    def file_by_id(self, file_id: int) -> SharedFile | None:
        """One file by its id, for the board page (which checks access on its session or saved context)."""
        with self._conn() as c:
            row = c.execute("SELECT * FROM files WHERE id = ?", (file_id,)).fetchone()
        return self._file(row) if row else None

    def file_data(self, file_id: int) -> bytes:
        with self._conn() as c:
            row = c.execute("SELECT blob_id FROM files WHERE id = ?", (file_id,)).fetchone()
            if not row or row["blob_id"] is None:
                return b""
            parts = c.execute("SELECT data FROM file_chunks WHERE blob_id = ? ORDER BY n", (row["blob_id"],)).fetchall()
        return b"".join(bytes(p["data"]) for p in parts)

    def files_bytes(self) -> int:
        """Bytes all the board's files take together (copies share their bytes, so they count once)."""
        with self._conn() as c:
            return int(c.execute("SELECT COALESCE(SUM(size), 0) FROM file_blobs").fetchone()[0])

    def add_file(self, kind: str, owner_id: str, name: str, key: str, file_kind: str, mime: str, data: bytes | None,
                 url: str, by: str, note: str, after=None) -> int:
        """Stores a file as the next version of its name, in one transaction. Returns the version. `after(c, id,
        version)` runs in the same transaction."""
        from board.revision import sha256_hex

        now = self.clock()
        with self._conn() as c:
            version = c.execute("SELECT COALESCE(MAX(version), 0) FROM files WHERE owner_kind = ? AND owner_id = ? "
                                "AND key = ?", (kind, str(owner_id), key)).fetchone()[0] + 1
            blob = None
            if data is not None:
                n = max(1, -(-len(data) // self.CHUNK))
                blob = c.execute("INSERT INTO file_blobs (size, chunks, created_at) VALUES (?,?,?)",
                                 (len(data), n, now)).lastrowid
                c.executemany("INSERT INTO file_chunks (blob_id, n, data) VALUES (?,?,?)",
                              [(blob, i, data[i * self.CHUNK:(i + 1) * self.CHUNK]) for i in range(n)])
            # The content hash ties a result version to exactly these bytes (a link: its address). Hashed once, here.
            fid = c.execute("""INSERT INTO files (owner_kind, owner_id, name, key, version, kind, mime, size, blob_id, url,
                               created_by, created_at, note, sha256) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                            (kind, str(owner_id), name, key, version, file_kind, mime,
                             len(data) if data is not None else 0, blob, url, by[:200], now, note,
                             sha256_hex(data if data is not None else url))).lastrowid
            if after is not None:
                after(c, fid, version)
        return version

    def copy_context_files(self, debate_id: str, context_id: int, context_name: str) -> int:
        """Gives a session copies of a saved context's files. The copies share the stored bytes."""
        with self._conn() as c:
            return c.execute("""INSERT OR IGNORE INTO files (owner_kind, owner_id, name, key, version, kind, mime, size,
                                blob_id, url, created_by, created_at, note, from_context, sha256)
                                SELECT 'debate', ?, name, key, version, kind, mime, size, blob_id, url, created_by,
                                created_at, note, ?, sha256 FROM files WHERE owner_kind = 'context' AND owner_id = ?""",
                             (debate_id, context_name, str(context_id))).rowcount

    def delete_files_of(self, kind: str, owner_id: str, c: sqlite3.Connection | None = None) -> int:
        """Deletes every file of a session or saved context, and the stored bytes no file uses any more."""
        with self._use(c) as c:
            n = c.execute("DELETE FROM files WHERE owner_kind = ? AND owner_id = ?", (kind, str(owner_id))).rowcount
            c.execute("DELETE FROM file_chunks WHERE blob_id NOT IN (SELECT blob_id FROM files WHERE blob_id IS NOT NULL)")
            c.execute("DELETE FROM file_blobs WHERE id NOT IN (SELECT blob_id FROM files WHERE blob_id IS NOT NULL)")
        return n

    def delete_debate(self, debate_id: str) -> bool:
        """Deletes a session: its turns, seats, comments, documents, notifications and files go (the tables that
        point at it go with it). Approvals and write checks stay on record."""
        with self._conn() as c:
            self._guard(c, debate_id)
            self.delete_files_of("debate", debate_id, c=c)
            return c.execute("DELETE FROM debates WHERE id = ?", (debate_id,)).rowcount == 1

    # --- live debates: which chat holds each side ----------------------------------------

    def seats(self, debate_id: str, c: sqlite3.Connection | None = None) -> dict[str, Seat]:
        """A session's seats by key, in the order they were made."""
        with self._use(c) as c:
            self._guard(c, debate_id)
            rows = c.execute("SELECT * FROM session_seats WHERE debate_id = ? ORDER BY id", (debate_id,)).fetchall()
        return {r["key"]: self._seat(r) for r in rows}

    @staticmethod
    def _seat(r: sqlite3.Row) -> Seat:
        return Seat(debate_id=r["debate_id"], key=r["key"], id=r["id"], app=r["app"], kind=r["kind"], label=r["label"],
                    job=r["job"], job_by=r["job_by"], job_at=r["job_at"], job_undo=r["job_undo"],
                    gives_work=bool(r["gives_work"]), must_pass=bool(r["must_pass"]),
                    runs_headless=bool(r["runs_headless"]), sees_every_version=bool(r["sees_every_version"]),
                    user_id=r["user_id"], joined_at=r["joined_at"], last_seen=r["last_seen"],
                    project=r["project"], chat=r["chat"], link=r["link"], stand_in=bool(r["stand_in"]),
                    nudged_for=r["nudged_for"], handle=r["handle"] or "", openai_session=r["openai_session"],
                    session_mismatches=r["session_mismatches"], failures=r["failures"], limit_waits=r["limit_waits"],
                    next_try_at=r["next_try_at"], wait_reason=r["wait_reason"], created_at=r["created_at"],
                    direct=to_direct(r["direct"], r["direct_people"]), saved_seat=r["saved_seat"])

    def seat_by_handle(self, handle: str) -> Seat | None:
        """The seat a chat's handle belongs to, in any of this user's debates."""
        with self._conn() as c:
            row = c.execute("SELECT * FROM session_seats WHERE handle = ?", ((handle or "").strip(),)).fetchone()
            if row is None:
                return None
            self._guard(c, row["debate_id"])
        return self._seat(row)

    def issue_handle(self, debate_id: str, key: str, c: sqlite3.Connection | None = None) -> str:
        """A new handle for this seat: whoever takes the seat now holds the debate's results for it."""
        handle = new_handle()
        self.set_seat(debate_id, key, c=c, handle=handle)
        return handle

    _SEAT_FIELDS = {"app", "kind", "label", "job", "job_by", "job_at", "job_undo", "gives_work", "must_pass",
                    "runs_headless", "sees_every_version", "user_id", "joined_at", "last_seen", "project", "chat",
                    "link", "stand_in", "nudged_for", "handle", "openai_session", "session_mismatches", "failures",
                    "limit_waits", "next_try_at", "wait_reason", "direct", "direct_people", "saved_seat"}

    def set_handed_revision(self, debate_id: str, key: str, revision: str, c: sqlite3.Connection | None = None) -> None:
        """The version id a checker seat was last shown to check: a verdict that names none counts for it."""
        with self._use(c) as c:
            c.execute("UPDATE session_seats SET handed_revision = ? WHERE debate_id = ? AND key = ?",
                      (revision, debate_id, key))

    def handed_revision(self, debate_id: str, key: str, c: sqlite3.Connection | None = None) -> str:
        with self._use(c) as c:
            row = c.execute("SELECT handed_revision FROM session_seats WHERE debate_id = ? AND key = ?",
                            (debate_id, key)).fetchone()
        return (row["handed_revision"] or "") if row else ""

    def set_handed_step(self, debate_id: str, key: str, step: str, c: sqlite3.Connection | None = None) -> None:
        """The piece of work a seat was last given and hasn't posted yet ("" once it did)."""
        with self._use(c) as c:
            c.execute("UPDATE session_seats SET handed_step = ? WHERE debate_id = ? AND key = ?", (step, debate_id, key))

    def handed_step(self, debate_id: str, key: str, c: sqlite3.Connection | None = None) -> str:
        with self._use(c) as c:
            row = c.execute("SELECT handed_step FROM session_seats WHERE debate_id = ? AND key = ?",
                            (debate_id, key)).fetchone()
        return row["handed_step"] if row else ""

    # --- a session's tasks (several.py) -----------------------------------------------------------

    def tasks_of(self, debate_id: str, c: sqlite3.Connection | None = None) -> list[Task]:
        with self._use(c) as c:
            self._guard(c, debate_id)
            rows = c.execute("SELECT * FROM session_tasks WHERE debate_id = ? ORDER BY n", (debate_id,)).fetchall()
        return [Task(id=r["id"], n=r["n"], round=r["round"], seat=r["seat_key"], waits=json.loads(r["waits_json"]),
                     state=r["state"], outcome=r["outcome"], text=r["text"], reason=r["reason"], turn_id=r["turn_id"],
                     created_at=r["created_at"], started_at=r["started_at"], ended_at=r["ended_at"]) for r in rows]

    def add_task(self, debate_id: str, n: int, round_: int, seat: str, waits: list[int], text: str, turn_id: int,
                 c: sqlite3.Connection | None = None) -> None:
        with self._use(c) as c:
            self._guard(c, debate_id)
            c.execute("""INSERT INTO session_tasks (debate_id, n, round, seat_key, waits_json, text, turn_id, created_at)
                         VALUES (?,?,?,?,?,?,?,?)""",
                      (debate_id, n, round_, seat, json.dumps(waits), text, turn_id, self.clock()))

    _TASK_FIELDS = {"state", "outcome", "reason", "waits", "started_at", "ended_at"}

    def update_task(self, task_id: int, c: sqlite3.Connection | None = None, **f) -> None:
        bad = set(f) - self._TASK_FIELDS
        if bad:
            raise ValueError(f"cannot set {bad}")
        f = {"waits_json" if k == "waits" else k: json.dumps(v) if k == "waits" else v for k, v in f.items()}
        with self._use(c) as c:
            c.execute(f"UPDATE session_tasks SET {', '.join(f'{k} = ?' for k in f)} WHERE id = ?", (*f.values(), task_id))

    def set_seat(self, debate_id: str, key: str, c: sqlite3.Connection | None = None, **fields) -> None:
        """Make a seat (if there isn't one with this key) and change its fields."""
        from board.models import AUTHORS, key_name

        if isinstance(fields.get("direct"), Direct):
            fields = {**fields, "direct": fields["direct"].mode, "direct_people": json.dumps(fields["direct"].people)}
        bad = set(fields) - self._SEAT_FIELDS
        if bad:
            raise ValueError(f"cannot set {bad}")
        if fields.get("handle") == "":  # no two seats share a handle, so "none" is NULL
            fields = {**fields, "handle": None}
        with self._use(c) as c:
            self._guard(c, debate_id)
            app = fields.get("app") or (key if key in AUTHORS else "claude")
            mode = c.execute("SELECT mode FROM debates WHERE id = ?", (debate_id,)).fetchone()
            c.execute("""INSERT OR IGNORE INTO session_seats (debate_id, key, app, label, created_at, direct)
                         VALUES (?, ?, ?, ?, ?, ?)""", (debate_id, key, app, key_name(key), self.clock(),
                                                        default_direct(mode["mode"] if mode else "").mode))
            if fields:
                cols = ", ".join(f"{k} = ?" for k in fields)
                vals = [int(v) if isinstance(v, bool) else v for v in fields.values()]
                c.execute(f"UPDATE session_seats SET {cols} WHERE debate_id = ? AND key = ?",
                          (*vals, debate_id, key))

    def acquire_seat_lease(self, debate_id: str, key: str, owner: str, seconds: float) -> bool:
        """A seat the board runs on its own holds its own lease while its CLI runs, so the session's other seats (a
        chat checking the same result) are never held up by it, and two runner threads never run it at once."""
        now = self.clock()
        with self._conn() as c:
            cur = c.execute("""UPDATE session_seats SET lease_owner = ?, lease_until = ? WHERE debate_id = ? AND key = ?
                               AND (lease_owner IS NULL OR lease_owner = ? OR lease_until < ?)""",
                            (owner, now + seconds, debate_id, key, owner, now))
            return cur.rowcount == 1

    def release_seat_lease(self, debate_id: str, key: str, owner: str) -> None:
        with self._conn() as c:
            c.execute("""UPDATE session_seats SET lease_owner = NULL, lease_until = 0 WHERE debate_id = ? AND key = ?
                         AND lease_owner = ?""", (debate_id, key, owner))

    def headless_debates(self) -> list[str]:
        """Task sessions and live debates still going that have a seat the board runs on its own."""
        with self._conn() as c:
            rows = c.execute("""SELECT DISTINCT d.id FROM debates d JOIN session_seats s ON s.debate_id = d.id
                                WHERE d.mode IN ('live', 'tasks') AND d.status IN ('open','running','in_review','finalizing')
                                AND s.runs_headless = 1 AND s.kind = 'headless' ORDER BY d.created_at""").fetchall()
        return [r["id"] for r in rows]

    def migration_note(self) -> dict | None:
        raw = self.meta_value(f"migration_v{SCHEMA_VERSION}")
        return json.loads(raw) if raw else None

    def live_debates(self) -> list[str]:
        with self._conn() as c:
            where, args = self._mine()
            rows = c.execute("""SELECT id FROM debates WHERE mode IN ('live', 'tasks')
                                AND status IN ('open','running','finalizing','waiting_limit','in_review')""" + where,
                             args).fetchall()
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
                result_id: str = "", c: sqlite3.Connection | None = None, to_user: int | None = None,
                channel: str = "phone") -> bool:
        """Queue a notification once per key. Returns False when that key was already queued. With no to_user it
        goes to the Owner's phone and the log; an email goes to one person (to_user)."""
        now = self.clock()
        with self._use(c) as c:
            cur = c.execute("""INSERT OR IGNORE INTO outbox (debate_id, key, result_id, subject, body, link, urgent,
                               created_at, next_try_at, to_user, channel) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                            (debate_id, key, result_id, subject, body, link, int(urgent), now, now, to_user, channel))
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
            if item.get("channel", "phone") == "phone":
                self.record_delivery(item["debate_id"], item["result_id"] or item["key"], DELIVERY_NOTIFY,
                                     item["subject"], c=c)

    def outbox_skipped(self, item: dict, why: str) -> None:
        """A message that can't be sent at all (no email set up): kept with the reason, never retried."""
        with self._conn() as c:
            c.execute("UPDATE outbox SET sent_at = ?, last_error = ? WHERE id = ?", (self.clock(), why[:300], item["id"]))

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
