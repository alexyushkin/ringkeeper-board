from datetime import datetime

from board import debates
from board.agents import ClaudeAgent, parse_reset_text
from board.runner import LIMIT_BACKOFF_MAX, LIMIT_BACKOFF_START, limit_backoff
from conftest import GOOD_BRIEF

AGREE = {"do": "turn", "agree": True, "issues": []}
DISAGREE = {"do": "turn", "agree": False, "issues": ["cost unclear"]}


def start(env, **kw):
    return debates.start_debate(env.store, env.settings, title="After-hours calls", brief=GOOD_BRIEF, **kw)


def test_full_debate_converges_concludes_and_signs_off(env):
    env.script(claude=[DISAGREE, AGREE, {"do": "conclusion"}], codex=[AGREE, AGREE])
    d = start(env, max_rounds=6)
    final = env.runner.run_until_done(d.id, on_event=lambda m: None)
    assert final.status == "done"
    turns = env.store.turns(d.id)
    assert [(t.kind, t.author, t.role) for t in turns] == [
        ("turn", "claude", "proposer"), ("turn", "gpt", "critic"),
        ("turn", "gpt", "proposer"), ("turn", "claude", "critic"),
        ("conclusion", "gpt", "writer"), ("signoff", "claude", "reviewer")]
    text = (env.settings.debates_dir / d.id / "transcript.md").read_text()
    assert "Conclusion, written by ChatGPT" in text and "Claude's sign-off" in text
    subject, body = env.notifier.sent[-1]
    # Title, status and the board link only: the decision itself stays on the board page.
    assert subject == "Debate done: After-hours calls" and body.startswith("Status: done, both sides agreed")
    assert "Pick option B" not in body
    # Every turn ran in a fresh folder with the brief, rules and transcript, and no API key in the env.
    calls = env.calls()
    assert all(not c["env_has_api_key"] for c in calls)
    assert "Debate rules" in calls[1]["context"] and "Round 1, proposer" in calls[1]["context"]


def test_max_rounds_ends_debate_without_agreement(env):
    env.script(claude=[DISAGREE] * 2, codex=[DISAGREE] * 2)
    d = start(env, max_rounds=2)
    final = env.runner.run_until_done(d.id, on_event=lambda m: None)
    assert final.status == "done"
    assert [t.kind for t in env.store.turns(d.id)].count("turn") == 4


def test_broken_format_is_retried_once_then_accepted(env):
    env.script(claude=[{"do": "bad"}, DISAGREE])
    d = start(env)
    out = env.runner.step(d.id)
    assert out.status == "stored"
    assert len(env.calls()) == 2
    assert "Your previous answer was rejected" in env.calls()[1]["context"]
    assert env.store.get_debate(d.id).failures == 0


def test_broken_format_twice_counts_as_one_failure(env):
    env.script(claude=[{"do": "bad"}, {"do": "bad"}])
    d = start(env)
    out = env.runner.step(d.id)
    assert out.status == "failed" and "required format" in out.message
    assert env.store.get_debate(d.id).failures == 1


def test_usage_limit_waits_and_never_counts_as_failure(env):
    reset = env.clock() + 2 * 3600
    env.script(claude=[{"do": "limit", "resets_at": reset}] * 5)
    d = start(env)
    for _ in range(5):
        env.clock.t = env.store.get_debate(d.id).next_run_at
        out = env.runner.step(d.id)
        assert out.status == "waiting"
    d2 = env.store.get_debate(d.id)
    assert d2.failures == 0 and d2.status == "waiting_limit" and d2.limit_waits == 5
    assert d2.wait_reason.startswith("Waiting for the Claude usage limit, next try at") and not env.notifier.sent


def test_limit_uses_reset_time_from_codex_message(env):
    env.script(claude=[DISAGREE], codex=[{"do": "limit", "reset": "3:33 PM"}])
    d = start(env)
    env.runner.step(d.id)
    env.runner.step(d.id)
    nxt = datetime.fromtimestamp(env.store.get_debate(d.id).next_run_at)
    assert (nxt.hour, nxt.minute) == (15, 34)  # 3:33 PM plus a one-minute margin


def test_limit_without_reset_time_backs_off_and_grows():
    assert limit_backoff(1) == LIMIT_BACKOFF_START
    assert limit_backoff(2) == 2 * LIMIT_BACKOFF_START
    assert limit_backoff(20) == LIMIT_BACKOFF_MAX


