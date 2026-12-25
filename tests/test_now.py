"""The project page: what needs the user, what each seat does right now, the last test, and Stop all seats. The same cases
as cloud/test/now.test.ts. Fake chats, a fake worker and a fake runner only."""

import re
import sqlite3
import threading

import pytest

from board import approvals, debates, now, project_board as pb, task_flow, team
from board.debates import DebateError
from board.now import SeatFacts, seat_now
from board.store import OWNER_ID
from harbor import ACCEPT, CHECK, DEMO, EXPORT, PASS, QUESTION, Harbor, report, result, task
from test_headless import web
from test_server import board  # noqa: F401  (a fixture)

A = "a" * 40
STEP = "the result for task 1"


# --- what a seat does right now, from the facts ----------------------------------------------------------------------


def of(paused=False, **f):
    return seat_now(SeatFacts(**{"kind": "chat", "app": "ChatGPT", "session": "d00000001", "silent": 0, **f}), paused)


def worker(state, **f):
    return of(kind="worker", worker=(state, f"the worker: {state}"), **f)


def test_a_chat_works_while_it_asks_may_have_stopped_after_five_minutes_and_has_to_be_opened_first():
    x = of(step=STEP)
    assert (x.state, x.words, x.ask) == ("working", "Working on the result for task 1.", False)
    assert of(step=STEP, silent=4).state == "working"
    x = of(step=STEP, silent=5)
    assert (x.state, x.ask) == ("quiet", True)
    assert "hasn't asked the board for 5 minutes. If its chat stopped, open it and say \"continue the board debate d00000001\"" \
        in x.words
    assert "3 hours" in of(step=STEP, silent=180).words
    x = of(step=STEP, joined=False, silent=None)
    assert (x.state, x.ask) == ("you", True) and 'Open a ChatGPT chat and say "join the board debate d00000001"' in x.words
    x = of(joined=False, silent=None)
    assert (x.state, x.ask) == ("quiet", False)


def test_a_workers_state_decides_and_only_what_the_user_can_fix_asks_for_them():
    def at(state):
        x = worker(state, step=STEP)
        return x.state, x.ask

    assert at("working") == at("idle") == ("working", False)
    assert at("queued") == ("other", False)
    assert at("limit") == ("quiet", False)  # the usage limit passes by itself
    assert at("away") == ("quiet", True)
    assert at("failed") == at("none") == at("new") == ("you", True)
    x = worker("away")
    assert (x.state, x.ask, x.words) == ("quiet", False, "No task now. The worker: away.")
    x = worker("failed")
    assert (x.state, x.ask) == ("you", True)


def test_a_persons_seat_a_held_task_a_task_that_cant_start_yet_the_lead_and_a_seat_the_board_runs():
    assert of(kind="person", mine=True, step=STEP).state == "you" and of(kind="person", step=STEP).state == "other"
    x = of(held=("you", "It has a question for you."))
    assert (x.state, x.ask) == ("you", False)
    x = of(next="task 3 starts after task 1")
    assert (x.state, x.words) == ("other", "Task 3 starts after task 1.")
    assert of(leads=True, others_busy=True).state == "other" and of(leads=True).state == "quiet"
    assert of(kind="headless", step=STEP).state == "working"
    x = of(kind="headless", step=STEP, wait_reason="Waiting for the usage limit to reset.")
    assert (x.state, x.ask, x.words) == ("quiet", False, "Waiting for the usage limit to reset. Next is the result for task 1.")


def test_stopped_a_run_that_hasnt_ended_yet_says_so():
    assert worker("working", step=STEP, paused=True).state == "stopping"
    assert worker("idle", step=STEP, paused=True).state == "stopped" and of(step=STEP, paused=True).state == "stopped"


# --- a round, as the project page sees it ----------------------------------------------------------------------------


def lab(env, seats=(EXPORT, DEMO)):
    h = Harbor(env, seats, texts=False)
    return h, h.start(), {k: h.pc(k) for k in h.keys}


def test_from_the_first_task_to_a_result_being_checked(env):
    h, r, pc = lab(env, (EXPORT, DEMO, CHECK))
    assert h.states() == {"Claude": "working", "Export": "quiet", "Demo": "quiet", "Reviewer": "quiet"}
    r.post(task("Export") + "\n" + task("Demo", "task 1"))
    x = h.seat_now("Export")
    assert (x.state, x.ask, x.words) == (
        "you", True, "Waiting for the worker to start on your computer. Next is the result for task 1.")
    pc["Export"].ask()
    pc["Export"].ask("working")
    assert h.states() == {"Claude": "other", "Export": "working", "Demo": "other", "Reviewer": "quiet"}
    assert h.seat_now("Demo").words == "Task 2 starts after task 1."
    assert pc["Export"].post(result()) == "posted"
    x = h.seat_now("Export")
    assert (x.state, x.words) == ("other", "Task 1: Its result is being checked by Reviewer.")
    x = h.seat_now("Reviewer")
    assert (x.state, x.ask) == ("you", True) and "join the board debate" in x.words


