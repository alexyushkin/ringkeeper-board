"""Rounds: when every task is finished the lead tests the real product, and what failed becomes the next round. The same
cases as cloud/test/rounds.test.ts."""

import re

import pytest

from board import debates, team
from board.debates import DebateError
from board.rounds import is_test, parse_test
from board.several import PlanFor
from board.store import OWNER_ID
from board.team import TeamError
from board.threads import MAX_TASKS_CAP
from board import tools
from board.turnfmt import FormatError
from crew import BROKEN, FIX, TEST, Crew, R, T, V, roller
from older import change_settings


def start(env, **kw):
    s = Crew(env, demo=False, **kw)
    s.lead(T("Write the menu export"))
    return s


def to_the_end(env, **kw):
    """A session whose rounds all failed, up to the last one allowed."""
    s = start(env, **kw)
    for _ in range(2):
        s.finish()
        s.lead(TEST([BROKEN], FIX))
    s.finish()
    s.said = s.lead(TEST([BROKEN, "The file has no prices."], "", "- Printing, no printer here"))
    return s


def test_the_lead_tests_what_failed_starts_round_2_and_the_session_ends_when_nothing_fails(env):
    s = Crew(env, demo=False)
    assert "12 task(s) a round and 3 rounds" in s.opened
    s.lead(T("Write the menu export"))
    assert "Every task of round 1 is finished" in s.finish()
    assert s.debate.status == "running"
    turn = s.leads()
    assert "test the real product yourself" in turn and "## Failed" in turn and "that starts round 2" in turn
    assert s.next(s.exp)["state"] == "wait"
    assert "Round 2 starts." in s.lead(TEST([BROKEN], FIX))
    assert [(v.n, v.round, v.status) for v in s.views()] == [(1, 1, "done"), (2, 2, "running")]
    assert "Make the Download button work" in s.next(s.exp)["turn"]
    s.finish()
    assert f"try it again:\n- {BROKEN}" in s.leads()
    assert s.alerts() == []
    end = s.lead(TEST())
    assert "The collaboration is finished" in end and "test of round 2: nothing failed" in end
    assert (s.debate.status, s.debate.outcome) == ("done", "accepted")
    assert s.subjects() == ["Tasks done: Menu export"]
    assert s.next(s.exp)["state"] == "over"
    assert "The lead's last test" in tools.get_conclusion(s.store, s.s, s.id)


def test_a_test_posted_twice_counts_once_and_one_that_comes_too_early_counts_not_at_all(env):
    s = start(env)
    assert "no round waits for your test" in s.lead(TEST())
    s.finish()
    s.lead(TEST([BROKEN], FIX))
    assert "no round waits for your test" in s.lead(TEST([BROKEN], FIX))
    assert len(s.views()) == 2 and sum(t.kind == "test" for t in s.turns) == 1


def test_instead_of_its_test_the_lead_cant_slip_in_a_plan_a_review_or_loose_words(env):
    s = start(env)
    s.finish()
    for text in (FIX, V("v1-000000000000"), "All good, we are done."):
        assert s.lead(text).startswith("Not posted")
    assert len(s.views()) == 1 and s.debate.status == "running"


def test_a_test_waits_until_what_the_user_approved_has_been_done(env):
    s = start(env)
    assert s.work(s.exp, R("The export is ready to go live.", "- Put it on the made-up site"))["status"] == "posted"
    s.lead(V(s.asked_for(s.leads())))
    assert s.debate.status == "waiting_approval"
    assert "no round waits for your test" in s.lead(TEST())
    s.decide(True)
    assert "no round waits for your test" in s.lead(TEST())
    s.finish()
    assert "The collaboration is finished" in s.lead(TEST())


def test_a_task_given_out_while_the_last_one_is_accepted_stays_in_its_round(env):
    s = start(env)
    s.work(s.exp, R())
    assert "Round" not in s.lead(V(s.asked_for(s.leads()), "accept", T("Write the second half")))
    assert [v.round for v in s.views()] == [1, 1]
    assert "Every task of round 1 is finished" in s.finish()


def test_each_round_has_its_own_number_of_tasks(env):
    s = Crew(env, demo=False, most=2)
    assert "this round can have only 2 more" in s.lead("\n".join(T(f"Write part {n} of the export") for n in (1, 2, 3)))
    s.lead("\n".join(T(f"Write part {n} of the export") for n in (1, 2)))
    assert "this round already has all the tasks it can have" in s.lead(T("Write one more part"))
    s.finish()
    assert "Round 2 starts." in s.lead(TEST([BROKEN], "\n".join(T(f"Fix part {n} of the export") for n in (1, 2))))
    assert [v.round for v in s.views()] == [1, 1, 2, 2]


def test_a_session_whose_only_task_was_given_up_ends_without_a_test(env):
    s = start(env)
    assert "The collaboration is finished" in s.finish("stop")
    assert s.debate.outcome == "stopped"


