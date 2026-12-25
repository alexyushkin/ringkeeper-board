"""A question in the middle of a task: the lead answers it or passes it to the user, the user can answer at any time, only
that task waits, and no answer is ever an approval. The same cases as cloud/test/questions.test.ts."""

import re

import pytest

from board import debates, seats, team, tools
from board.debates import DebateError
from board.questions import answered_in, is_answer, is_question, parse_answer, parse_question
from board.store import OWNER_ID
from board.team import NotFound, TeamError
from board.turnfmt import FormatError
from crew import CHECK, Crew, R, T, V, roller
from older import WORKS, change_settings


def Q(what="Should the export have prices with cents?"):
    return f"## Question\n{what}\n\n## Why it matters\nThe file format depends on it. I would write cents.\n"


BRIEF_SAYS = "The brief, under decisions so far: prices are in dollars."


def ANSWER(task, n, words="Yes, dollars and cents.", source=BRIEF_SAYS):
    return f"## Answers\ntask {task}, question {n}\n\n## Answer\n{words}\n\n## Source\n{source}\n"


def PASS(task, n):
    return (f"## Answers\ntask {task}, question {n}\n\n## Pass to the user\nThe brief doesn't say. I would suggest "
            "cents.\n")


def crew(env, **kw):
    s = Crew(env, **kw)
    assert s.lead(f"{T('Write the menu export', 'Export')}\n{T('Draw the demo page', 'Demo site')}").startswith("Posted")
    s.alerts()
    return s


# --- the lead answers


def test_the_worker_asks_waits_and_goes_on_with_the_answer_as_a_new_piece_of_work(env):
    s = crew(env)
    first = s.next(s.exp)
    assert "post a question instead of the result" in first["turn"] and "nobody answers while you work" in first["turn"]
    assert "answers it or passes it to the user" in s.answer(s.exp, first["step"], Q())["message"]
    assert s.answer(s.exp, first["step"], Q())["status"] == "already"  # the same post again changes nothing
    w = s.next(s.exp)
    assert w["state"] == "wait" and "asked a question" in w["reason"]
    turn = s.leads()
    assert "Should the export have prices with cents?" in turn and "## Answers\ntask 1, question 1" in turn
    assert "don't answer from your own judgment" in turn
    assert "Export goes on with task 1" in s.lead(ANSWER(1, 1))
    again = s.next(s.exp)
    assert again["state"] == "work" and again["step"] != first["step"]
    for words in ("Yes, dollars and cents.", "from: The brief, under decisions so far", "never an approval",
                  "Write the menu export"):
        assert words in again["turn"]
    assert "question in task 1" in again["context"]
    assert not [x for x in s.subjects() if x.startswith("Question")]
    # The lead's review shows what was asked, and the task ends as usual.
    s.answer(s.exp, again["step"], R())
    assert "Question 1: Should the export have prices with cents?" in s.leads()
    s.lead(V(s.task(1).revision))
    assert s.states() == ["done", "running"]


def test_an_answer_without_a_source_is_refused_and_one_that_guesses_too(env):
    s = crew(env)
    s.work(s.exp, Q())
    s.leads()
    for source in ("", "none", "My own judgment.", "I think so", "It's my opinion"):
        assert "pass the question to the user instead" in s.lead(ANSWER(1, 1, "Yes.", source)), source
    assert "Not posted" in s.lead("Yes, cents.")
    assert "a post of its own" in s.lead(f"{ANSWER(1, 1)}\n{T('Something else', 'Export')}")
    assert (s.task(1).question.n, s.task(1).question.passed) == (1, None)


def test_two_questions_at_once_each_answer_goes_to_the_task_it_names(env):
    s = crew(env)
    s.work(s.exp, Q())
    s.work(s.demo, Q("Which photo goes on the demo page?"))
    assert "task 1, question 1" in s.leads()
    assert "Demo site goes on with task 2" in s.lead(ANSWER(2, 1, "The croissant photo.", "The brief, summary."))
    assert "The croissant photo." in s.next(s.demo)["turn"] and s.next(s.exp)["state"] == "wait"
    assert "doesn't wait for you now" in s.lead(ANSWER(2, 1, "Another photo.", "The brief, summary."))
    assert "doesn't wait for you now" in s.lead(ANSWER(1, 7))
    assert "Export goes on with task 1" in s.lead(ANSWER(1, 1))