def test_a_question_is_the_leads_first_and_the_users_once_it_is_passed_on(env):
    h, r, pc = lab(env, (DEMO,))
    r.post(task("Demo"))
    pc["Demo"].does(QUESTION)
    x = h.seat_now("Demo")
    assert x.state == "other" and "Claude answers it, or passes it to you" in x.words
    assert h.seat_now("Claude").state == "working"
    r.post(PASS)
    x = h.seat_now("Demo")
    assert (x.state, x.words) == ("you", "It has a question for you.")
    task_flow.page_answer(r.access(), r.id, 1, 1, "Leave the date out.")
    assert h.seat_now("Demo").state == "working"


def test_a_computer_that_is_off_is_said_not_guessed_around(env):
    h, r, pc = lab(env, (DEMO,))
    r.post(task("Demo"))
    pc["Demo"].ask()
    env.clock.t += 600
    x = h.seat_now("Demo")
    assert (x.state, x.ask) == ("quiet", True) and "Its computer may be off" in x.words


def test_the_last_test_comes_from_this_session_and_before_its_first_test_from_an_earlier_one(env):
    h, r, pc = lab(env, (DEMO,))
    assert h.now()["last_test"] is None

    def full(x, failed="none"):
        x.post(task("Demo"))
        pc["Demo"].does(result())
        x.post(ACCEPT)
        x.post(report(failed))

    full(r)
    p = h.now()
    assert p["session"] is None and p["seats"] == [] and (p["last"]["id"], p["last"]["status"]) == (r.id, "Done")
    t = p["last_test"]
    assert (t["id"], t["test"].failed, t["test"].not_tested) == (r.id, [], ["the phone layout"])
    env.clock.t += 60
    two = h.start(users_words="Start a round on Harbor site: prices with cents")
    p = h.now()
    assert (p["session"]["debate"].id, p["last"], p["last_test"]["id"]) == (two.id, None, r.id)
    task_flow.page_set_rounds(two.access(), two.id, 1)
    full(two, "- prices have no cents")
    t = h.now()["last_test"]
    assert (t["id"], t["test"].failed) == (two.id, ["prices have no cents"])
    debates.stop(h.store, two.id)
    blog = pb.page_add_project(h.store, OWNER_ID, "Harbor blog", None)
    assert now.project_now(h.store, OWNER_ID, blog)["last_test"] is None


# --- Stop all seats --------------------------------------------------------------------------------------------------


def test_stop_ends_the_run_on_the_computer_keeps_the_work_and_resumes_where_it_was(env):
    h, r, pc = lab(env)
    r.post(task("Export") + "\n" + task("Demo", "task 1"))
    export = pc["Export"]
    step = export.ask()["step"]
    export.ask("working")
    h.stop_all()
    assert h.states() == {"Claude": "stopped", "Export": "stopping", "Demo": "stopped"}
    assert export.ask("working")["state"] != "work" and export.post(result()) != "posted"
    assert "paused" in r.listen().lower()
    export.have = ""
    export.ask()
    assert h.seat_now("Export").state == "stopped"
    assert h.stop_all() == []  # pressed twice
    h.go_on(r.id)
    h.go_on(r.id)
    again = export.ask()
    assert (again["state"], again["step"]) == ("work", step)
    assert export.post(result()) == "posted"


def test_it_also_stops_while_a_round_choice_a_question_or_an_approval_waits_and_each_still_waits_afterwards(env):
    h, r, pc = lab(env, (DEMO,))
    pb.page_add_hand(h.store, OWNER_ID, h.p, "publish the site")
    r.post(task("Demo"))
    pc["Demo"].does(QUESTION)
    r.post(PASS)
    task_flow.page_set_rounds(r.access(), r.id, 1)

    def again(check):
        pc["Demo"].ask()
        assert check()
        h.stop_all()
        assert h.states()["Demo"] == "stopped"
        h.go_on(r.id)
        assert check()

    again(lambda: h.seat_now("Demo").words == "It has a question for you.")
    task_flow.page_answer(r.access(), r.id, 1, 1, "Leave the date out.")
    pc["Demo"].does(result("- publish the site"))
    r.post(ACCEPT)
    again(lambda: (h.seat_now("Demo").state, h.seat_now("Demo").words) == (
        "you", "Waiting for your approval: publish the site."))
    approvals.decide_write(h.store, h.now()["session"]["actions"][0]["g"].id, True, "once", "", by=OWNER_ID)
    assert h.seat_now("Demo").state == "working"
    pc["Demo"].does(result())
    r.post(ACCEPT)
    r.post(report("- the link gives an error"))
    again(lambda: h.now()["session"]["rounds"].asks)
    x = h.seat_now("Claude")
    assert (x.state, x.ask) == ("you", False)


