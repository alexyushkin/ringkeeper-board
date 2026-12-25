"""Grok holds a seat like Claude and ChatGPT do, on the Python board. The same cases as cloud/test/grok.test.ts, plus
what only this board has: stand-ins, background debates and seats that run on their own, which Grok never gets."""

import asyncio
import re

import pytest

from board import debates, live, seats, tools, web
from board.auth import AGENT_SIDES
from board.models import DISPLAY, is_grok, other
from conftest import GOOD_BRIEF
from test_headless_seats import BRIEF, RESULT, TASK, handle_of
from test_live import CONCLUSION, SIGNOFF, post, turn_text, wait
from test_server import board, call, sign_in, text  # noqa: F401  (board is a fixture)

PASS = "## Verdict\npass\n\n## Notes\nEvery price matches the brief.\n"
SUMMARY = ("The made-up spring menu for Harbor Bakery: six best sellers, prices from the brief, allergy notes on each, "
           "and a line about pickup.")


def open_(env, caller, mode="live", **kw):
    args = dict(title="Spring menu", brief=GOOD_BRIEF, documents=None, invite=None, focus="", max_rounds=1, mode=mode,
                client=None, caller_app=caller, notifier=env.notifier)
    out = tools.open_debate(env.store, env.settings, **{**args, **kw})
    return out, env.store.get_debate(re.search(r"d[0-9a-f]{8}", out).group(0))


# --- which app is calling ---------------------------------------------------------------------------


@pytest.mark.parametrize("name,yes", [("Grok", True), ("grok", True), ("xAI connector", True), ("Claude", False),
                                      ("ChatGPT", False), ("Groker", False), ("", False)])
def test_grok_is_known_by_its_own_name_only(name, yes):
    assert is_grok(name) is yes


def test_the_app_is_read_from_the_user_agent_too():
    assert tools.app_from_user_agent("Grok/1.0") == "grok"
    assert tools.app_from_user_agent("openai-mcp/1.0.0") == "gpt"
    assert tools.app_from_user_agent("python-httpx/0.27") is None


def test_grok_signs_in_and_debates_over_http(board):  # noqa: F811
    base, store = board
    ua = "python-httpx/0.27"  # nothing in the call itself says Grok: the board goes by the sign-in's name
    grok, stranger = sign_in(base, ua, name="Grok"), sign_in(base, ua, name="Some Other App")
    offered, res = asyncio.run(call(base, grok, ua, "open_debate", {"title": "After-hours calls", "brief": GOOD_BRIEF}))
    assert not res.is_error and "holds the Grok side" in text(res) and "your Claude chat" in text(res)
    assert "grok" in str(offered["open_debate"].input_schema["properties"]["other_app"])
    assert "grok" in str(offered["add_seat"].input_schema["properties"]["app"])
    d = store.list_debates()[0]
    assert (d.origin, d.partner) == ("grok", "claude")
    _, res = asyncio.run(call(base, stranger, ua, "join_debate", {"debate_id": d.id}))
    assert res.is_error and "Claude, ChatGPT and Grok" in text(res)


def test_an_app_cant_ask_for_groks_seat_through_its_scopes(board, env):  # noqa: F811
    from board.auth import BoardOAuth, signed_in_app

    base, _ = board
    oauth = BoardOAuth(env.settings.db_path, base)
    tok = asyncio.run(oauth.load_access_token(sign_in(base, "x", name="Some Other App", scope="board app:grok")))
    assert signed_in_app(tok) is None
    assert signed_in_app(asyncio.run(oauth.load_access_token(sign_in(base, "x", name="Grok")))) == "grok"


# --- debates ----------------------------------------------------------------------------------------


def test_claude_and_grok_debate_to_a_conclusion(env):
    out, d = open_(env, "claude", other_app="grok")
    assert "your Grok chat" in out and d.partner == "grok"
    with pytest.raises(debates.DebateError, match="waiting for a ChatGPT chat"):
        live.join(env.store, env.settings, "gpt", d.id)
    with pytest.raises(debates.DebateError, match="Join from Grok instead"):
        live.join(env.store, env.settings, "claude", d.id)
    assert "holds the Grok side" in live.join(env.store, env.settings, "grok")  # no id: the waiting one
    post(env, "claude", d, turn_text())
    assert "New from the Claude side" in wait(env, "grok", d)
    post(env, "grok", d, turn_text(agree=True, issues=()))
    post(env, "claude", d, CONCLUSION)
    assert "OUTCOME: AGREED. Grok signed off" in post(env, "grok", d, SIGNOFF)
    assert env.calls() == []


def test_who_each_app_picks_when_nobody_names_the_other():
    assert [other(x) for x in ("claude", "gpt", "grok")] == ["gpt", "claude", "claude"]


