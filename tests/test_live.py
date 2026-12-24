"""Live debates: the user's own chats take the turns. No real chat app here: the tests call the tools the way a
chat would, and the stand-in copy is the fake CLI."""

import asyncio

import pytest

from board import debates, live, tools
from conftest import GOOD_BRIEF


def turn_text(agree=False, issues=("cost unclear",)):
    open_issues = "\n".join(f"- {i}" for i in issues)
    return ("## Position\nUse an answering service for nights and weekends, reviewed after a month.\n\n"
            "## Evidence\n- Missed-call log from the chat.\n\n## Objections\n- Weakness 1: cost per call.\n"
            "- Weakness 2: script quality.\n\n## Alternatives\n- AI voice agent\n\n"
            f"## Open issues\n{open_issues}\n\n## Agree\n{'yes' if agree else 'no'}\n")


CONCLUSION = ("## Decision\nUse an answering service for nights and weekends and review it after a month.\n\n"
              "## Reasoning\nCheapest safe option.\n\n## Tradeoffs\nLess flexible.\n\n"
              "## Unresolved disagreements\nnone\n\n## Next steps\n- Sign up.\n")
SIGNOFF = "## Verdict\nsign-off\n\n## Notes\nFair.\n"


def open_live(env, other_chat="Business project, chat After-hours"):
    text = tools.open_debate(env.store, env.settings, title="After-hours calls", brief=GOOD_BRIEF, documents=None,
                             invite=None, focus="", max_rounds=1, mode="live", client=None, caller_app="gpt",
                             other_chat=other_chat, notifier=env.notifier)
    return text, env.store.list_debates()[0]


def wait(env, app, d, seconds=0):
    return asyncio.run(live.wait_for_turn(env.store, env.settings, app, d.id, wait=seconds, poll=0.01))


def post(env, app, d, text):
    return live.post_turn(env.store, env.settings, env.runner, app, d.id, text)


def test_opening_chat_holds_its_side_and_the_user_is_told_how_to_bring_in_the_other(env):
    text, d = open_live(env)
    assert d.mode == "live" and d.origin == "gpt" and d.settings.turn_interval == 0
    seats = env.store.seats(d.id)
    assert seats["gpt"].joined and not seats["claude"].joined and seats["claude"].chat.startswith("Business")
    assert f'join the board debate {d.id}' in text and "wait_for_turn" in text
    subject, body = env.notifier.sent[-1]
    assert subject == "Bring in Claude: After-hours calls" and f"join the board debate {d.id}" in body
    assert tools.now_line(env.store, d, [], env.clock()) == "Your ChatGPT chat is writing the round 1 proposer turn."
    post(env, "gpt", d, turn_text())
    d = env.store.get_debate(d.id)
    line = tools.now_line(env.store, d, env.store.turns(d.id), env.clock())
    assert line.startswith('Waiting for your Claude chat (chat "Business project')


def test_two_chats_debate_to_a_conclusion(env):
    _, d = open_live(env)
    assert "It is your turn: round 1 of at most 1" in wait(env, "gpt", d)
    assert "Posted" in post(env, "gpt", d, turn_text())
    assert "Still your Claude chat (chat" in wait(env, "gpt", d)  # Claude hasn't joined yet

    joined = live.join(env.store, env.settings, "claude", "", "Business", "After-hours")  # no id: the waiting one
    assert "holds the Claude side" in joined and "Acme Plumbing" in joined  # it reads the brief
    assert env.store.seats(d.id)["claude"].project == "Business"
    task = wait(env, "claude", d)
    assert "New from the ChatGPT side" in task and "answering service" in task and "you are the **critic**" in task
    post(env, "claude", d, turn_text(agree=True, issues=()))
    # Round limit reached: ChatGPT, whose turn would be next, writes the conclusion; Claude signs off.
    assert "Write the conclusion" in wait(env, "gpt", d)
    post(env, "gpt", d, CONCLUSION)
    assert "sign off" in wait(env, "claude", d)
    done = post(env, "claude", d, SIGNOFF)
    assert "OUTCOME: AGREED. Claude signed off" in done and "Stop calling wait_for_turn" in done
    assert env.store.get_debate(d.id).status == "done"
    assert "OUTCOME: AGREED" in wait(env, "gpt", d)  # the other chat learns it on its next wait
    assert [t.author for t in env.store.turns(d.id)] == ["gpt", "claude", "gpt", "claude"]
    assert env.calls() == []  # no fresh copy ran: both sides were the user's chats


def test_wrong_turn_and_bad_format_post_nothing(env):
    _, d = open_live(env)
    live.join(env.store, env.settings, "claude", d.id)
    assert "isn't this chat's turn" in post(env, "claude", d, turn_text())
    out = post(env, "gpt", d, "Looks good to me.")
    assert out.startswith("Not posted") and env.store.turns(d.id) == []


def test_who_can_join(env):
    _, d = open_live(env)
    with pytest.raises(debates.DebateError, match="chat that opened it"):
        live.join(env.store, env.settings, "gpt", d.id)
    with pytest.raises(debates.DebateError, match="Claude, ChatGPT and Grok"):
        live.join(env.store, env.settings, None, d.id)
    assert "No live debate is waiting for a ChatGPT chat" in live.join(env.store, env.settings, "gpt")


def test_a_chat_that_never_joins_gets_a_stand_in_and_can_take_its_side_back(env):
    _, d = open_live(env)
    post(env, "gpt", d, turn_text())
    assert not live.check(env.store, env.settings, env.notifier, d.id)
    env.clock.t += env.settings.live_wait
    assert live.check(env.store, env.settings, env.notifier, d.id)
    assert env.store.seats(d.id)["claude"].stand_in
    assert env.notifier.sent[-1][0] == "Fresh Claude copy standing in: After-hours calls"
    env.script(claude=[{"do": "turn", "agree": False, "issues": ["x"]}])
    env.runner.step(d.id)  # what the runner loop does when check() says so
    assert [t.author for t in env.store.turns(d.id)] == ["gpt", "claude"] and len(env.calls()) == 1
    # The user brings the Claude chat in later: it takes its side back for the next turns.
    live.join(env.store, env.settings, "claude", d.id)
    assert not env.store.seats(d.id)["claude"].stand_in


def test_a_chat_that_stops_checking_gets_one_reminder(env):
    _, d = open_live(env)
    live.join(env.store, env.settings, "claude", d.id)
    post(env, "gpt", d, turn_text())
    sent = len(env.notifier.sent)
    env.clock.t += env.settings.live_nudge
    assert not live.check(env.store, env.settings, env.notifier, d.id)
    assert env.notifier.sent[-1][0] == "Your Claude chat stopped: After-hours calls"
    assert "continue the board debate" in env.notifier.sent[-1][1]
    live.check(env.store, env.settings, env.notifier, d.id)
    assert len(env.notifier.sent) == sent + 1  # only once per turn


def test_handoff_debates_are_not_live(env):
    tools.open_debate(env.store, env.settings, title="t", brief=GOOD_BRIEF, documents=None, invite=None, focus="",
                      max_rounds=1, mode="handoff", client=None, caller_app="gpt")
    d = env.store.list_debates()[0]
    with pytest.raises(debates.DebateError, match="handoff debate"):
        wait(env, "gpt", d)
