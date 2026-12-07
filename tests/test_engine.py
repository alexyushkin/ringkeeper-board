from board.engine import Step, converged, next_step
from board.models import Debate, DebateSettings, Turn


def debate(origin="claude", rounds=3, status="running") -> Debate:
    return Debate(id="d1", title="t", status=status, origin=origin, mode="handoff", brief={},
                  settings=DebateSettings(max_rounds=rounds))


def turn(author, round_, role, agree=False, issues=("x",), kind="turn") -> Turn:
    return Turn(debate_id="d1", round=round_, author=author, role=role, kind=kind, content="c",
                agree=agree, open_issues=list(issues))


def play(d, turns):
    st = next_step(d, turns)
    turns.append(turn(st.author, st.round, st.role, kind=st.kind))
    return st


def test_origin_proposes_first_and_roles_swap_each_round():
    d, ts = debate(origin="gpt"), []
    order = [play(d, ts) for _ in range(4)]
    assert order == [Step("turn", "gpt", 1, "proposer"), Step("turn", "claude", 1, "critic"),
                     Step("turn", "claude", 2, "proposer"), Step("turn", "gpt", 2, "critic")]


def test_stop_rule_needs_both_sides_agreeing_with_no_issues_in_consecutive_turns():
    ts = [turn("claude", 1, "proposer", agree=True, issues=()), turn("gpt", 1, "critic", agree=True, issues=("y",))]
    assert not converged(ts)
    ts.append(turn("gpt", 2, "proposer", agree=True, issues=()))
    assert not converged(ts)  # gpt twice in a row: claude has not reviewed the new proposal yet
    ts.append(turn("claude", 2, "critic", agree=True, issues=()))
    assert converged(ts)
    st = next_step(debate(), ts)
    assert st == Step("conclusion", "gpt", 2, "writer")  # the model whose turn is next writes it


def test_one_side_agreeing_does_not_stop():
    ts = [turn("claude", 1, "proposer", agree=True, issues=()), turn("gpt", 1, "critic", agree=False, issues=())]
    assert next_step(debate(), ts).kind == "turn"


def test_max_rounds_forces_the_conclusion():
    d, ts = debate(rounds=2), []
    for _ in range(4):  # claude P, gpt C, gpt P, claude C
        play(d, ts)
    st = next_step(d, ts)
    assert st.kind == "conclusion" and st.author == "gpt"


def test_round_boundary_never_stops_the_debate():
    ts = [turn("claude", 1, "proposer", agree=True, issues=()), turn("gpt", 1, "critic", agree=True, issues=()),
          turn("gpt", 2, "proposer", agree=True, issues=())]
    assert converged(ts[:2])
    assert not converged(ts)
    assert next_step(debate(), ts) == Step("turn", "claude", 2, "critic")


def test_signoff_by_the_other_model_then_nothing():
    ts = [turn("claude", 1, "proposer"), turn("gpt", 1, "critic"), turn("claude", 1, "writer", kind="conclusion")]
    assert next_step(debate(), ts) == Step("signoff", "gpt", 1, "reviewer")
    ts.append(turn("gpt", 1, "reviewer", kind="signoff"))
    assert next_step(debate(), ts) is None


def test_finalize_now_and_stopped_states():
    ts = [turn("claude", 1, "proposer")]
    assert next_step(debate(status="finalizing"), ts) == Step("conclusion", "gpt", 1, "writer")
    for status in ("paused", "done", "failed"):
        assert next_step(debate(status=status), ts) is None


def test_time_limit_moves_to_the_conclusion_after_the_current_turn():
    from board.engine import stop_reason

    d = debate(rounds=4)
    d.created_at, d.settings.time_limit_hours = 1000.0, 2
    ts = [turn("claude", 1, "proposer"), turn("gpt", 1, "critic")]
    before, after = 1000.0 + 2 * 3600 - 1, 1000.0 + 2 * 3600
    assert next_step(d, ts, now=before) == Step("turn", "gpt", 2, "proposer")
    assert next_step(d, ts, now=after) == Step("conclusion", "claude", 1, "writer")
    assert stop_reason(d, ts, after) == "the 2-hour time limit was reached"
    assert next_step(d, ts) == Step("turn", "gpt", 2, "proposer")  # no clock: no time limit


def test_time_limit_never_skips_the_first_turn():
    d = debate()
    d.created_at, d.settings.time_limit_hours = 0.0, 1
    assert next_step(d, [], now=10 * 3600) == Step("turn", "claude", 1, "proposer")
