"""The board's side of the worker: the key, the page and the two addresses. The same cases as cloud/test/worker.test.ts;
the timing cases are in shared/scenarios.json, which both boards run."""

import asyncio
import json
import re

import httpx2
import pytest

from board import live, team, tools, worker_seats
from board.store import OWNER_ID
from conftest import GOOD_BRIEF
from test_headless import agent_call, make_key, web
from test_server import board, text  # noqa: F401  (board is a fixture)


def open_session(store, env):
    opened = tools.open_debate(store, env.settings, title="Spring menu", brief=GOOD_BRIEF, documents=None, invite=None,
                               focus="", client=None, max_rounds=None, caller_app="claude", mode="tasks",
                               other_app="claude", other_label="Site code")
    debate_id = re.search(r"d[0-9a-f]{8}", opened).group(0)
    lead = re.search(r"h-[0-9a-f]+", opened).group(0)
    key = worker_seats.make_key(team.debate_access(store, OWNER_ID, debate_id), debate_id, seat_key(store, debate_id))
    return debate_id, lead, key


def seat_key(store, debate_id, label="Site code"):
    return next(x.key for x in store.seats(debate_id).values() if x.label == label)


TASK = ("## Task\nWrite the spring menu page: six items with prices and allergy notes, in plain English.\n\n"
        "## Acceptance criteria\n- six items, each priced\n")
RESULT = "## Result\nSix items with prices and allergy notes.\n\n## Needs approval\n- none\n"


def ask(base, key, path, body):
    return httpx2.post(f"{base}{path}", json=body, headers={"Authorization": f"Bearer {key}"}, timeout=10)


def test_the_two_addresses_hand_out_work_take_one_answer_and_refuse_a_wrong_key(board, env):
    base, store = board
    debate_id, lead, key = open_session(store, env)
    assert ask(base, key, "/worker/next", {"instance": "pc-1"}).json()["state"] == "wait"
    live.post_turn(store, env.settings, env.runner, "claude", debate_id, TASK, handle=lead)
    work = ask(base, key, "/worker/next", {"instance": "pc-1"}).json()
    assert work["state"] == "work" and "post_turn" not in work["turn"] and "Your last message is posted" in work["turn"]
    answer = {"instance": "pc-1", "step": work["step"], "content": RESULT}
    assert ask(base, key, "/worker/post", answer).json()["status"] == "posted"
    assert ask(base, key, "/worker/post", answer).json()["status"] == "already"
    assert ask(base, "rbw_" + "0" * 64, "/worker/next", {}).status_code == 401
    assert ask(base, "x", "/worker/post", answer).status_code == 401
    assert httpx2.post(f"{base}/worker/next", content=b"nope", headers={"Authorization": f"Bearer {key}"}).status_code == 400


def test_the_key_is_shown_once_on_the_page_and_never_kept(board, env):
    base, store = board
    debate_id, _, _ = open_session(store, env)
    seat, c = seat_key(store, debate_id), web(base)
    r = c.post(f"{base}/d/{debate_id}/seat/{seat}/worker")
    key = re.search(r"rbw_[0-9a-f]{64}", r.text).group(0)
    assert r.status_code == 200 and "board worker add" in r.text and r.headers["cache-control"] == "no-store"
    page = c.get(f"{base}/d/{debate_id}").text
    assert key not in page and "waiting for the worker to start" in page and "Take it back from the worker" in page
    with store._conn() as db:
        assert key not in json.dumps([dict(x) for x in db.execute("SELECT * FROM worker_keys")])
    assert httpx2.post(f"{base}/d/{debate_id}/seat/{seat}/worker").headers["location"] == "/login"
    assert "The lead stays your own chat" in c.post(f"{base}/d/{debate_id}/seat/claude/worker").text
    assert c.post(f"{base}/d/{debate_id}/seat/{seat}/worker/remove").status_code == 303
    assert ask(base, key, "/worker/next", {}).status_code == 401


def test_an_agent_key_without_a_handle_cant_act_as_the_lead(board, env):
    base, store = board
    debate_id, lead, _ = open_session(store, env)
    key = make_key(web(base), base, side="claude")
    for name, args in (("post_turn", {"content": TASK}), ("wait_for_turn", {}), ("set_my_job", {"job": "lead everything"}),
                       ("post_as_me", {"words": "I approve this."})):
        got = asyncio.run(agent_call(base, key, name, {"debate_id": debate_id, **args}))
        assert got.is_error and "which seat it holds" in text(got), name
    assert store.turns(debate_id) == []
    got = asyncio.run(agent_call(base, key, "post_turn", {"debate_id": debate_id, "content": TASK, "handle": lead}))
    assert not got.is_error
