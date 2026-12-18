"""Extending a debate: more rounds while it runs, or picking up again after a conclusion nobody fully agreed on."""

import pytest

from board import debates, tools
from board.engine import Step, next_step
from conftest import GOOD_BRIEF

DISAGREE = {"do": "turn", "agree": False, "issues": ["cost unclear"]}
AGREE = {"do": "turn", "agree": True, "issues": []}
DISSENT = {"do": "signoff", "verdict": "dissent"}


def start(env, rounds=1):
    return debates.start_debate(env.store, env.settings, title="After-hours calls", brief=GOOD_BRIEF,
                                max_rounds=rounds)


def finish_with_dissent(env):
    # 1 round: Claude proposes, ChatGPT critiques, Claude concludes, ChatGPT dissents.
    env.script(claude=[DISAGREE, {"do": "conclusion"}], codex=[DISAGREE, DISSENT])
    d = start(env)
    assert env.runner.run_until_done(d.id, on_event=lambda m: None).status == "done"
    return d


def test_a_dissent_says_how_to_keep_going(env):
    d = finish_with_dissent(env)
    text = tools.get_conclusion(env.store, env.settings, d.id)
    assert "ChatGPT dissented" in text and f'extend_debate with debate_id "{d.id}"' in text
    subject, body = env.notifier.sent[-1]
    assert "dissented" in body and "Continue" in body
    assert body.startswith("Status: done") and "conclusion is on the board page" in body  # no quote from the session


def test_a_finished_debate_continues_after_its_conclusion_and_concludes_again(env):
    d = finish_with_dissent(env)
    before = len(env.store.turns(d.id))
    out = tools.extend_debate(env.store, env.settings, d.id, 1, "Settle the cost risk.")
    assert "continues for 1 more round(s), up to round 2" in out and f"after_turn {before}" in out
    e = env.store.get_debate(d.id)
    assert e.status == "running" and e.settings.restart_at_turn == before
    # Round 2: roles swap, so ChatGPT proposes; the earlier conclusion no longer counts.
    assert next_step(e, env.store.turns(d.id)) == Step("turn", "gpt", 2, "proposer")
    env.script(claude=[AGREE, {"do": "signoff"}], codex=[AGREE, {"do": "conclusion"}])
    final = env.runner.run_until_done(d.id, on_event=lambda m: None)
    assert final.status == "done"
    kinds = [(t.kind, t.author, t.round) for t in env.store.turns(d.id)[before:]]
    assert kinds == [("turn", "gpt", 2), ("turn", "claude", 2), ("conclusion", "gpt", 2), ("signoff", "claude", 2)]
    # The user's note reached the next turn, which also saw the old conclusion and the dissent.
    ctx = env.calls()[before]["context"]
    assert "Settle the cost risk." in ctx and "dissent" in ctx.lower()
    text = tools.get_conclusion(env.store, env.settings, d.id)
    assert "Claude signed off" in text and "extend_debate" not in text  # the new, agreed conclusion


def test_an_agreed_debate_can_still_continue_without_ending_at_once(env):
    env.script(claude=[AGREE, {"do": "conclusion"}], codex=[AGREE, {"do": "signoff"}])
    d = start(env, rounds=3)
    env.runner.run_until_done(d.id, on_event=lambda m: None)
    debates.extend(env.store, env.settings, d.id, 1)
    e = env.store.get_debate(d.id)
    assert next_step(e, env.store.turns(d.id)).kind == "turn"  # old agreement doesn't end it again


def test_a_running_debate_just_gets_more_rounds(env):
    env.script(claude=[DISAGREE], codex=[DISAGREE])
    d = start(env, rounds=1)
    env.runner.step(d.id)
    out = tools.extend_debate(env.store, env.settings, d.id, 2)
    e = env.store.get_debate(d.id)
    assert "now runs up to 3 round(s)" in out and e.settings.max_rounds == 3 and e.settings.restart_at_turn == 0
    assert "added 2 round(s)" in env.store.comments(d.id)[-1].text


def test_what_cannot_be_extended(env):
    d = start(env)
    with pytest.raises(debates.DebateError, match="between 1 and 4"):
        debates.extend(env.store, env.settings, d.id, 9)
    debates.stop(env.store, d.id)
    with pytest.raises(debates.DebateError, match="was stopped"):
        debates.extend(env.store, env.settings, d.id, 1)


def test_extending_restarts_the_time_limit(env):
    d = finish_with_dissent(env)
    env.clock.t += 10 * 3600  # long after the first run
    debates.extend(env.store, env.settings, d.id, 1)
    e = env.store.get_debate(d.id)
    assert e.settings.restarted_at == env.clock.t
    assert next_step(e, env.store.turns(d.id), now=env.clock.t + 60).kind == "turn"


def test_finished_updates_state_the_outcome_plainly(env):
    import asyncio

    d = finish_with_dissent(env)
    follow = asyncio.run(tools.follow_debate(env.store, env.settings, d.id, 0, wait=0))
    assert "OUTCOME: NOT FULLY AGREED. ChatGPT DISSENTED" in follow
    assert tools.get_conclusion(env.store, env.settings, d.id).splitlines()[2].startswith("OUTCOME: NOT FULLY")


def test_agreed_outcome(env):
    env.script(claude=[AGREE, {"do": "conclusion"}], codex=[AGREE, {"do": "signoff"}])
    d = start(env, rounds=2)
    env.runner.run_until_done(d.id, on_event=lambda m: None)
    assert "OUTCOME: AGREED. Claude signed off" in tools.get_conclusion(env.store, env.settings, d.id) or \
        "OUTCOME: AGREED. ChatGPT signed off" in tools.get_conclusion(env.store, env.settings, d.id)
