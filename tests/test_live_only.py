"""Live-only boards (the desktop app): only the user's own chats take turns. No background debates, no fresh
copy ever stands in, and nothing ever starts the Claude or Codex command line."""

import asyncio

import pytest

from board import debates, live, tools
from board.auth import BoardOAuth
from board.cli import build_runner
from board.server import build_mcp
from test_live import open_live, post, turn_text


@pytest.fixture
def live_only(env):
    env.settings.live_only = True
    return env


def test_background_debates_are_refused(live_only):
    env = live_only
    with pytest.raises(debates.DebateError, match="your own chats only"):
        tools.open_debate(env.store, env.settings, title="x", brief={}, documents=None, invite=None, focus="",
                          max_rounds=None, mode="handoff", client=None, caller_app="claude", notifier=env.notifier)


def test_a_quiet_chat_gets_a_reminder_but_never_a_stand_in(live_only):
    env = live_only
    text, d = open_live(env)
    assert "fresh" not in text.lower() and "fresh" not in env.notifier.sent[-1][1].lower()
    live.join(env.store, env.settings, "claude", d.id)
    post(env, "gpt", d, turn_text())
    env.clock.t += env.settings.live_wait * 4
    assert live.check(env.store, env.settings, env.notifier, d.id) is False
    assert not env.store.seats(d.id)["claude"].stand_in
    subject, body = env.notifier.sent[-1]
    assert subject == "Your Claude chat stopped: After-hours calls" and "fresh" not in body.lower()
    assert env.calls() == []


def test_no_model_logins_and_no_background_wording(live_only, tmp_path):
    env = live_only
    runner = build_runner(env.settings, env.store)
    assert runner.agents == {}
    mcp = build_mcp(env.store, env.settings, BoardOAuth(env.settings.db_path, env.settings.public_url), runner)
    assert "handoff" not in mcp.instructions and "fresh copies" not in mcp.instructions
    assert "fresh copies of both models" not in tools_help(mcp)


def test_a_full_board_still_offers_background_debates(env):
    mcp = build_mcp(env.store, env.settings, BoardOAuth(env.settings.db_path, env.settings.public_url))
    assert 'Use mode "handoff"' in mcp.instructions and "%HANDOFF%" not in mcp.instructions


def tools_help(mcp) -> str:
    return " ".join(t.description or "" for t in asyncio.run(mcp.list_tools()))