def test_three_real_failures_in_a_row_pause_and_notify(env):
    env.script(claude=[{"do": "crash"}] * 3)
    d = start(env)
    outs = []
    for _ in range(3):
        env.clock.t = env.store.get_debate(d.id).next_run_at
        outs.append(env.runner.step(d.id).status)
    assert outs == ["failed", "failed", "paused"]
    assert env.store.get_debate(d.id).status == "paused"
    assert env.notifier.sent[-1][0] == "Debate paused: After-hours calls"
    debates.resume(env.store, d.id)
    assert env.store.get_debate(d.id).failures == 0


def test_success_resets_failure_count(env):
    env.script(claude=[{"do": "crash"}, {"do": "crash"}, DISAGREE])
    d = start(env)
    for _ in range(3):
        env.clock.t = env.store.get_debate(d.id).next_run_at
        env.runner.step(d.id)
    assert env.store.get_debate(d.id).failures == 0


def test_timeout_is_a_failure(env):
    env.settings.turn_timeout = 1
    env.script(claude=[{"do": "hang", "seconds": 5}])
    d = start(env, turn_timeout=1)
    out = env.runner.step(d.id)
    assert out.status == "failed" and "did not finish" in out.message


def test_api_key_login_is_refused(env):
    env.script(claude=[{"do": "apikey"}])
    d = start(env)
    out = env.runner.step(d.id)
    assert out.status == "failed" and "API key" in out.message


def test_comment_reaches_the_next_turn_and_is_marked_used(env):
    env.script(claude=[DISAGREE], codex=[DISAGREE])
    d = start(env)
    env.runner.step(d.id)
    debates.add_comment(env.store, d.id, "Remember the emergency line must stay staffed.")
    env.runner.step(d.id)
    assert "emergency line must stay staffed" in env.calls()[-1]["context"]
    assert all(c.used_in_turn for c in env.store.comments(d.id))


def test_lease_blocks_a_second_concurrent_step(env):
    d = start(env)
    assert env.store.acquire_lease(d.id, "other-process", 600)
    assert env.runner.step(d.id).status == "busy"
    assert env.calls() == []


def test_pause_stop_and_finalize_now(env):
    env.script(claude=[DISAGREE, {"do": "turn", "verdict": "dissent"}])
    d = start(env)
    env.runner.step(d.id)
    debates.pause(env.store, d.id)
    assert env.store.due_debates(env.clock() + 10) == []
    debates.resume(env.store, d.id)
    debates.finalize_now(env.store, d.id)
    final = env.runner.run_until_done(d.id, on_event=lambda m: None)
    assert final.status == "done"
    kinds = [(t.kind, t.author) for t in env.store.turns(d.id)]
    assert kinds == [("turn", "claude"), ("conclusion", "gpt"), ("signoff", "claude")]
    assert "Claude dissented" in env.notifier.sent[-1][1]
    d2 = start(env)
    debates.stop(env.store, d2.id)
    assert env.store.get_debate(d2.id).status == "stopped"


def test_parse_reset_text():
    now = datetime(2026, 12, 6, 9, 0).timestamp()
    assert datetime.fromtimestamp(parse_reset_text("try again at 3:33 PM.", now)).strftime("%H:%M") == "15:33"
    assert datetime.fromtimestamp(parse_reset_text("You've hit your limit · resets 8am", now)).day == 7
    assert parse_reset_text("Try again in 2 hours 5 minutes", now) == now + 2 * 3600 + 300
    assert parse_reset_text("no time here", now) is None


def test_claude_command_is_locked_down(env):
    cmd = ClaudeAgent(env.settings).command("go", None, None)
    joined = " ".join(cmd)
    assert "--permission-mode dontAsk" in joined and "--strict-mcp-config" in joined
    assert "Bash" not in joined
    assert cmd[cmd.index("--effort") + 1] == "max"
    assert "Edit(./turn.md)" in cmd


def test_codex_runs_without_shell_or_personal_apps_and_gets_context_inline(env):
    env.script(claude=[DISAGREE], codex=[DISAGREE])
    d = start(env)
    env.runner.step(d.id)
    env.runner.step(d.id)
    call = env.calls()[-1]
    assert call["agent"] == "codex"
    args = " ".join(call["args"])
    for flag in ("features.shell_tool=false", "features.apps=false", "--sandbox read-only"):
        assert flag in args
    assert "=== CONTEXT.md ===" in call["stdin"] and "Debate rules" in call["stdin"]