def test_no_fresh_copy_ever_stands_in_for_grok_but_the_user_is_reminded(env):
    out, d = open_(env, "claude", other_app="grok")
    assert "fresh Grok copy" not in out and "fresh Grok copy" not in env.notifier.sent[-1][1]
    live.join(env.store, env.settings, "grok", d.id)
    post(env, "claude", d, turn_text())
    env.clock.t += env.settings.live_nudge + 1
    assert live.check(env.store, env.settings, env.notifier, d.id) is False
    subject, body = env.notifier.sent[-1]
    assert subject == "Your Grok chat stopped: Spring menu" and "takes over" not in body
    env.clock.t += env.settings.live_wait * 3
    assert live.check(env.store, env.settings, env.notifier, d.id) is False
    env.runner.tick()
    assert not env.store.seats(d.id)["grok"].stand_in and env.calls() == []


def test_claude_still_gets_a_stand_in_against_grok(env):
    out, d = open_(env, "grok")
    assert "a fresh Claude copy takes that side" in out
    post(env, "grok", d, turn_text())
    env.clock.t += env.settings.live_wait + 1
    assert live.check(env.store, env.settings, env.notifier, d.id) is True
    assert env.store.seats(d.id)["claude"].stand_in


def test_a_background_debate_from_a_grok_chat_is_between_claude_and_chatgpt(env):
    out, d = open_(env, "grok", mode="handoff")
    assert (d.origin, d.partner) == ("claude", "gpt") and "Grok" not in out
    with pytest.raises(debates.DebateError, match="can only run Claude and ChatGPT"):
        debates.start_debate(env.store, env.settings, title="x", brief=GOOD_BRIEF, origin="grok")


# --- task sessions with all three apps --------------------------------------------------------------


def session(env, **switches):
    out, d = open_(env, "claude", mode="tasks", brief=BRIEF, max_rounds=None)
    lead = handle_of(out)
    seats.add_seat(env.store, env.settings, "claude", d.id, lead, app="grok", label="Fact-checker",
                   job="fact-check every claim", switches={"must_pass": True, **switches},
                   users_words="Bring in Grok as the fact-checker: fact-check every claim.")
    worker = handle_of(live.join(env.store, env.settings, "gpt", d.id))
    return d, lead, worker, handle_of(live.join(env.store, env.settings, "grok", d.id, seat="Fact-checker"))


def test_the_result_reaches_claude_only_once_grok_passed_that_version(env):
    d, lead, worker, check = session(env)

    def turn(app, handle):
        return asyncio.run(live.wait_for_turn(env.store, env.settings, app, d.id, wait=0, poll=0.01, handle=handle))

    live.post_turn(env.store, env.settings, env.runner, "claude", d.id, TASK, handle=lead)
    said = live.post_turn(env.store, env.settings, env.runner, "gpt", d.id, RESULT, handle=worker)
    assert "Fact-checker must pass it" in said and "result for task 1" not in turn("claude", lead)
    asked = turn("grok", check)
    assert "fact-check every claim" in asked
    line = re.search(r"## Checked\nv\d+-[0-9a-f]{12}", asked).group(0)
    assert "Not posted" not in live.post_turn(env.store, env.settings, env.runner, "grok", d.id, f"{line}\n\n{PASS}",
                                              handle=check)
    assert "result for task 1" in turn("claude", lead)


def test_a_grok_seat_cant_run_on_its_own(env):
    with pytest.raises(debates.DebateError, match="a Grok seat stays a chat"):
        session(env, runs_headless=True)
    d, lead, _, _ = session(env)
    seat = next(x for x in env.store.seats(d.id).values() if x.app == "grok")
    with pytest.raises(debates.DebateError, match="a Grok seat stays a chat"):
        seats.check_switches(env.store, env.settings, d, seat, {"runs_headless": True})
    page = web.seats_panel(d, list(env.store.seats(d.id).values()), True)
    assert "Grok chat" in page and "a Grok seat stays a chat" in page


def test_grok_is_not_a_side_for_agent_keys():
    assert set(AGENT_SIDES) == {"claude", "gpt"} and "grok" in DISPLAY


def test_at_grok_reaches_the_grok_seat(env):
    from board.team import comment_label

    _, d = open_(env, "claude", other_app="grok")
    debates.add_comment(env.store, d.id, "@grok check the scone price")
    c = env.store.comments(d.id)[-1]
    assert c.addressed_to == "grok" and "to Grok" in comment_label(c)


# --- saved contexts ---------------------------------------------------------------------------------


def test_a_grok_chats_saved_context_says_where_it_came_from_and_who_can_read_it(env):
    def save(app, name):
        return tools.save_context(env.store, env.settings, caller_app=app, name=name, summary=SUMMARY)

    out = save("grok", "Menu ideas")
    assert "(from Grok)" in out and "any chat in Claude or ChatGPT" in out
    assert "any chat in ChatGPT or Grok" in save("claude", "Menu prices")
    assert "1 saved context(s)" in tools.list_contexts(env.store, env.settings, "menu", "grok")