def test_an_answer_without_a_name_counts_only_for_the_question_the_lead_was_handed(env):
    s = crew(env)
    bare = re.sub(r"^## Answers\n.*\n\n", "", ANSWER(1, 1))
    s.work(s.exp, Q())
    s.work(s.demo, Q("Which photo goes on the demo page?"))
    assert "more than one question waits" in s.lead(bare)
    s.leads()
    s.user_answers(1, 1, "Whole dollars.")
    # The question it was handed is gone; its answer must not land on the other one.
    assert "doesn't wait for you now" in s.lead(bare)
    assert s.task(2).question.passed is None


def test_the_lead_can_still_give_out_or_drop_tasks_while_a_question_waits(env):
    s = crew(env)
    s.work(s.exp, Q())
    s.leads()
    assert "Task 3" in s.lead(T("Write a second export", "Export"))
    assert "nothing was posted" in s.lead(T("Write a second export", "Export"))
    assert "Dropped task 1" in s.lead("## Drop\n- task 1\n")
    assert s.task(1).question is None and "Write a second export" in s.next(s.exp)["turn"]
    with pytest.raises(DebateError, match="This task has ended"):
        s.user_answers(1, 1, "Too late.")


# --- passed to the user


def test_one_phone_alert_without_the_question_only_that_task_waits_and_the_answer_goes_to_the_same_seat(env):
    s = crew(env)
    s.work(s.exp, Q())
    s.leads()
    assert "Only task 1 waits" in s.lead(PASS(1, 1))
    [(subject, body)] = s.alerts()
    assert subject == "Question for you: Menu export"
    assert body.startswith("Status: task 1 waits for your answer. Answer it on the board page.") and "cents" not in body
    assert s.states() == ["flagged", "running"] and s.debate.status == "running"
    assert s.next(s.demo)["state"] == "work" and s.next(s.exp)["state"] == "wait"
    # The lead can't answer it any more, and no button for results shows.
    assert "doesn't wait for you now" in s.lead(ANSWER(1, 1))
    html = s.page()
    assert "Task 1: Export has a question for you" in html and "I would suggest cents." in html
    assert "Accept anyway" not in html
    with pytest.raises(DebateError, match="no result waiting"):
        seats.page_accept_anyway(s.store, s.access(), s.id, "")
    with pytest.raises(DebateError, match="Only a flagged result"):
        seats.page_send_back(s.store, s.access(), s.id, "")
    s.user_answers(1, 1, "Cents, always two digits.")
    assert s.states() == ["running", "running"]
    assert "answered on the board page:\n\nCents, always two digits." in s.next(s.exp)["turn"]
    assert "has a question for you" not in s.page()
    with pytest.raises(DebateError, match="already answered"):
        s.user_answers(1, 1, "Again.")


def test_the_session_waits_for_the_user_only_when_nothing_else_can_go_on_through_a_pause_too(env):
    s = crew(env)
    s.work(s.exp, Q())
    s.leads()
    s.lead(PASS(1, 1))
    s.work(s.demo, R())
    s.leads()
    s.lead(V(s.task(2).revision))
    assert s.debate.status == "flagged"
    assert "They answer the question, or stop, on the board page" in s.leads()
    assert "Export has a question in task 1. Answer it on the board page." in tools.get_status(s.store, s.s, s.id)
    s.pause()
    s.user_answers(1, 1, "Cents.")
    assert s.debate.status == "paused" and s.next(s.exp)["state"] == "wait"
    s.resume()
    assert s.debate.status == "running" and "Cents." in s.next(s.exp)["turn"]


def test_a_pause_and_resume_keep_a_question_that_still_waits(env):
    s = crew(env)
    s.work(s.exp, Q())
    s.leads()
    s.lead(PASS(1, 1))
    s.pause()
    s.resume()
    assert s.states() == ["flagged", "running"] and s.task(1).question.n == 1


def test_the_user_can_answer_first_and_the_leads_late_answer_isnt_posted(env):
    s = crew(env)
    s.work(s.exp, Q())
    s.leads()
    assert "You can also answer it here." in s.page()
    s.user_answers(1, 1, "Whole dollars.")
    assert "Nothing was posted" in s.lead(ANSWER(1, 1))
    turn = s.next(s.exp)["turn"]
    assert "Whole dollars." in turn and "dollars and cents" not in turn


def test_a_stopped_session_takes_no_answer_and_nothing_waits_on_its_page(env):
    s = crew(env)
    s.work(s.exp, Q())
    debates.stop(s.store, s.id)
    with pytest.raises(DebateError, match="has ended"):
        s.user_answers(1, 1, "Cents.")
    assert "Send the answer" not in s.page()


