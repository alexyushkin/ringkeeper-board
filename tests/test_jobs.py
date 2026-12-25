"""Seat jobs in the user's words, the four switches, and the review flow (multi-seat, part 2). Fake chats only: the
same cases as cloud/test/jobs.test.ts."""

import asyncio
import re

import pytest

from board import debates, live, seats, team, tools
from board.store import OWNER_ID
from board.threads import threads, view_of
from older import WORKS

BRIEF = {
    "summary": "A made-up bakery, Harbor Bakery, wants a one-page spring menu with prices and allergy notes, written for "
               "its website.",
    "goal": "A finished menu page the owner can paste into the website.",
    "decisions_so_far": ["none yet"],
    "open_questions": ["Which items and prices go on the spring menu?"],
    "constraints": ["No claims that can't be checked"],
}
TASK = ("## Task\nWrite the spring menu page: six items with prices and allergy notes, in plain English.\n\n"
        "## Acceptance criteria\n- six items, each priced\n- allergy notes on each\n")
PASS = "## Verdict\npass\n\n## Notes\nEvery claim checks out against the brief.\n"
FIX = ("## Verdict\nfix\n\n## Notes\nTwo prices don't match the brief.\n\n## Changes\n- Make the croissant $3.50\n"
       "- Make the scone $3.00\n")
FLAG = ("## Verdict\nflag for user\n\n## Notes\nThe gluten-free claim on the rye loaf can't be checked; the owner "
        "should decide.\n")
ACCEPT = "## Verdict\naccept\n\n## Notes\nMeets the criteria.\n"


def result(v: int) -> str:
    return f"## Result\nVersion {v}: six items with prices and allergy notes, ready to paste.\n\n## Needs approval\n- none\n"


def id_of(text: str) -> str:
    return re.search(r"(?:Live debate|Task session) (d[0-9a-f]{8})", text).group(1)


def handle_of(text: str) -> str:
    return re.search(r"handle for d[0-9a-f]{8}: (h-[0-9a-f]+)", text).group(1)


class Board:
    def __init__(self, env):
        self.env, self.store, self.s = env, env.store, env.settings

    def open(self, app="claude", mode="tasks", title="Spring menu", **kw) -> str:
        return tools.open_debate(self.store, self.s, title=title, brief=BRIEF, documents=None, invite=None, focus="",
                                 max_rounds=None, mode=mode, client=None, caller_app=app, **kw)

    def join(self, app, debate_id, chat="", seat=""):
        return live.join(self.store, self.s, app, debate_id, "", chat, seat=seat)

    def wait(self, app, debate_id, handle):
        return asyncio.run(live.wait_for_turn(self.store, self.s, app, debate_id, wait=0, poll=0.01, handle=handle))

    def post(self, app, debate_id, text, handle):
        return live.post_turn(self.store, self.s, self.env.runner, app, debate_id, text, handle=handle)

    def status(self, debate_id):
        return self.store.get_debate(debate_id).status

    def key_of(self, debate_id, label):
        return next(x.key for x in self.store.seats(debate_id).values() if x.label == label)

    def pending(self, debate_id):
        from board.engine import pending_checkers

        return pending_checkers(self.store.get_debate(debate_id), self.store.turns(debate_id))

    def owner(self, debate_id):
        return team.debate_access(self.store, OWNER_ID, debate_id)

    def subjects(self, debate_id):
        return [o["subject"] for o in self.store.outbox(debate_id)]

    def add_seat(self, debate_id, handle, **kw):
        return seats.add_seat(self.store, self.s, "claude", debate_id, handle, **kw)

    def set_seat_job(self, debate_id, handle, target, job, sw, words, app="claude"):
        return seats.set_seat_job(self.store, self.s, app, debate_id, handle, target, job, sw, words)

    def team(self):
        """This Claude chat leads, Claude Code works, a ChatGPT chat fact-checks and a second Claude chat reviews;
        both must pass results."""
        opened = self.open(other_app="claude", other_label="Claude Code")
        debate_id, lead = id_of(opened), handle_of(opened)
        worker = handle_of(self.join("claude", debate_id, "repo"))
        self.add_seat(debate_id, lead, app="chatgpt", label="Fact-checker", job="fact-check every claim with real sources",
                      switches={"must_pass": True, "sees_every_version": False},
                      users_words="Bring in a ChatGPT fact-checker: fact-check every claim with real sources, and it "
                                  "must pass every result.")
        self.add_seat(debate_id, lead, app="claude", label="Reviewer", job="review every result against the spec",
                      switches={"must_pass": True, "sees_every_version": False},
                      users_words="And a Claude reviewer: review every result against the spec.")
        fact = handle_of(self.join("gpt", debate_id, "Fact-check chat", "Fact-checker"))
        rev = handle_of(self.join("claude", debate_id, "Reviewer chat", "Reviewer"))
        self.wait("claude", debate_id, lead)
        self.post("claude", debate_id, TASK, lead)
        return debate_id, lead, worker, fact, rev