def test_it_stops_every_session_an_older_board_left_going_and_never_lets_two_go_on_together(env):
    h, r, _ = lab(env, (DEMO,))
    with h.store.tx() as c:
        c.execute("UPDATE debates SET project_id = NULL WHERE id = ?", (r.id,))
    env.clock.t += 1
    two = h.start(users_words="Start a round on Harbor site: prices with cents")
    with h.store.tx() as c:
        c.execute("UPDATE debates SET project_id = ? WHERE id = ?", (h.p, r.id))
    assert len(h.now()["others"]) == 1
    assert set(h.stop_all()) == {r.id, two.id}
    assert [x.debate.status for x in (r, two)] == ["paused", "paused"]
    h.go_on(two.id)
    assert h.now()["session"]["debate"].id == two.id
    with pytest.raises(DebateError, match="two would work in the same folders"):
        h.go_on(r.id)


def test_with_nothing_going_on_it_says_so_and_a_session_that_is_over_never_goes_on_again(env):
    h, r, _ = lab(env, (DEMO,))
    debates.stop(h.store, r.id)
    with pytest.raises(DebateError, match="nothing to stop"):
        h.stop_all()
    with pytest.raises(DebateError, match="That session is over"):
        h.go_on(r.id)


# --- the page --------------------------------------------------------------------------------------------------------


class Site:
    """The same round, on a board that runs."""

    def __init__(self, board, env):
        self.base, self.store = board
        self.h = Harbor(env, [DEMO], store=self.store, texts=False)
        self.r, self.demo, self.c = self.h.start(), self.h.pc("Demo"), web(self.base)
        self.at = f"/projects/{self.h.p}"

    def get(self, path):
        return self.c.get(self.base + path).text

    def post(self, path, **data):
        return self.c.post(self.base + path, data=data)


def test_it_shows_what_needs_the_user_first_answers_and_approves_right_there_and_comes_back(board, env):
    s = Site(board, env)
    at, r = s.at, s.r
    pb.page_add_hand(s.store, OWNER_ID, s.h.p, "publish the site")
    task_flow.page_set_rounds(r.access(), r.id, 1)
    assert "Nothing needs you right now" in s.get(at)
    r.post(task("Demo"))
    s.demo.does(QUESTION)
    assert "1 question the lead is looking at" in s.get(at)
    r.post(PASS)
    text = s.get(at)
    order = [text.find(x) for x in ("Needs you (1)", "Demo has a question for you", "round 1 of at most", "Last test",
                                    "Stop all seats", '<details class="card" id="setup"', 'id="lists"', 'id="runner"',
                                    'id="sessions"')]
    assert order == sorted(order) and order[0] > 0, order
    assert not re.search(r"<details[^>]* open", text) and "<b>in it</b>" not in text
    empty = s.post(f"/d/{r.id}/answer", task="1", question="1", text=" ", back=at)
    assert empty.status_code == 400 and "The answer is empty." in empty.text and "Stop all seats" in empty.text
    assert s.post(f"/d/{r.id}/answer", task="1", question="1", text="Leave the date out.", back=at).headers["location"] == at
    s.demo.does(result("- publish the site"))
    r.post(ACCEPT)
    text = s.get(f"{at}/live")
    assert "Your approval is needed: publish the site" in text and "<html" not in text
    g = s.h.now()["session"]["actions"][0]["g"].id
    assert s.post(f"{at}/stop").headers["location"] == at
    text = s.get(at)
    assert "Resume all seats" in text and "Stop all seats?" not in text and f"/grants/{g}/approve" not in text
    early = s.post(f"/grants/{g}/approve", back=at)
    assert early.status_code == 400 and "This session is paused. Resume it, then decide." in early.text
    assert s.post(f"{at}/go", session=r.id).headers["location"] == at
    assert s.post(f"/grants/{g}/approve", back=at).headers["location"] == at
    s.demo.does(result())
    r.post(ACCEPT)
    r.post(report("- the link gives an <i>error</i>"))
    text = s.get(at)
    assert "One more round" in text and "1 failed" in text and "<i>error</i>" not in text
    assert s.post(f"/d/{r.id}/round", choice="finish", round="1", back=at).headers["location"] == at
    text = s.get(at)
    assert "Nothing is going on." in text and "Stop all seats" not in text
    assert s.post(f"{at}/stop").status_code == 400


