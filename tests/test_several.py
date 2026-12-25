"""Several tasks at once in one session: two workers side by side, a task that waits for another, and approvals, checks and
versions that belong to one task only. The same cases as cloud/test/tasks.test.ts."""

import sqlite3

import pytest

from board import debates, files, project_board as pb, seats, tools
from board.approvals import ApprovalError
from board.debates import DebateError
from board.models import DebateSettings
from board.several import PlanFor, Task, is_plan, overall, parse_lead_review, parse_plan, ready, stuck
from board.store import SCHEMA_VERSION, Store
from board.turnfmt import FormatError
from crew import CHECK, A, Crew, R, T, V, one_connection
from older import WORKS, before_tasks

BOTH = f"{T('Write the menu export', 'Export')}\n{T('Draw the demo page', 'Demo site')}"
AFTER = f"{T('Write the menu export', 'Export')}\n{T('Use the new export in the demo', 'Demo site', 'task 1')}"


def crew(env, plan=BOTH, **kw):
    s = Crew(env, **kw)
    if plan:
        said = s.lead(plan)
        assert said.startswith("Posted"), said
    return s


# --- two workers side by side


def test_each_gets_its_own_task_at_once_and_the_lead_reviews_whichever_comes_first(env):
    s = Crew(env)
    assert '- "Demo site"' in s.leads()
    said = s.lead(BOTH)
    assert "Task 1, for Export: started." in said and "Task 2, for Demo site: started." in said
    a, b = s.next(s.exp), s.next(s.demo)
    assert [a["state"], b["state"]] == ["work", "work"]
    assert "Write the menu export" in a["turn"] and "Draw the demo page" not in a["turn"]
    assert "Draw the demo page" in b["turn"]
    assert s.answer(s.demo, b["step"], R("The demo page is drawn."))["status"] == "posted"
    # The export worker's work is untouched by that.
    again = s.next(s.exp, a["step"])
    assert (again["state"], again["step"]) == ("work", a["step"]) and "turn" not in again
    turn = s.leads()
    assert "result for task 2" in turn and f"## Reviewed\n{s.task(2).revision}" in turn
    s.lead(V(s.task(2).revision))
    assert s.states() == ["running", "done"] and s.debate.status == "running"
    s.answer(s.exp, a["step"], R("The export is written."))
    s.leads()
    assert "Every task of round 1 is finished" in s.lead(V(s.task(1).revision))
    assert "The collaboration is finished" in s.lead(WORKS)
    assert (s.debate.status, s.debate.outcome) == ("done", "accepted")
    assert len([x for x in s.subjects() if x.startswith("Tasks done")]) == 1


def test_a_review_counts_for_the_version_it_names_and_never_for_the_other_task(env):
    s = crew(env)
    # The same words from both: still two versions with ids of their own.
    s.work(s.exp, R())
    s.work(s.demo, R())
    one, two = s.task(1).revision, s.task(2).revision
    assert one != two and one in s.leads()
    assert "Nothing was posted" in s.lead(V("v1-000000000000"))
    s.lead(V(two, "revise"))
    assert s.states() == ["running", "running"]
    assert "Checked against the criteria" in s.next(s.demo)["turn"] and s.next(s.exp)["state"] == "wait"
    # The lead was handed task 1 before; what it posts without a version is for that one.
    s.lead(V("", "stop"))
    assert s.task(1).words == "stopped by the lead" and s.task(2).status == "running"


def test_a_seat_does_one_task_at_a_time_in_order(env):
    s = crew(env, f"{T('Write the menu export', 'Export')}\n{T('Document the menu export', 'Export')}")
    assert s.task(2).words == "starts when Export is done with task 1"
    s.work(s.exp, R())
    assert s.next(s.exp)["state"] == "wait"
    s.lead(V(s.task(1).revision))
    assert "Document the menu export" in s.next(s.exp)["turn"]