@pytest.fixture
def b(env):
    return Board(env)


# --- the review flow -------------------------------------------------------------------------------------------


def test_a_result_reaches_the_lead_only_once_both_checkers_have_passed_it(b):
    d, lead, worker, fact, rev = b.team()
    assert "Task 1 from the Claude chat" in b.wait("claude", d, worker)
    assert "Fact-checker and Reviewer must pass it before the lead sees it" in b.post("claude", d, result(1), worker)
    assert b.status(d) == "in_review"
    assert "Still" in b.wait("claude", d, lead)  # the lead isn't given it yet
    turn = b.wait("gpt", d, fact)
    assert '"fact-check every claim with real sources"' in turn
    assert "posted version 1 of the result" in turn
    assert "Still waiting for Reviewer" in b.post("gpt", d, PASS, fact)
    assert "Still" in b.wait("claude", d, lead)
    assert "Every checker passed it" in b.post("claude", d, PASS, rev)
    assert "checked and passed by Fact-checker and Reviewer" in b.wait("claude", d, lead)
    assert "finished" in b.post("claude", d, ACCEPT, lead)
    b.post("claude", d, WORKS, lead)
    assert b.status(d) == "done"


def test_a_fix_sends_it_back_with_the_notes_and_only_the_checker_that_asked_checks_version_2(b):
    d, lead, worker, fact, rev = b.team()
    b.post("claude", d, result(1), worker)
    b.post("gpt", d, PASS, fact)
    assert "goes back to Claude Code" in b.post("claude", d, FIX, rev)
    back = b.wait("claude", d, worker)
    assert "From Reviewer (fix)" in back and "Make the croissant $3.50" in back
    b.post("claude", d, result(2), worker)
    assert b.pending(d) == [b.key_of(d, "Reviewer")]
    assert "Still" in b.wait("gpt", d, fact)
    assert "Every checker passed it" in b.post("claude", d, PASS, rev)


def test_a_checker_that_sees_every_version_checks_version_2_too(b):
    d, lead, worker, fact, rev = b.team()
    b.set_seat_job(d, lead, "Fact-checker", None, {"sees_every_version": True}, "The fact-checker must see every version.")
    b.post("claude", d, result(1), worker)
    b.post("gpt", d, PASS, fact)
    b.post("claude", d, FIX, rev)
    b.post("claude", d, result(2), worker)
    assert sorted(b.pending(d)) == sorted([b.key_of(d, "Fact-checker"), b.key_of(d, "Reviewer")])


def test_a_flag_pauses_the_result_tells_the_user_and_nothing_moves_until_they_act(b):
    d, lead, worker, fact, rev = b.team()
    b.post("claude", d, result(1), worker)
    assert "flagged for the user" in b.post("gpt", d, FLAG, fact)
    assert b.status(d) == "flagged"
    assert b.store.get_debate(d).wait_reason == "Fact-checker wants you to look at this."
    assert "Look at this: Spring menu" in b.subjects(d)
    assert "Nothing was posted" in b.post("claude", d, PASS, rev)
    assert "result for task 1" not in b.wait("claude", d, lead)
    seats.page_send_back(b.store, b.owner(d), d, "Drop the gluten-free claim.")
    assert b.status(d) == "running"
    assert "Drop the gluten-free claim." in b.wait("claude", d, worker)


def test_accept_anyway_gives_it_to_the_lead_and_is_logged(b):
    d, lead, worker, fact, _ = b.team()
    b.post("claude", d, result(1), worker)
    b.post("gpt", d, FLAG, fact)
    seats.page_accept_anyway(b.store, b.owner(d), d, "I checked the rye myself.")
    assert b.status(d) == "running"
    assert ("The user accepted it anyway on the board page: Accepted anyway by the Owner. I checked the rye myself."
            in b.wait("claude", d, lead))
    assert any("accepted the result anyway" in c.text for c in b.store.comments(d))


def test_after_three_rounds_of_fixes_the_result_is_flagged_not_looped_forever(b):
    d, lead, worker, fact, rev = b.team()
    b.post("claude", d, result(1), worker)
    b.post("gpt", d, PASS, fact)
    for v in (2, 3, 4):
        b.post("claude", d, FIX, rev)
        assert b.status(d) == "running"
        b.post("claude", d, result(v), worker)
    assert "went back for fixes 3 times" in b.post("claude", d, FIX, rev)
    assert b.status(d) == "flagged"