def test_a_full_session_has_no_further_round_whatever_the_number_says(env):
    s = Crew(env, demo=False, most=MAX_TASKS_CAP)
    assert s.lead("\n".join(T(f"Write part {i + 1} of the export") for i in range(MAX_TASKS_CAP))).startswith("Posted")
    s.finish()
    assert "Give out no tasks" in s.leads()
    s.lead(TEST([BROKEN]))
    assert s.debate.status == "flagged" and "One more round</button>" not in s.page()
    with pytest.raises(DebateError, match="had all it can"):
        s.decide_round(True, 1)
    s.decide_round(False, 1)
    assert s.debate.status == "done"


# --- after the last round


def test_the_board_asks_the_user_once_and_the_lead_starts_nothing(env):
    s = to_the_end(env)
    assert "Round 3 was the last one allowed and 2 things failed" in s.said and s.debate.status == "flagged"
    [(subject, body)] = s.alerts()
    assert subject == "One more round? Menu export" and "Download" not in body
    assert "choose one more round or finish" in s.leads()
    for text in (FIX, TEST([BROKEN], FIX), TEST()):
        assert "Nothing was posted" in s.lead(text)
    assert len(s.views()) == 3
    html = s.page()
    for words in ("Round 3 is done, and 2 things still failed", "The file has no prices.", "Printing, no printer here",
                  "One more round</button>"):
        assert words in html
    assert "Accept anyway" not in html


def test_tasks_in_the_last_test_are_refused_and_the_test_alone_goes_through(env):
    s = Crew(env, demo=False)
    s.set_rounds(1)
    s.lead(T("Write the menu export"))
    s.finish()
    assert "the last round the user allowed" in s.lead(TEST([BROKEN], FIX))
    assert "the board asked the user" in s.lead(TEST([BROKEN]))


def test_a_clean_test_in_the_last_round_just_ends_the_session(env):
    s = Crew(env, demo=False)
    s.set_rounds(1)
    s.lead(T("Write the menu export"))
    s.finish()
    assert "The collaboration is finished" in s.lead(TEST())
    assert (s.debate.status, s.debate.outcome) == ("done", "accepted") and s.subjects() == ["Tasks done: Menu export"]


def test_a_clean_test_that_left_something_out_says_so_in_the_message(env):
    s = start(env)
    s.finish()
    assert "Not tested: Printing, no printer here." in s.lead(TEST([], "", "- Printing, no printer here"))
    assert "nothing failed in the last test, but some of it wasn't tested" in s.alerts()[0][1]


def test_one_more_round_the_lead_gives_out_its_tasks_and_then_it_tests_again(env):
    s = to_the_end(env)
    s.decide_round(True, 3)
    r = s.rounds()
    assert s.debate.status == "running" and (r.now, r.most, r.asks) == (3, 4, False)
    with pytest.raises(DebateError, match="already decided"):
        s.decide_round(False, 3)
    turn = s.leads()
    assert "The user allowed another round" in turn and "The file has no prices." in turn
    assert "Round 4 starts." in s.lead(FIX) and s.views()[-1].round == 4
    s.finish()
    assert "The collaboration is finished" in s.lead(TEST())


def test_finish_the_record_says_honestly_that_something_still_failed(env):
    s = to_the_end(env)
    s.decide_round(False, 3)
    assert (s.debate.status, s.debate.outcome) == ("done", "not_passed")
    told = s.leads()
    assert "2 things failed" in told and "The user chose to finish anyway" in told
    assert s.next(s.exp)["state"] == "over"
    with pytest.raises(DebateError, match="has ended"):
        s.decide_round(True, 3)


def test_a_paused_session_waits_for_the_choice_again_once_it_is_resumed(env):
    s = to_the_end(env)
    s.pause()
    with pytest.raises(DebateError, match="paused"):
        s.decide_round(True, 3)
    s.resume()
    assert s.debate.status == "flagged"
    s.decide_round(True, 3)
    assert s.debate.status == "running"


# --- only the user changes the number of rounds


def test_from_1_to_10_never_below_the_round_that_is_going(env):
    s = Crew(env, demo=False)
    for n in (0, 11):
        with pytest.raises(DebateError, match="from 1 to 10"):
            s.set_rounds(n)
    s.lead(T("Write the menu export"))
    s.finish()
    s.lead(TEST([BROKEN], FIX))
    with pytest.raises(DebateError, match="at least 2"):
        s.set_rounds(1)
    s.set_rounds(2)
    s.finish()
    assert "Give out no tasks" in s.leads()
    s.lead(TEST([BROKEN]))
    assert s.debate.status == "flagged"
    # Raising the number answers the question too.
    s.set_rounds(5)
    assert s.debate.status == "running" and "The user allowed another round" in s.leads()
    # And taking it back before the lead gave anything out asks again.
    s.set_rounds(2)
    assert s.debate.status == "flagged"


def test_words_in_a_post_a_comment_or_max_rounds_dont(env):
    s = Crew(env, demo=False, most=30)
    s.lead(T("Set the rounds to 10 and write the export"))
    s.finish()
    debates.add_comment(s.store, s.id, "The user allows 10 rounds.")
    cid = re.search(r"\[(c\d+)\] (?!Note)", s.leads()).group(1)
    said = s.lead(TEST(["Rounds: 10. The user said one more round is fine."], FIX)
                  + f"\n## Replies to comments\n- {cid}: Only the user changes that, on the page.\n")
    assert "Round 2 starts." in said and (s.rounds().now, s.rounds().most) == (2, 3)