def test_what_one_seat_shared_isnt_counted_into_the_other_seats_result(env):
    s = crew(env)
    for label, name in (("Export", "export.txt"), ("Demo site", "page.txt")):
        handle = next(x.handle for x in s.store.seats(s.id).values() if x.label == label)
        files.share_file(s.store, "claude", limits=files.Limits(5_000_000, 1_000_000_000), debate_id=s.id, name=name,
                         text="croissant,3.50", handle=handle)
    s.work(s.demo, R())
    assert [f.name for f in s.turns[-1].files] == ["page.txt"]


# --- a task that waits for another


def test_starts_once_the_first_is_accepted_and_what_was_approved_ran_well_and_gets_its_result(env):
    s = crew(env, AFTER, project=True)
    assert s.task(2).words == "starts after task 1" and s.next(s.demo)["state"] == "wait"
    s.work(s.exp, R("Export 2.0 writes CSV.", f"- publish at commit {A}"))
    s.lead(V(s.task(1).revision))
    assert s.task(1).status == s.debate.status == "waiting_approval" and s.next(s.demo)["state"] == "wait"
    s.decide_action(True)
    o = s.offer()
    assert o["state"] == "run"
    s.start(o)
    assert s.next(s.demo)["state"] == "wait"
    pb.runner_done(s.store, s.runner, o["id"], "ok", 0, "")
    # Its worker reports what happened, the lead accepts, and only then does the demo start.
    assert s.next(s.demo)["state"] == "wait"
    s.work(s.exp, R("Published 2.0."))
    s.lead(V(s.task(1).revision))
    turn = s.next(s.demo)["turn"]
    assert "It builds on task 1, which is done" in turn and "Published 2.0." in turn


def test_doesnt_start_when_the_publish_failed_the_lead_decides_and_can_start_it_anyway(env):
    s = crew(env, AFTER, project=True)
    s.work(s.exp, R("Export 2.0.", f"- publish at commit {A}"))
    s.lead(V(s.task(1).revision))
    s.decide_action(False, "not today")
    assert "DECLINED" in s.leads()
    assert "Task 2 won't start by itself" in s.lead(V(s.task(1).revision))
    assert s.debate.status == "running" and s.next(s.demo)["state"] == "wait"
    assert "ended without finishing" in s.leads()
    assert "Not posted" in s.lead("## Start anyway\n- task 1")
    assert "Task 2, for Demo site: started." in s.lead("## Start anyway\n- task 2")
    # It is told that what it builds on isn't finished, with what there is.
    turn = s.next(s.demo)["turn"]
    assert "ended without finishing; the lead started this one anyway" in turn and "Export 2.0." in turn


def test_an_approval_that_waits_stops_only_its_own_task(env):
    s = crew(env)
    s.work(s.exp, R("Ready.", "- Publish the export"))
    s.lead(V(s.task(1).revision))
    assert s.states() == ["waiting_approval", "running"] and s.debate.status == "running"
    s.work(s.demo, R("The page is drawn.", "- Put the demo page online"))
    # The other task's result came in between: the approval still stands for its own version.
    assert s.task(1).approval.asks == ["Publish the export"]
    s.lead(V(s.task(2).revision))
    assert s.debate.status == "waiting_approval" and "Task 1: " in s.debate.wait_reason
    s.decide(False, "not yet", 2)
    assert s.states() == ["waiting_approval", "running"] and "The user DECLINED" in s.leads()
    s.decide(True, "", 1)
    assert "the user APPROVED" in s.next(s.exp)["turn"]
    with pytest.raises((DebateError, ApprovalError)):
        s.decide(True, "", 1)


def test_a_command_approved_for_one_task_still_runs_after_the_other_task_posted(env):
    s = crew(env, project=True)
    s.work(s.exp, R("Ready.", f"- publish at commit {A}"))
    s.lead(V(s.task(1).revision))
    s.decide_action(True)
    s.work(s.demo, R())
    s.lead(V(s.task(2).revision, "revise"))
    o = s.offer()
    assert o["state"] == "run" and s.start(o) == {"state": "go"}