def test_refuses_an_empty_answer_a_very_long_one_and_a_question_that_isnt_there(env):
    s = crew(env)
    s.work(s.exp, Q())
    for text, words in (("  ", "empty"), ("x" * 4001, "too long")):
        with pytest.raises(DebateError, match=words):
            s.user_answers(1, 1, text)
    for task, n in ((1, 2), (2, 1)):
        with pytest.raises(NotFound, match="no such question"):
            s.user_answers(task, n, "Cents.")


# --- an answer is never an approval


def test_approved_in_an_answer_starts_nothing(env):
    s = crew(env)
    s.work(s.exp, Q("May I publish the export?"))
    s.leads()
    s.lead(PASS(1, 1))
    s.user_answers(1, 1, "Approved, publish it.")
    s.work(s.exp, R("The export is ready.", "- publish the export"))
    s.leads()
    s.lead(V(s.task(1).revision))
    assert s.states()[0] == "waiting_approval" and s.task(1).approval.asks == ["publish the export"]


def test_a_question_after_an_approval_leaves_it_as_it_was(env):
    s = crew(env)
    s.work(s.exp, R("The export is ready.", "- publish the export"))
    s.leads()
    s.lead(V(s.task(1).revision))
    s.decide(True, task=1)
    s.work(s.exp, Q("Under which name should it be published?"))
    s.leads()
    s.lead(ANSWER(1, 1, "Harbor export.", "The brief, summary."))
    turn = s.next(s.exp)["turn"]
    assert "APPROVED these actions" in turn and "Harbor export." in turn


# --- the rest of the flow


def test_works_after_a_check_and_the_checker_sees_the_answer(env):
    s = crew(env, checker=True)
    s.work(s.exp, R())
    s.check_post(CHECK("fix", s.task(1).revision))
    s.work(s.exp, Q("Which file format is meant?"))
    assert s.states()[0] == "running"
    s.leads()
    s.lead(ANSWER(1, 1, "CSV.", "The brief, summary."))
    w = s.next(s.exp)
    assert "name the file format" in w["turn"] and "CSV." in w["turn"]
    s.answer(s.exp, w["step"], R("Now as CSV."))
    assert s.task(1).revision.startswith("v2-")
    assert "Which file format is meant?" in s.wait("gpt", s.checker)


def test_a_task_may_ask_five_questions_and_then_has_to_finish(env):
    s = crew(env)
    for n in range(1, 6):
        s.work(s.exp, Q(f"Question number {n} about cents?"))
        s.leads()
        s.lead(ANSWER(1, n))
    assert "has asked the 5 questions it may ask" in s.next(s.exp)["turn"]
    assert s.work(s.exp, Q())["status"] == "rejected"
    assert s.work(s.exp, R())["status"] == "posted"


def test_a_message_from_the_user_still_needs_its_reply_in_the_result_not_in_the_question(env):
    s = crew(env)
    debates.add_comment(s.store, s.id, "@Export please use two digits for cents")
    w = s.next(s.exp)
    assert "two digits for cents" in w["turn"]
    assert s.answer(s.exp, w["step"], Q())["status"] == "posted"
    s.leads()
    s.lead(ANSWER(1, 1))
    assert "two digits for cents" in s.next(s.exp)["turn"]


def test_one_reminder_when_the_lead_went_quiet_with_a_question_and_none_while_the_user_has_it(env):
    s = crew(env)
    s.work(s.exp, Q())
    s.leads()
    for wanted in (1, 0):
        env.clock.t += s.s.live_nudge + 60
        s.next(s.exp)
        s.next(s.demo)
        s.remind()
        s.remind()
        assert len([x for x in s.subjects() if x.endswith("stopped: Menu export")]) == wanted
        if wanted:
            s.lead(PASS(1, 1))
            s.alerts()


def test_only_who_may_direct_the_seat_can_answer_others_see_the_question_without_the_box(env):
    s = crew(env, client="Harbor Bakery")
    client = s.store.client_for_name("Harbor Bakery")

    def invited(name, role):
        return team.use_link(s.store, team.invite(s.store, OWNER_ID, client, f"{name.lower()}@example.test", name, role),
                             "invite")

    dana, robin = invited("Dana", "Approver"), invited("Robin", "Commenter")
    seats.page_set_direct(s.access(), s.id, s.key_of("Export"), "owner", [])
    s.work(s.exp, Q())
    for who in (dana, robin):
        with pytest.raises(TeamError, match="Only the Owner, or an Approver who can direct Export"):
            s.user_answers(1, 1, "Cents.", who)
        html = s.page(who)
        assert "Should the export have prices with cents?" in html and "Send the answer" not in html
    seats.page_set_direct(s.access(), s.id, s.key_of("Export"), "approvers", [])
    assert "Send the answer" in s.page(dana)
    s.user_answers(1, 1, "Cents.", dana)
    assert "Dana answered on the board page" in s.next(s.exp)["turn"]