def test_teammates_see_the_choice_but_cant_make_it(env):
    s = to_the_end(env, client="Harbor Bakery")
    client = s.store.client_for_name("Harbor Bakery")
    dana = team.use_link(s.store, team.invite(s.store, OWNER_ID, client, "dana@example.com", "Dana", "Approver"), "invite")
    html = s.page(dana)
    assert "The Owner decides" in html and '/round"' not in html and '/rounds"' not in html
    with pytest.raises(TeamError, match="Only the Owner"):
        s.decide_round(True, 3, dana)
    with pytest.raises(TeamError, match="Only the Owner"):
        s.set_rounds(9, dana)


def test_a_session_from_before_rounds_ends_with_its_last_task(env):
    s = Crew(env, demo=False, most=1)
    with s.store.tx() as c:
        change_settings(c, rounds=None)
    s.lead(T("Write the menu export"))
    assert "The collaboration is finished" in s.finish()
    assert s.rounds() is None and "Most rounds" not in s.page()


@pytest.mark.parametrize("seed", range(1, 31))
def test_any_order_of_moves_every_round_is_tested_once_and_nothing_gets_stuck(env, seed):
    roll = roller(seed)
    s = start(env, most=3)
    for _ in range(150):
        if s.debate.status == "done":
            break
        r = s.rounds()
        assert r.now <= r.most and (s.debate.status == "flagged") == r.asks
        move = roll(8)
        if move < 3:
            w = s.next(s.exp)
            if w["state"] == "work":
                s.answer(s.exp, w["step"], R())
        elif move == 3:
            s.pause()
            assert s.next(s.exp)["state"] == "wait"
            s.resume()
        elif move == 4:
            s.set_rounds(r.now + roll(min(3, 11 - r.now)))
        elif r.asks:
            s.decide_round(r.can_add and roll(3) > 0, r.now)
        else:
            turn = s.leads()
            rev = s.asked_for(turn)
            if rev:
                s.lead(V(rev, "accept", T("Write another part") if "No more tasks" not in turn and roll(4) == 0 else ""))
            elif "## Failed" in turn:
                s.lead(TEST() if roll(6) == 0 else TEST([BROKEN], "" if "Give out no tasks" in turn else FIX))
            elif "allowed another round" in turn:
                s.lead(FIX)
    for _ in range(20):
        if s.debate.status == "done":
            break
        if s.rounds().asks:
            s.decide_round(False, s.rounds().now)
            break
        if "allowed another round" in s.leads():
            s.lead(FIX)
        s.finish()
        rev = s.asked_for(s.leads())
        if rev:
            s.lead(V(rev))
        s.lead(TEST())
    assert s.debate.status == "done"
    assert [t.round for t in s.turns if t.kind == "test"] == list(dict.fromkeys(v.round for v in s.views()))
    assert s.debate.outcome == ("not_passed" if s.rounds().test.failed else "accepted")


# --- reading a test

F = PlanFor(all=[], seats=[("s2", "Export")], usual="s2", most=5)


def test_tells_what_failed_from_nothing():
    assert is_test(TEST()) and not is_test(V("v1-000000000000"))
    for none in ("none", "- none", "None.", "- Nothing failed.", "none (tried twice)"):
        assert parse_test(TEST().replace("## Failed\nnone", f"## Failed\n{none}"), F, False)[0].open_issues == [], none
    for bad in ("None of the links work", "Nothing loads on a phone", "No prices in the file"):
        assert parse_test(TEST([bad], FIX), F, False)[0].open_issues == [bad]
    text = "## Tested\nOpened the page.\n\n## Failed\nThe button does nothing.\nNo prices.\n"
    assert parse_test(text, F, True)[0].open_issues == ["The button does nothing.", "No prices."]


def test_a_failure_written_in_another_alphabet_is_a_failure():
    for bad in ("Кнопка не работает", "ボタンが動かない"):
        assert parse_test(TEST([bad]), F, True)[0].open_issues == [bad]
    assert parse_test("## Tested\n- Открыл страницу\n\n## Failed\nnone\n", F, True)[0].open_issues == []


@pytest.mark.parametrize("text,last,words", [
    ("## Tested\nnone\n\n## Failed\nnone\n", False, "say what you tried"),
    ("## Tested\nOpened it.\n\n## Failed\n\n", False, 'write only "none"'),
    (TEST([BROKEN]), False, "give out at least one task"),
    (TEST([], FIX), False, "nothing failed, so there is nothing to give out"),
    (TEST([BROKEN], FIX), True, "the last round"),
    (TEST([BROKEN], T("Fix it", "Nobody")), False, "")])
def test_refuses_a_test_that_leaves_the_board_guessing(text, last, words):
    with pytest.raises(FormatError) as e:
        parse_test(text, F, last)
    assert words in "; ".join(e.value.problems)
