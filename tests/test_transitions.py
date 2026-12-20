"""The status table and the rules around it: one shared table, used everywhere, that never lets paused, waiting
or stopped turn into done. Plus the Codex usage-limit check that once threw away good turns."""

import json
from pathlib import Path

import pytest

from board import debates, tasks, transitions
from board.agents import CodexAgent
from board.store import SCHEMA_VERSION
from board.transitions import TransitionRefused
from conftest import GOOD_BRIEF

ROOT = Path(__file__).resolve().parent.parent


def test_every_copy_of_the_table_matches_the_shared_one():
    shared = (ROOT / "shared" / "transitions.json").read_text(encoding="utf-8")
    for copy in (ROOT / "src" / "board" / "transitions.json", ROOT / "cloud" / "src" / "transitions.json"):
        if copy.exists():
            assert copy.read_text(encoding="utf-8") == shared, f"{copy} differs: run scripts/sync_shared.py"


def test_the_table_never_allows_a_forbidden_change():
    table = json.loads((ROOT / "shared" / "transitions.json").read_text(encoding="utf-8"))
    never = transitions.never_pairs()
    for name, t in table["triggers"].items():
        assert set(t["from"]) | set(t["to"]) <= set(table["statuses"]), name
        for a in t["from"]:
            for b in t["to"]:
                assert (a, b) not in never, f"{name} allows {a} -> {b}"
    # Only the sign-off (debates) and the lead's last review (task sessions) can end in done.
    into_done = {n for n, t in table["triggers"].items() if "done" in t["to"]}
    assert into_done == {"signed_off", "tasks_ended"}
    assert table["triggers"]["signed_off"]["guard"] == "conclusion_and_signoff"
    assert table["triggers"]["tasks_ended"]["guard"] == "task_outcome"
    # Effects the code carries out with the change; an unknown one would silently do nothing.
    effects = {e for t in table["triggers"].values() for e in t.get("effects", [])}
    assert effects <= {"supersede_conclusion"}
    assert table["triggers"]["user_stop"]["to"] == ["stopped"]  # a stopped debate is never "failed"


def test_status_can_only_change_through_the_table(env):
    d = debates.start_debate(env.store, env.settings, title="t", brief=GOOD_BRIEF)
    with pytest.raises(ValueError, match="use transition"):
        env.store.update_debate(d.id, status="done")
    with pytest.raises(TransitionRefused, match="signed off"):
        env.store.transition(d.id, "start_final")
        env.store.transition(d.id, "signed_off")  # no conclusion yet: the guard refuses
    assert env.store.get_debate(d.id).status == "finalizing"


def test_paused_and_limit_waiting_never_go_straight_to_done(env):
    d = debates.start_debate(env.store, env.settings, title="t", brief=GOOD_BRIEF)
    debates.pause(env.store, d.id)
    with pytest.raises(TransitionRefused, match="paused"):
        env.store.transition(d.id, "signed_off")
    debates.resume(env.store, d.id)
    env.store.transition(d.id, "limit_hit")
    with pytest.raises(TransitionRefused):
        env.store.transition(d.id, "signed_off")
    debates.stop(env.store, d.id)
    for trigger in transitions.TRIGGERS:
        with pytest.raises(TransitionRefused):
            env.store.transition(d.id, trigger)


def test_waiting_for_approval_only_moves_on_with_approve_or_decline(env):
    from board import tools

    tools.open_debate(env.store, env.settings, title="Tasks", brief=GOOD_BRIEF, documents=None, invite=None, focus="",
                      max_rounds=None, mode="tasks", client=None, caller_app="gpt")
    d = env.store.list_debates()[0]
    env.store.transition(d.id, "start_turn")
    env.store.transition(d.id, "needs_approval", wait_reason="Waiting for your approval: pay $200")
    for fn in (debates.resume, debates.finalize_now, debates.pause):
        with pytest.raises(TransitionRefused, match="waiting for your approval"):
            fn(env.store, d.id)
    with pytest.raises(debates.DebateError, match="Nothing in this session"):
        tasks.decide(env.store, d.id, approve=True)  # nothing pending in the turns, so nothing to approve
    debates.stop(env.store, d.id)  # Stop still works
    assert env.store.get_debate(d.id).status == "stopped"


def test_an_old_board_file_moves_to_the_new_statuses(tmp_path):
    import sqlite3

    from board.store import Store

    path = tmp_path / "board.db"
    Store(path)
    conn = sqlite3.connect(path)
    now = 1e12
    conn.executescript(f"""
        INSERT INTO debates (id, title, status, origin, mode, brief_json, wait_reason, limit_waits, next_run_at,
                             created_at, updated_at)
        VALUES ('d00000001', 'Approval', 'paused', 'gpt', 'tasks', '{{}}', 'Waiting for your approval: pay', 0, 0, 1, 1),
               ('d00000002', 'Limit', 'running', 'claude', 'handoff', '{{}}', 'ChatGPT reached its usage limit. Trying again at 15:34.', 1, {now}, 1, 1),
               ('d00000003', 'Paused', 'paused', 'claude', 'handoff', '{{}}', 'Paused by you.', 0, 0, 1, 1);
        UPDATE meta SET value = '3' WHERE key = 'schema_version';
    """)
    conn.commit()
    conn.close()
    store = Store(path)
    assert [store.get_debate(f"d0000000{i}").status for i in (1, 2, 3)] == ["waiting_approval", "waiting_limit", "paused"]
    # It kept a copy of the old file first, untouched by the migration.
    assert store.backup is not None and store.backup.name.startswith(f"board.before-v{SCHEMA_VERSION}-")
    old = sqlite3.connect(store.backup)
    assert old.execute("SELECT status FROM debates ORDER BY id").fetchall() == [("paused",), ("running",), ("paused",)]
    assert old.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone() == ("3",)
    old.close()
    assert Store(path).backup is None  # already up to date: no second copy


def codex_read(tmp_path, events: list[dict], stderr: str, code: int, answer: str | None):
    log = tmp_path / "log.jsonl"
    log.write_text("\n".join(json.dumps(e) for e in events), encoding="utf-8")
    out = tmp_path / "out.md"
    if answer is not None:
        out.write_text(answer, encoding="utf-8")
    from board.config import Settings

    return CodexAgent(Settings(data_dir=tmp_path)).read(code, stderr, out, log, 60)


def test_a_good_codex_turn_is_kept_even_when_a_web_search_logged_429(tmp_path):
    turn = "## Position\nPick option B.\n"
    events = [{"type": "item.completed", "item": {"type": "web_search", "query": "prices"}},
              {"type": "turn.completed"}]
    res = codex_read(tmp_path, events, "web_search: HTTP 429 Too Many Requests, retrying (rate limit)", 0, turn)
    assert res.status == "ok" and res.text == turn


def test_only_codex_error_events_count_as_a_usage_limit(tmp_path):
    msg = "You’ve hit your usage limit. Try again at 3:33 PM."
    res = codex_read(tmp_path, [{"type": "error", "message": msg}, {"type": "turn.failed", "error": {"message": msg}}],
                     "", 1, None)
    assert res.status == "limit" and res.reset_at
    noisy = codex_read(tmp_path, [{"type": "error", "message": "stream disconnected"}], "429 rate limit in a tool", 1, None)
    assert noisy.status == "failed"  # a crash with a noisy stderr is a failure, not a usage limit