def test_the_words_of_a_question_are_shown_as_text_never_as_part_of_the_page(env):
    s = crew(env)
    s.work(s.exp, Q("Is <img src=x onerror=alert(1)> the right photo?"))
    html = s.page()
    assert "&lt;img src=x" in html and "<img src=x" not in html


def test_a_session_from_before_has_no_questions(env):
    s = Crew(env, demo=False)
    with s.store.tx() as c:
        change_settings(c, per_task=None, rounds=None)
    s.lead(T("Write the menu export"))
    w = s.next(s.exp)
    assert "post a question instead" not in w["turn"]
    assert s.answer(s.exp, w["step"], Q())["status"] == "rejected"


@pytest.mark.parametrize("seed", range(1, 41))
def test_any_order_of_moves_nothing_is_lost_and_nothing_gets_stuck(env, seed):
    roll = roller(seed)
    s = crew(env)
    keys, answers = [s.exp, s.demo], 0
    for _ in range(60):
        if s.debate.status == "done":
            break
        views, turns = s.views(), s.turns
        waits = [v for v in views if v.question]
        # A question always belongs to a task that isn't finished, and one passed on is the only reason a task is flagged.
        for v in views:
            assert (v.status == "flagged") == bool(v.question and v.question.passed is not None), v
        move = roll(6)
        if move < 2:
            w = s.next(keys[move])
            if w["state"] != "work":
                continue
            asked = sum(t.kind == "question" and t.round == move + 1 for t in turns)
            assert s.answer(keys[move], w["step"], Q() if roll(2) and asked < 5 else R())["status"] == "posted"
        elif move == 2 and waits:
            v = waits[roll(len(waits))]
            s.user_answers(v.n, v.question.n, "Cents.")
            answers += 1
        elif move == 3:
            s.pause()
            assert s.next(keys[roll(2)])["state"] == "wait"
            s.resume()
        elif s.debate.status != "flagged":
            turn = s.leads()
            named, rev = re.search(r"## Answers\ntask (\d+), question (\d+)", turn), s.asked_for(turn)
            if named:
                passes = roll(2)
                assert s.lead((PASS if passes else ANSWER)(int(named[1]), int(named[2]))).startswith("Posted")
                answers += not passes
            elif rev:
                assert s.lead(V(rev)).startswith("Posted")
    # From wherever it got to, everybody doing their part ends it.
    for _ in range(30):
        if s.debate.status == "done":
            break
        for v in s.views():
            if v.question:
                s.user_answers(v.n, v.question.n, "Cents.")
                answers += 1
        for k in keys:
            w = s.next(k)
            if w["state"] == "work":
                s.answer(k, w["step"], R())
        rev = s.asked_for(s.leads())
        if rev:
            s.lead(V(rev))
        elif all(x == "done" for x in s.states()):
            s.lead(WORKS)
    assert (s.debate.status, s.debate.outcome) == ("done", "accepted")
    kinds = [t.kind for t in s.turns]
    assert kinds.count("question") == kinds.count("answer") == answers
    # One phone alert for each question that was passed on.
    assert sum(x.startswith("Question for you") for x in s.subjects()) == kinds.count("passed")


def test_tells_questions_from_results_and_answers_from_reviews():
    assert is_question(Q()) and not is_question(R())
    with pytest.raises(FormatError):
        is_question(f"{Q()}\n{R()}")
    assert [is_answer(x) for x in (ANSWER(1, 1), PASS(1, 1), V("v1-000000000000"), T("Write", "Export"))] == \
        [True, True, False, False]
    assert answered_in(ANSWER(12, 3)) == (12, 3) and not answered_in("## Answer\nYes")
    assert parse_answer(PASS(1, 1))[0] == "passed"
    with pytest.raises(FormatError, match="not both"):
        parse_answer(f"{ANSWER(1, 1)}\n## Pass to the user\nNot sure.")
    with pytest.raises(FormatError, match="too short"):
        parse_question("## Question\nWhy?")
    said = "Nothing in the brief says no, but the user's words in this chat do: use cents."
    assert parse_answer(ANSWER(1, 1, "Yes.", said))[0] == "answer"
    assert parse_answer(ANSWER(1, 1, "Да.", "Бриф, решения"))[0] == "answer"