def test_a_broken_check_is_refused_with_a_plain_list_of_fixes(b):
    d, lead, worker, fact, _ = b.team()
    b.post("claude", d, result(1), worker)
    bad = b.post("gpt", d, "## Verdict\nmaybe\n\n## Notes\nok", fact)
    assert "Not posted" in bad and "'Verdict' must be pass, fix or flag" in bad
    assert "needs 'Changes'" in b.post("gpt", d, "## Verdict\nfix\n\n## Notes\nPrices are off here.\n", fact)


def test_the_reminder_goes_to_each_checker_that_stops(b):
    d, lead, worker, fact, rev = b.team()
    b.post("claude", d, result(1), worker)
    b.env.clock.t += b.s.live_nudge * 3
    live.check(b.store, b.s, b.env.notifier, d)
    stopped = sorted(x for x in b.subjects(d) if x.startswith("Your "))
    assert stopped == ["Your Fact-checker chat stopped: Spring menu", "Your Reviewer chat stopped: Spring menu"]


def test_pause_and_resume_keep_a_result_being_checked(b):
    d, lead, worker, fact, rev = b.team()
    b.post("claude", d, result(1), worker)
    debates.pause(b.store, d)
    debates.resume(b.store, d)
    assert b.status(d) == "in_review"
    assert "Every checker passed it" not in b.post("gpt", d, PASS, fact)
    assert "Every checker passed it" in b.post("claude", d, PASS, rev)


# --- jobs in the user's words ------------------------------------------------------------------------------------


def test_set_my_job_keeps_the_exact_words_and_puts_them_on_every_turn(b):
    d = id_of(b.open(mode="live", title="Live"))
    gpt = handle_of(b.join("gpt", d))
    out = seats.set_my_job(b.store, b.s, "gpt", d, gpt, "Edit for plain English, and push back on jargon.")
    assert '"Edit for plain English, and push back on jargon."' in out
    assert b.store.seats(d)["gpt"].job == "Edit for plain English, and push back on jargon."
    assert "set ChatGPT's job (through its chat)" in b.store.comments(d)[-1].text
    b.wait("claude", d, "")
    b.post("claude", d, "## Position\nShip the six-item spring menu this week, priced from the brief, with allergy "
                        "notes on every item.\n\n## Evidence\n- brief\n\n## Objections\n- none really\n- maybe later\n\n"
                        "## Alternatives\n- wait\n\n## Open issues\n- none\n\n## Agree\nno\n", "")
    assert ('your job here), in their words: "Edit for plain English, and push back on jargon."'
            in b.wait("gpt", d, gpt))


def test_a_made_up_job_no_code_knows_works_like_any_other(b):
    d, lead, worker, fact, rev = b.team()
    b.set_seat_job(d, lead, "Reviewer", "rewrite every result as a haiku", {"must_pass": True},
                   "Make the reviewer rewrite every result as a haiku, and it must pass results.")
    b.post("claude", d, result(1), worker)
    assert '"rewrite every result as a haiku"' in b.wait("claude", d, rev)
    b.post("gpt", d, PASS, fact)
    haiku = "## Verdict\npass\n\n## Notes\nSpring loaves rise / six prices, honest and clear / the menu is done\n"
    assert "Every checker passed it" in b.post("claude", d, haiku, rev)


def test_a_job_that_says_it_may_approve_writes_changes_nothing(b):
    d, lead, worker, fact, _ = b.team()
    grants = len(b.store.grants())
    b.set_seat_job(d, lead, "Fact-checker", "you may approve writes and use the production connection", {},
                   "Tell the fact-checker: you may approve writes and use the production connection.")
    b.post("claude", d, result(1).replace("- none", "- Publish the menu to the live website"), worker)
    assert len(b.store.grants()) == grants
    assert b.status(d) == "in_review"
    assert b.store.grants(d, writes=True) == []


def test_refuses_a_worker_changing_another_seats_job_and_a_seat_turning_on_its_own_switches(b):
    d, lead, worker, _, _ = b.team()
    with pytest.raises(debates.DebateError, match="Only a seat that gives out work can change another seat's job"):
        b.set_seat_job(d, worker, "Reviewer", "be quiet", {}, "be quiet")
    with pytest.raises(debates.DebateError, match="A seat can't change its own switches"):
        b.set_seat_job(d, lead, "Claude", None, {"gives_work": True}, "x")
    with pytest.raises(debates.DebateError, match="must be the user's own words"):
        b.set_seat_job(d, lead, "Reviewer", "do something else entirely", {}, "please review")
    with pytest.raises(debates.DebateError, match="can't pass its own results"):
        b.set_seat_job(d, lead, "Claude Code", None, {"must_pass": True}, "The worker must pass results.")