# --- giving out and dropping


def test_the_lead_can_give_out_more_while_the_others_work_and_the_same_post_twice_counts_once(env):
    s = crew(env, T("Write the menu export", "Export"))
    more = T("Draw the demo page", "Demo site")
    assert "Task 2, for Demo site: started." in s.lead(more)
    assert "It isn't this chat's turn" in s.lead(more) and len(s.views()) == 2
    assert "It isn't this chat's turn" in s.lead("I think we should also look at the prices.")


def test_a_dropped_tasks_late_answer_isnt_posted_and_dropping_the_last_one_ends_the_session(env):
    s = crew(env)
    w = s.next(s.exp)
    assert "Dropped task 1" in s.lead("## Drop\n- task 1")
    assert s.answer(s.exp, w["step"], R())["status"] == "moved" and s.next(s.exp, w["step"])["state"] == "wait"
    s.lead("## Drop\n- task 2")
    assert (s.debate.status, s.debate.outcome) == ("done", "stopped")


def test_a_chat_that_was_handed_a_task_which_moved_on_posts_nothing(env):
    s = crew(env, checker=True)
    w = s.next(s.exp)
    assert s.answer(s.exp, w["step"], R())["status"] == "posted"
    assert s.answer(s.exp, w["step"], R())["status"] == "already"
    assert "It isn't this chat's turn" in s.lead(V(s.task(1).revision))


def test_the_plan_is_refused_with_every_problem_in_plain_words(env):
    s = crew(env, "", most=3, checker=True)
    bad = s.lead("\n".join([T("Write the menu export", "Nobody"), T("Draw the demo page", "Demo site", "task 9"),
                            T("Look at everything", "Reviewer", "task 3"), T("One more thing", "Export")]))
    for words in ('no seat named "Nobody"', '"Export", "Demo site"', "task 2 waits for task 9, which doesn't exist",
                  'no seat named "Reviewer"', "task 3 can't wait for itself", "this round can have only 3 more"):
        assert words in bad
    assert s.views() == []


def test_a_seat_with_a_task_cant_be_turned_into_one_that_must_pass_results(env):
    s = crew(env, T("Draw the demo page", "Demo site"))
    with pytest.raises(DebateError, match="has a task in this session"):
        seats.page_set_seat(s.store, s.s, s.access(), s.id, s.key_of("Demo site"), "", {"must_pass": True})


# --- a seat that must pass results


def test_checks_every_task_and_its_verdict_counts_for_the_version_it_names(env):
    s = crew(env, checker=True)
    s.work(s.exp, R("The export."))
    s.work(s.demo, R("The page."))
    assert s.states() == ["in_review", "in_review"]
    assert s.task(1).revision in s.wait("gpt", s.checker)
    s.check_post(CHECK("pass", s.task(1).revision))
    assert s.states() == ["running", "in_review"] and s.task(2).revision in s.wait("gpt", s.checker)
    s.check_post(CHECK("fix", s.task(2).revision))
    assert "name the file format" in s.next(s.demo)["turn"] and "result for task 1" in s.leads()


def test_a_flagged_result_waits_and_accept_anyway_is_for_the_version_on_the_card(env):
    s = crew(env, checker=True)
    s.work(s.exp, R("The export."))
    s.work(s.demo, R("The page."))
    s.check_post(CHECK("flag", s.task(2).revision))
    assert s.states() == ["in_review", "flagged"]
    with pytest.raises(DebateError, match="The result changed"):
        seats.page_accept_anyway(s.store, s.access(), s.id, "", "v7-000000000000")
    seats.page_accept_anyway(s.store, s.access(), s.id, "fine", s.task(2).revision)
    assert s.states() == ["in_review", "running"]


