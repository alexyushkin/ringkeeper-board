"""Multi-seat: seats with their own ids and keys, found by handle; an old two-seat session migrates and runs as before;
two seats of the same app (this Claude chat leads, Claude Code works) can share a session. Fake chats only."""

import asyncio
import re
import sqlite3

import pytest

from board import live, tools
from board.store import SCHEMA_VERSION, Store
from older import WORKS, before_tasks

BRIEF = {
    "summary": "A made-up garage door company wants more calls from its website. It gets 40 visits a day and 2 calls "
               "a week.",
    "goal": "Pick one change to test first and say why.",
    "decisions_so_far": ["none yet"],
    "open_questions": ["Which change brings the most calls for the least work?"],
    "constraints": ["Budget under $500"],
}
TASK = ("## Task\nList the three cheapest website changes that could bring more calls, with a price for each.\n\n"
        "## Acceptance criteria\n- three changes, each priced\n")
RESULT = ("## Result\nThree changes: click-to-call ($0), faster page ($200), Google profile ($0).\n\n"
          "## Needs approval\n- none\n")
ACCEPT = "## Verdict\naccept\n\n## Notes\nAll three priced and cheap enough.\n"


def id_of(text: str) -> str:
    return re.search(r"(?:Live debate|Task session) (d[0-9a-f]{8})", text).group(1)


def handle_of(text: str) -> str:
    return re.search(r"handle for d[0-9a-f]{8}: (h-[0-9a-f]+)", text).group(1)


def open_(env, app="claude", mode="live", **kw) -> str:
    return tools.open_debate(env.store, env.settings, title=kw.pop("title", "Two"), brief=BRIEF, documents=None,
                             invite=None, focus="", max_rounds=None, mode=mode, client=None, caller_app=app, **kw)


def wait(env, app, debate_id, handle=""):
    return asyncio.run(live.wait_for_turn(env.store, env.settings, app, debate_id, wait=0, poll=0.01, handle=handle))


def post(env, app, debate_id, text, handle=""):
    return live.post_turn(env.store, env.settings, env.runner, app, debate_id, text, handle=handle)


def test_each_seat_has_an_id_and_a_key_and_is_found_by_handle(env):
    debate_id = id_of(open_(env))
    seats = list(env.store.seats(debate_id).values())
    assert [(x.key, x.app, x.label) for x in seats] == [("claude", "claude", "Claude"), ("gpt", "gpt", "ChatGPT")]
    assert len({x.id for x in seats}) == 2
    h = handle_of(live.join(env.store, env.settings, "gpt", debate_id))
    assert env.store.seats(debate_id)["gpt"].handle == h
    with pytest.raises(live.LiveError, match="is for the ChatGPT seat"):
        post(env, "claude", debate_id, "x", h)


def test_this_claude_chat_leads_and_a_second_claude_chat_or_claude_code_works(env):
    opened = open_(env, mode="tasks", title="Same app", other_app="claude", other_label="Claude Code")
    debate_id, lead = id_of(opened), handle_of(opened)
    assert "it assigns tasks to Claude Code" in opened
    assert [(x.key, x.app, x.label, x.gives_work) for x in env.store.seats(debate_id).values()] == \
        [("claude", "claude", "Claude", True), ("s2", "claude", "Claude Code", False)]
    joined = live.join(env.store, env.settings, "claude", debate_id, "", "Claude Code in the repo")
    assert f"is the worker in task session {debate_id}" in joined
    worker = handle_of(joined)
    assert "Write task 1" in wait(env, "claude", debate_id, lead)
    assert "Not posted" not in post(env, "claude", debate_id, TASK, lead)
    assert "Task 1 from the Claude chat" in wait(env, "claude", debate_id, worker)
    # The lead's handle can't post the worker's result.
    assert "It isn't this chat's turn" in post(env, "claude", debate_id, RESULT, lead)
    assert "Not posted" not in post(env, "claude", debate_id, RESULT, worker)
    assert "The Claude Code chat's result for task 1" in wait(env, "claude", debate_id, lead)
    assert "finished" in post(env, "claude", debate_id, ACCEPT, lead)
    post(env, "claude", debate_id, WORKS, lead)
    assert env.store.get_debate(debate_id).status == "done"
    # Each turn points at its seat's id.
    ids = {x.key: x.id for x in env.store.seats(debate_id).values()}
    assert [(t.author, t.seat_id) for t in env.store.turns(debate_id)] == \
        [("claude", ids["claude"]), ("s2", ids["s2"]), ("claude", ids["claude"]),
         ("claude", ids["claude"])]  # the last one is the lead's test