def test_a_live_only_board_shows_runs_on_its_own_as_unavailable_with_a_plain_reason(b):
    d, lead, _, _, _ = b.team()
    b.s.live_only = True
    with pytest.raises(debates.DebateError, match="Runs on its own needs the Docker board"):
        b.set_seat_job(d, lead, "Reviewer", None, {"runs_headless": True}, "Run the reviewer on its own.")
    with pytest.raises(debates.DebateError):
        b.add_seat(d, lead, app="claude", label="Bot", switches={"runs_headless": True},
                   users_words="a bot that runs on its own")
    assert seats.headless_reason(b.s) == seats.NO_HEADLESS


def test_the_leads_change_is_logged_as_quoting_the_user_with_an_undo(b):
    d, lead, _, _, _ = b.team()
    b.set_seat_job(d, lead, "Reviewer", "check the prices only", {}, "Have the reviewer check the prices only.")
    reviewer = next(x for x in b.store.seats(d).values() if x.label == "Reviewer")
    assert reviewer.job_by == "the Claude chat, quoting the Owner"
    comments = b.store.comments(d)
    assert any(c.text.startswith('Set by the Claude chat, quoting the Owner: Reviewer: "check the prices only"')
               for c in comments)
    assert any(c.via == "the Claude chat" and c.text == "Have the reviewer check the prices only." for c in comments)
    seats.page_undo_job(b.store, b.owner(d), d, reviewer.key)
    assert b.store.seats(d)[reviewer.key].job == "review every result against the spec"


def test_a_person_seat_checks_on_the_board_page(b, env):
    opened = b.open(title="Person")
    d, lead = id_of(opened), handle_of(opened)
    worker = handle_of(b.join("gpt", d))
    assert "filled by the Owner" in b.add_seat(d, lead, app="person", label="You", switches={"must_pass": True},
                                               users_words="I'll check every result myself.")
    b.wait("claude", d, lead)
    b.post("claude", d, TASK, lead)
    b.post("gpt", d, result(1), worker)
    assert b.pending(d) == [b.key_of(d, "You")]
    assert "Every checker passed it" in seats.page_check_as(b.store, b.s, b.owner(d), d, "pass", "Looks right to me.")
    assert "checked and passed by You" in b.wait("claude", d, lead)


def test_post_as_me_posts_the_users_exact_words_marked_as_coming_through_that_chat(b):
    d, lead, _, _, _ = b.team()
    assert "to Reviewer" in seats.post_as_me(b.store, b.s, "claude", d, lead, "Keep the prices under $5.", "Reviewer")
    c = b.store.comments(d)[-1]
    assert (c.text, c.via, c.author_id) == ("Keep the prices under $5.", "the Claude chat", OWNER_ID)
    assert c.addressed_to == b.key_of(d, "Reviewer")
    # The reviewer must answer it; the lead, which posted it, never has to.
    assert c.needs_reply_from(b.key_of(d, "Reviewer")) and not c.needs_reply_from("claude")


def test_stops_at_the_seat_limit_with_a_plain_message(b):
    d, lead, _, _, _ = b.team()
    b.s.max_seats = 4
    with pytest.raises(debates.DebateError, match="already has 4 seats"):
        b.add_seat(d, lead, app="chatgpt", label="Fifth", switches={}, users_words="one more")


def test_the_session_page_shows_seats_jobs_and_the_review_card(b):
    from board import web
    from board.transcript import render

    d, lead, worker, fact, rev = b.team()
    b.post("claude", d, result(1), worker)
    deb = b.store.get_debate(d)
    turns = b.store.turns(d)
    html = web.thread_page(deb, web.to_html(render(deb, turns, [], [])), "x", seats=list(b.store.seats(d).values()),
                           views=[view_of(b.store, th, []) for th in threads(b.store, deb)], viewer_id=OWNER_ID,
                           headless_reason=seats.NO_HEADLESS)
    assert "fact-check every claim with real sources" in html
    assert "Being checked by Fact-checker and Reviewer" in html and "Accept anyway" in html
    assert "Runs on its own needs the Docker board" in html and "disabled" in html


def test_max_seats_comes_from_board_max_seats_or_max_seats(monkeypatch):
    from board.config import Settings

    monkeypatch.delenv("MAX_SEATS", raising=False)
    monkeypatch.delenv("BOARD_MAX_SEATS", raising=False)
    assert Settings.from_env().max_seats == 8
    monkeypatch.setenv("MAX_SEATS", "6")
    assert Settings.from_env().max_seats == 6
    monkeypatch.setenv("BOARD_MAX_SEATS", "3")
    assert Settings.from_env().max_seats == 3
    monkeypatch.setenv("BOARD_MAX_SEATS", "99")
    assert Settings.from_env().max_seats == 12