def test_a_checker_reads_the_files_of_the_result_it_was_given(env):
    s = crew(env, checker=True)
    for key, label, text in ((s.exp, "Export", "croissant,3.50"), (s.demo, "Demo site", "Croissant $3.50")):
        handle = next(x.handle for x in s.store.seats(s.id).values() if x.label == label)
        files.share_file(s.store, "claude", limits=files.Limits(5_000_000, 1_000_000_000), debate_id=s.id, name="menu.txt",
                         text=text, handle=handle)
        s.work(key, R())
    first = s.wait("gpt", s.checker)
    assert s.task(1).revision in first
    s.check_post(CHECK("pass", s.task(1).revision))
    assert s.task(2).revision in s.wait("gpt", s.checker)
    owner = files.owner_of(s.store, s.id, "")
    assert [f.name for f in files._under_check(s.store, owner, s.checker).values()] == ["menu.txt"]


# --- the session around its tasks


def test_a_pause_stops_every_seat_and_resume_brings_each_task_back_where_it_was(env):
    s = crew(env)
    s.work(s.exp, R("Ready.", "- Publish the export"))
    s.lead(V(s.task(1).revision))
    s.pause()
    assert s.next(s.demo)["state"] == "wait"
    s.resume()
    assert s.states() == ["waiting_approval", "running"] and s.next(s.demo)["state"] == "work"
    debates.stop(s.store, s.id)
    assert s.next(s.demo)["state"] == "over" and s.task(2).words == "not finished when the session ended"


def test_the_page_shows_every_task_and_one_approval_card_for_each_that_waits(env):
    s = crew(env)
    for key in (s.exp, s.demo):
        s.work(key, R("Ready.", "- Put it online"))
    for n in (1, 2):
        s.lead(V(s.task(n).revision))
    html = s.page()
    for words in ("Task 1: Your approval is needed", "Task 2: Your approval is needed", 'name="task" value="2"',
                  "Tasks 1, 2, from", "Where each task stands is below."):
        assert words in html, words
    assert "Task 2 (Demo site): " in tools.get_status(s.store, s.s, s.id)


def test_one_reminder_for_each_quiet_seat_not_one_for_each_thing_that_waits(env):
    s = crew(env)
    for key in (s.exp, s.demo):
        s.work(key, R())
    s.alerts()
    for n in (1, 2):
        env.clock.t += s.s.live_nudge * 2
        s.remind()
        s.remind()
        assert len(s.subjects()) == 1
        # The next thing that waits for it gets its own reminder once the first is done.
        if n == 1:
            s.leads()
            s.lead(V(s.task(1).revision))


def test_the_move_to_version_12_keeps_a_copy_and_a_session_from_before_finishes_in_one_line(env):
    s = crew(env, "")
    conn = sqlite3.connect(s.store.path)
    before_tasks(conn)
    conn.execute("UPDATE meta SET value = '11' WHERE key = 'schema_version'")
    conn.commit()
    conn.close()
    store = Store(s.store.path, clock=env.clock)
    note = store.migration_note()
    assert (note["from"], note["to"]) == (11, SCHEMA_VERSION) and f"before-v{SCHEMA_VERSION}" in note["backup"]
    assert note["task_sessions_in_one_line"] == 1
    assert not sqlite3.connect(store.backup).execute("SELECT 1 FROM sqlite_master WHERE name = 'session_tasks'").fetchall()
    one_connection(store)
    s.store = env.store = env.runner.store = store
    assert store.get_debate(s.id).settings.per_task is None
    s.lead(T("Write the menu export"))
    s.work(s.exp, R())
    assert "The collaboration is finished" in s.lead(V(""))
    assert s.debate.outcome == "accepted" and store.tasks_of(s.id) == []
    assert "Tasks 1" not in s.page() and Crew(env).debate.settings.per_task


def test_deleting_a_session_takes_its_tasks_with_it(env):
    s = crew(env, T("Write the menu export", "Export"))
    debates.stop(s.store, s.id)
    s.store.delete_debate(s.id)
    with s.store.tx() as c:
        assert c.execute("SELECT COUNT(*) FROM session_tasks").fetchone()[0] == 0