def test_it_says_when_an_approved_command_still_runs_after_stop(board, env):
    s = Site(board, env)
    runner = pb.make_runner_key(s.store, OWNER_ID, s.h.p)
    offers = [{"name": "push main", "command": "git push origin HEAD:main"}]
    pb.runner_next(s.store, runner, offers)
    s.r.post(task("Demo"))
    s.demo.does(result(f"- push main at commit {A}"))
    s.r.post(ACCEPT)
    approvals.decide_write(s.store, s.h.now()["session"]["actions"][0]["g"].id, True, "once", "", by=OWNER_ID)
    x = s.h.seat_now("Demo")
    assert x.state == "other" and "Waiting for the runner on your computer: push main. Now: " in x.words
    o = pb.runner_next(s.store, runner, offers)
    pb.runner_start(s.store, runner, o["id"], o["command"], o["commit"], o["revision"])
    s.h.stop_all()
    assert "Still running on your computer:</strong> push main" in s.get(s.at)


def test_a_page_reads_one_moment_and_neither_waits_for_a_writer_nor_holds_one_up(board, env):
    s = Site(board, env)
    s.r.post(task("Demo"))
    path, real, opened, me = s.store.path, sqlite3.connect, [], threading.get_ident()  # the running board has threads too

    def counted(file, *args, **more):
        if str(file) == str(path) and threading.get_ident() == me:
            opened.append(1)
        return real(file, *args, **more)

    writer = real(path, isolation_level=None, timeout=1)
    try:
        # While something else writes, each page still comes at once, and shows what was there before.
        writer.execute("BEGIN IMMEDIATE")
        writer.execute("UPDATE projects SET name = 'Harbor shop'")
        with pytest.MonkeyPatch.context() as m:
            m.setattr(sqlite3, "connect", counted)
            for view in (s.h.now, s.h.view):
                opened.clear()
                assert view()["project"].name == "Harbor site"
                assert len(opened) == 1
        writer.execute("COMMIT")
        with s.store.reading() as page:
            assert pb.project(page, s.h.p).name == "Harbor shop"
            # While a page is being read, a writer isn't held up, and the page keeps seeing the same moment.
            writer.execute("UPDATE projects SET name = 'Harbor site'")
            assert pb.project(page, s.h.p).name == "Harbor shop"
            with page.reading() as inner:
                assert inner is page
            with pytest.raises(sqlite3.OperationalError, match="readonly"):
                pb.page_add_project(page, OWNER_ID, "Harbor blog", None)
        assert s.h.now()["project"].name == "Harbor site"
    finally:
        writer.close()
    for at in (s.at, f"{s.at}/live", f"/d/{s.r.id}", f"/d/{s.r.id}/live"):
        assert s.c.get(s.base + at).status_code == 200


def test_only_the_owner_sees_or_stops_it_looking_changes_nothing_and_a_button_cant_lead_anywhere_else(board, env):
    from board.auth import Sessions
    import httpx2

    s = Site(board, env)
    dana, at, r = s.h.dana(), s.at, s.r
    cookie = Sessions(env.settings.data_dir / "session.key").make(dana)
    with httpx2.Client(cookies={"board_session": cookie}, follow_redirects=False) as c:
        assert [c.get(s.base + at).status_code, c.get(f"{s.base}{at}/live").status_code,
                c.post(f"{s.base}{at}/stop").status_code,
                c.post(f"{s.base}{at}/go", data={"session": r.id}).status_code] == [404] * 4
    assert httpx2.get(f"{s.base}{at}/live").status_code == 401
    for refused in (lambda: now.project_now(s.store, dana, s.h.p), lambda: now.page_stop_all(s.store, dana, s.h.p)):
        with pytest.raises(team.NotFound, match="no such project"):
            refused()
    for path in ("stop", "go"):
        assert s.c.get(f"{s.base}{at}/{path}").status_code in (404, 405)
    assert s.post("/projects/99/stop").status_code == 404 and r.debate.status != "paused"
    # Another project's session can't be reached through this one.
    other = pb.page_add_project(s.store, OWNER_ID, "Harbor blog", None)
    s.h.stop_all()
    assert s.post(f"/projects/{other}/go", session=r.id).status_code == 400 and r.debate.status == "paused"
    s.h.go_on(r.id)
    r.post(task("Demo"))
    s.demo.does(QUESTION)
    for back in ("https://evil.example/projects/1", "//evil.example", "/projects/1/stop", "/projects/1?open=x"):
        text = s.post(f"/d/{r.id}/answer", task="1", question="1", text="", back=back).text
        assert "The answer is empty." in text and "evil.example" not in text
    gone = s.post(f"/d/{r.id}/answer", task="1", question="1", text="No date.", back="https://evil.example/projects/1")
    assert gone.headers["location"] == f"/d/{r.id}"