def test_a_chat_without_a_handle_still_finds_its_seat_by_app(env):
    debate_id = id_of(open_(env, app="gpt", title="No handle"))
    live.join(env.store, env.settings, "claude", debate_id)
    with pytest.raises(live.LiveError, match="is the chat that opened it"):
        live.join(env.store, env.settings, "gpt", debate_id)


def test_join_names_a_seat_and_refuses_one_that_is_not_for_this_app(env):
    opened = open_(env, mode="tasks", title="Named")
    debate_id = id_of(opened)
    with pytest.raises(live.LiveError, match='has no seat "Reviewer"'):
        live.join(env.store, env.settings, "gpt", debate_id, seat="Reviewer")
    with pytest.raises(live.LiveError, match="not this ChatGPT chat"):
        live.join(env.store, env.settings, "gpt", debate_id, seat="Claude")


def test_a_version_7_board_moves_to_seats_with_ids_and_the_session_runs_on(env, tmp_path):
    path = tmp_path / "old.db"
    store = Store(path, clock=env.clock)
    env.store = store
    env.runner.store = store
    debate_id = id_of(open_(env, mode="tasks", title="Old one"))
    live.join(store, env.settings, "gpt", debate_id, "Business", "Old worker")
    wait(env, "claude", debate_id)
    post(env, "claude", debate_id, TASK)
    from board import debates

    debates.add_comment(store, debate_id, "Keep it under $500.")
    # Make it look like a version 7 board: seats in live_seats, reads in the old columns.
    conn = sqlite3.connect(path)
    conn.executescript("""
        INSERT INTO live_seats (debate_id, author, joined_at, last_seen, project, chat, handle)
            SELECT debate_id, key, joined_at, last_seen, project, chat, handle FROM session_seats;
        UPDATE comments SET read_by_claude_turn = 1, shown_claude_at = 5;
        DELETE FROM comment_reads; DELETE FROM session_seats;
        UPDATE turns SET seat_id = NULL; UPDATE debates SET partner = '';
        UPDATE meta SET value = '7' WHERE key = 'schema_version';
    """)
    before_tasks(conn)
    conn.commit()
    conn.close()
    cid = sqlite3.connect(path).execute("SELECT id FROM comments").fetchone()[0]
    store = Store(path, clock=env.clock)
    env.store, env.runner.store = store, store
    note = store.migration_note()
    assert note["from"] == 7 and note["to"] == SCHEMA_VERSION and f"before-v{SCHEMA_VERSION}" in note["backup"]
    assert note["after"] == {"seats": 2, "turns_with_seat": 1, "comment_reads": 1}
    seats = list(store.seats(debate_id).values())
    assert [(x.key, x.label, x.gives_work, x.chat) for x in seats] == \
        [("claude", "Claude", True, ""), ("gpt", "ChatGPT", False, "Old worker")]
    assert store.get_debate(debate_id).partner == ""  # old sessions keep none: it is the other app
    assert store.comments(debate_id)[0].read_by["claude"] == 1
    assert sqlite3.connect(store.backup).execute("SELECT COUNT(*) FROM live_seats").fetchone()[0] == 2
    # The worker carries on as before.
    assert "Task 1 from the Claude chat" in wait(env, "gpt", debate_id)
    # It still has to answer the comment it was shown.
    reply = f"{RESULT}\n## Replies to comments\n- c{cid}: All three stay under $500.\n"
    assert "Not posted" not in post(env, "gpt", debate_id, reply)