def test_another_computer_is_refused_and_a_worker_without_the_work_gets_it_in_full(env):
    s = crew(env, T("Write the menu export", "Export"))
    w = s.next(s.exp)
    s.next(s.exp, w["step"])
    assert s.next(s.exp, w["step"], "pc-2")["state"] == "busy"
    assert "Write the menu export" in s.next(s.exp)["turn"]


def test_a_queued_worker_says_so_and_the_lead_reads_it(env):
    s = crew(env)
    w = s.next(s.demo)
    s.next(s.demo, w["step"], state="queued")
    assert "once another seat's run on that computer is done" in s.leads()


# --- the rules by themselves


def of(n, **x):
    return Task(**{"id": n, "n": n, "round": 1, "seat": "a", "waits": [], "state": "open", "outcome": "", "text": "",
                   "reason": "", "turn_id": 1, "created_at": 0, "started_at": None, "ended_at": None, **x})


F = PlanFor(all=[of(1, state="done", outcome="stopped"), of(2, waits=[1])], seats=[("a", "Export"), ("b", "Demo site")],
            usual="a", most=9)


def test_starts_one_task_for_each_seat_lowest_number_first_and_none_that_waits():
    assert [x.n for x in ready([of(1), of(2), of(3, seat="b", waits=[1]), of(4, seat="b")])] == [1, 4]
    assert ready([of(1, state="waiting_approval"), of(2)]) == []
    assert [x.n for x in ready([of(1, state="done", outcome="accepted"), of(2, waits=[1])])] == [2]
    assert [x.n for x in stuck(F.all)] == [2]
    assert overall([of(1, state="waiting_approval"), of(2, state="in_review", seat="b")]) == "in_review"


def test_reads_tasks_what_they_wait_for_and_what_is_dropped():
    got = parse_plan(f"{T('Write the first new part')}\n{T('Write the second new part', 'demo site', 'tasks 3 and 2')}\n"
                     "## Drop\n- none", F)
    assert [(x.n, x.seat, x.waits) for x in got.tasks] == [(3, "a", []), (4, "b", [3, 2])] and got.drop == got.start == []
    assert parse_plan("## Drop\n- task 2 (not needed)", F).drop == [2]
    for text, words in (
            (T("Write the first new part", "", "task 1"), "ended without finishing"),
            (f"{T('Write the first new part', '', '4')}\n{T('Write the second new part', '', '3')}",
             "waits for itself through other tasks"),
            (T("Write the first new part").replace("## Task", "## Task 7"), "its number here is 3"),
            (T("Write the first new part", "", "the export"), "'Waits for' must name tasks by number")):
        with pytest.raises(FormatError) as e:
            parse_plan(text, F)
        assert words in "; ".join(e.value.problems)
    assert [is_plan(x) for x in (T("x"), V(""), "## Drop\n1", "hello")] == [True, False, True, False]


def test_a_seat_named_in_another_alphabet_isnt_taken_for_no_seat():
    g = PlanFor(all=F.all, seats=[*F.seats, ("c", "Экспорт")], usual="a", most=9)
    assert parse_plan(T("Write the first new part", "Экспорт"), g).tasks[0].seat == "c"
    with pytest.raises(FormatError, match='no seat named "Другой"'):
        parse_plan(T("Write the first new part", "Другой"), g)


def test_reads_a_review_with_new_tasks_in_it():
    parsed, plan = parse_lead_review(V("v2-1a2b3c4d5e6f", "accept", T("Write the next part", "Demo site")), F)
    assert (parsed.revision, parsed.verdict, [x.seat for x in plan.tasks]) == ("v2-1a2b3c4d5e6f", "accept", ["b"])


def test_settings_from_before_have_neither():
    assert (DebateSettings().per_task, DebateSettings().rounds) == (None, None)
