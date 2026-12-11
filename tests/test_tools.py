import asyncio

import pytest

from board import debates, tools
from board.models import Turn
from conftest import GOOD_BRIEF


def open_(env, **kw):
    args = dict(title="After-hours calls", brief=GOOD_BRIEF, documents=None, invite=None, focus="",
                max_rounds=4, mode="handoff", client=None, caller_app=None)
    args.update(kw)
    return tools.open_debate(env.store, env.settings, **args)


def only_id(env):
    return env.store.list_debates()[0].id


def test_open_debate_from_chatgpt_brings_in_claude(env):
    text = open_(env, caller_app="gpt")
    d = env.store.get_debate(only_id(env))
    assert d.origin == "gpt" and d.settings.max_rounds == 4
    assert "ChatGPT (a fresh copy working from your brief) proposes first, then Claude" in text
    assert f'follow_debate with debate_id "{d.id}"' in text and f"/d/{d.id}" in text


def test_invite_decides_who_joins(env):
    open_(env, caller_app="gpt", invite="chatgpt")  # odd, but explicit invite wins
    assert env.store.get_debate(only_id(env)).origin == "claude"


def test_user_agents():
    assert tools.app_from_user_agent("Claude-User") == "claude"
    assert tools.app_from_user_agent("openai-mcp/1.0.0") == "gpt"
    assert tools.app_from_user_agent("curl/8") is None


def test_thin_brief_comes_back_as_a_fixable_error(env):
    with pytest.raises(debates.DebateError) as e:
        open_(env, brief={"goal": "x"})
    assert "summary is missing" in str(e.value) and "Fix these and try again" in str(e.value)


def test_documents_are_attached(env):
    open_(env, documents=[{"name": "prices.md", "content": "A: $300/mo"}, {"name": "empty", "content": " "}])
    docs = env.store.documents(only_id(env))
    assert [d.name for d in docs] == ["prices.md"]


def add_turn(env, debate_id, n, kind="turn", agree=False):
    env.store.add_turn(Turn(debate_id=debate_id, round=1, author="claude" if n % 2 else "gpt",
                            role="proposer", kind=kind, content=f"## Position\nTurn {n} text\n",
                            agree=agree, sections={"Position": f"Turn {n} text", "Verdict": "sign-off"},
                            started_at=env.clock(), finished_at=env.clock()))


def test_follow_returns_new_turns_and_the_next_after_turn(env):
    open_(env)
    d_id = only_id(env)
    add_turn(env, d_id, 1)
    add_turn(env, d_id, 2)
    text = asyncio.run(tools.follow_debate(env.store, env.settings, d_id, 0, wait=0))
    assert "Turn 1: round 1" in text and "Turn 2" in text and "after_turn 2" in text
    text = asyncio.run(tools.follow_debate(env.store, env.settings, d_id, 2, wait=0))
    assert "Still in progress" in text and "after_turn 2" in text


def test_follow_wakes_up_when_a_turn_arrives(env):
    open_(env)
    d_id = only_id(env)

    async def scenario():
        async def later():
            await asyncio.sleep(0.2)
            add_turn(env, d_id, 1)
        task = asyncio.create_task(later())
        text = await tools.follow_debate(env.store, env.settings, d_id, 0, wait=5, poll=0.05)
        await task
        return text

    assert "Turn 1" in asyncio.run(scenario())


def test_conclusion_only_when_done(env):
    open_(env)
    d_id = only_id(env)
    assert "not finished yet" in tools.get_conclusion(env.store, env.settings, d_id)
    add_turn(env, d_id, 1, kind="conclusion")
    add_turn(env, d_id, 2, kind="signoff")
    env.store.transition(d_id, "start_final")
    env.store.transition(d_id, "signed_off")
    text = tools.get_conclusion(env.store, env.settings, d_id)
    assert text.startswith("# Conclusion: After-hours calls") and "signed off on it" in text


def test_status_comment_and_list(env):
    open_(env)
    d_id = only_id(env)
    assert "Claude is writing the round 1 proposer turn now" in tools.get_status(env.store, env.settings, d_id,
                                                                                    now=env.clock())
    assert "next turn" in tools.add_comment(env.store, env.settings, d_id, "Keep the emergency line.")
    assert d_id in tools.list_debates(env.store, env.settings)
    assert "must be one of" in tools.list_debates(env.store, env.settings, "bogus")
    with pytest.raises(debates.DebateError):
        tools.get_status(env.store, env.settings, "nope")


def test_rounds_are_capped_and_the_limits_are_explained(env):
    env.settings.rounds_cap, env.settings.debate_hours = 4, 6
    text = open_(env, max_rounds=9)
    d = env.store.get_debate(only_id(env))
    assert d.settings.max_rounds == 4 and d.settings.time_limit_hours == 6
    assert "up to 4 round(s) (you asked for 9; this board allows at most 4)" in text
    assert "moves to the conclusion after 6 hours" in text


def test_default_rounds_come_from_the_board(env):
    env.settings.max_rounds = 3
    open_(env, max_rounds=None)
    assert env.store.get_debate(only_id(env)).settings.max_rounds == 3


def test_open_debate_description_says_how_to_choose_rounds(env):
    import asyncio

    from board.auth import BoardOAuth
    from board.server import build_mcp

    env.settings.rounds_cap, env.settings.max_rounds = 4, 3
    mcp = build_mcp(env.store, env.settings, BoardOAuth(env.settings.db_path, env.settings.public_url))
    tool = next(t for t in asyncio.run(mcp.list_tools()) if t.name == "open_debate")
    assert "1 for a quick check" in tool.description and "allows at most 4" in tool.description
