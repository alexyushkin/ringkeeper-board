"""Turns a board file back to how version 11 left it, for the tests that open an older board: no tasks of their own, and
task sessions that go on in one line."""

import json

# The lead's test of the real product, with nothing wrong: what ends a session once every task is accepted.
WORKS = "## Tested\n- Opened it and tried every page.\n\n## Failed\nnone\n\n## Not tested\nnone\n"


def before_tasks(conn) -> None:
    conn.execute("DROP TABLE IF EXISTS session_tasks")
    for table, col in (("turns", "task_id"), ("session_seats", "handed_step")):
        if col in {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}:
            conn.execute(f"ALTER TABLE {table} DROP COLUMN {col}")
    change_settings(conn, per_task=None, rounds=None)


def change_settings(conn, **changes) -> None:
    """Every session's settings with these changed; None takes one out, as a session from before it has it."""
    for debate_id, raw in conn.execute("SELECT id, settings_json FROM debates").fetchall():
        settings = {k: v for k, v in {**json.loads(raw), **changes}.items() if v is not None or k not in changes}
        conn.execute("UPDATE debates SET settings_json = ? WHERE id = ?", (json.dumps(settings), debate_id))
