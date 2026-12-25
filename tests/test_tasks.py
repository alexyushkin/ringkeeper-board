"""Task mode: the lead chat assigns and reviews, the worker chat does the work; risky steps wait for the user."""

import asyncio

import pytest

from board import debates, live, tasks, tools, web
from board.threads import threads, view_of
from conftest import GOOD_BRIEF
from older import WORKS, change_settings

TASK = ("## Task\nBuild the review queue of garage firms with a verified email and a permit signal.\n\n"
        "## Context\nUse the Dec 6 lists.\n\n## Acceptance criteria\n- One row per firm\n- A CLEAR/HOLD reason\n\n"
        "## Limits\n- No outreach\n")


def result(approval="none"):
    return ("## Result\nBuilt the queue: 34 firms, 12 CLEAR and 22 HOLD, saved as a CSV in the project.\n\n"
            "## Evidence\n- Joined the permit table with the email list\n\n## Artifacts\n- queue.csv\n\n"
            f"## Blockers\n- none\n\n## Needs approval\n- {approval}\n")


def review(verdict="accept", notes="Meets the criteria: one row per firm, reasons given.", next_task=""):
    return f"## Verdict\n{verdict}\n\n## Notes\n{notes}\n\n{next_task}"


NEXT = ("## Task\nDraft first-touch emails for the 12 CLEAR firms, staged for review only.\n\n"
        "## Acceptance criteria\n- One draft per firm\n")


def start(env, max_tasks=None):
    tools.open_debate(env.store, env.settings, title="Garage queue", brief=GOOD_BRIEF, documents=None, invite=None,
                      focus="", max_rounds=max_tasks, mode="tasks", client=None, caller_app="gpt",
                      other_chat="Business project", notifier=env.notifier)
    d = env.store.list_debates()[0]
    live.join(env.store, env.settings, "claude", d.id)
    return d


def wait(env, app, d):
    return asyncio.run(live.wait_for_turn(env.store, env.settings, app, d.id, wait=0, poll=0.01))


def post(env, app, d, text):
    return live.post_turn(env.store, env.settings, env.runner, app, d.id, text)


def test_lead_assigns_worker_reports_lead_reviews_and_assigns_the_next_task(env):
    d = start(env)
    assert d.mode == "tasks" and d.settings.max_rounds == 5  # five tasks by default
    assert "You lead this collaboration. Write task 1 of at most 5" in wait(env, "gpt", d)
    assert "Posted" in post(env, "gpt", d, TASK)
    work = wait(env, "claude", d)
    assert "Task 1 from the ChatGPT chat" in work and "review queue" in work and "Needs approval" in work
    post(env, "claude", d, result())
    check = wait(env, "gpt", d)
    assert "result for task 1" in check and "34 firms" in check and "4 more task(s) allowed" in check
    post(env, "gpt", d, review(next_task=NEXT))
    assert "Task 2 from the ChatGPT chat" in wait(env, "claude", d) and "first-touch emails" in wait(env, "claude", d)
    post(env, "claude", d, result())
    last = post(env, "gpt", d, review())  # accept without a next task: the round is finished, and the lead tests it
    assert "Every task of round 1 is finished" in last and "test the real product yourself" in wait(env, "gpt", d)
    done = post(env, "gpt", d, WORKS)
    assert "collaboration is finished" in done and "2 task(s) assigned, 2 accepted" in done
    assert env.store.get_debate(d.id).status == "done"
    assert env.notifier.sent[-1][0] == "Tasks done: Garage queue"
    assert "collaboration is over" in wait(env, "claude", d)
    assert "2 task(s) assigned" in tools.get_conclusion(env.store, env.settings, d.id)
    assert env.calls() == []  # no fresh copies in task mode


def test_the_lead_reviews_first_then_only_accepted_risky_steps_go_to_the_user(env):
    d = start(env)
    post(env, "gpt", d, TASK)
    out = post(env, "claude", d, result(approval="Send the 12 drafts through WarmySender"))
    assert "The lead reviews it first" in out and env.store.get_debate(d.id).status == "running"
    check = wait(env, "gpt", d)
    assert "34 firms" in check and "If you accept, the board asks the user" in check
    out = post(env, "gpt", d, review(notes="Drafts meet the criteria; sending is the user's call."))
    assert "the board asked the user" in out
    e = env.store.get_debate(d.id)
    assert e.status == "waiting_approval" and "Waiting for your approval: Send the 12 drafts" in e.wait_reason
    subject, body = env.notifier.sent[-1]
    assert subject == "Approval needed: Garage queue" and body.startswith("Status: waiting for approval")
    assert "Send" not in body.split("\n\n")[0]  # the steps themselves stay on the board page
    assert "sending is the user's call" not in body  # nor the lead's review
    assert "approves or declines on the board page" in wait(env, "gpt", d)  # keeps waiting, doesn't stop
    assert "Nothing was posted" in post(env, "claude", d, result())
    page = web.thread_page(e, "", "", 4, views=[view_of(env.store, th, []) for th in threads(env.store, e)])
    assert "Your approval is needed" in page and "Send the 12 drafts" in page and "/approve" in page
    assert "reviewed the result and accepted it: Drafts meet the criteria" in page
    report = page[:page.index("Approve</button>")]  # the whole report sits above the Approve button
    assert "What it did and what it will change" in report and "34 firms" in report
    tasks.decide(env.store, d.id, approve=True, note="Only the first 5.")
    assert env.store.get_debate(d.id).status == "running"
    go = wait(env, "claude", d)
    assert "the user APPROVED these actions" in go and "Only the first 5." in go
    post(env, "claude", d, result())
    assert "result for task 1" in wait(env, "gpt", d)
    with pytest.raises(debates.DebateError, match="Nothing in this session"):
        tasks.decide(env.store, d.id, approve=True)


def test_a_send_back_never_reaches_the_user(env):
    d = start(env)
    post(env, "gpt", d, TASK)
    post(env, "claude", d, result(approval="Spend $3 on validation"))
    post(env, "gpt", d, review("revise", "Don't plan any spend yet; drop that step."))
    assert env.store.get_debate(d.id).status == "running" and "Approval needed" not in env.notifier.sent[-1][0]
    assert "Change exactly this" in wait(env, "claude", d)


def test_a_declined_step_goes_back_to_the_lead_who_decides_next(env):
    d = start(env)
    post(env, "gpt", d, TASK)
    post(env, "claude", d, result(approval="Spend $3 on validation"))
    post(env, "gpt", d, review())
    tasks.decide(env.store, d.id, approve=False)
    nxt = wait(env, "gpt", d)
    assert "The user DECLINED the actions you accepted" in nxt and "Spend $3" in nxt
    post(env, "gpt", d, review(next_task=NEXT))
    assert "Task 2 from the ChatGPT chat" in wait(env, "claude", d)


def test_a_task_can_be_sent_back_twice_then_must_be_accepted_or_stopped(env):
    d = start(env)
    post(env, "gpt", d, TASK)
    for _ in range(2):
        post(env, "claude", d, result())
        assert "Posted" in post(env, "gpt", d, review("revise", "Add the permit count column to every row."))
        assert "Change exactly this" in wait(env, "claude", d)
    post(env, "claude", d, result())
    assert "already sent back 2 times" in post(env, "gpt", d, review("revise", "Still not right, change it."))
    assert "collaboration is finished" in post(env, "gpt", d, review("stop", "Good enough for now."))


def test_the_task_limit_ends_a_session_from_before_rounds(env):
    d = start(env, max_tasks=1)
    with env.store.tx() as c:
        change_settings(c, rounds=None)
    post(env, "gpt", d, TASK)
    post(env, "claude", d, result())
    assert "collaboration is finished" in post(env, "gpt", d, review(next_task=NEXT))


def test_formats_are_checked(env):
    d = start(env)
    assert post(env, "gpt", d, "## Task\nDo stuff\n").startswith("Not posted")
    post(env, "gpt", d, TASK)
    assert "'Needs approval' section is missing" in post(env, "claude", d, "## Result\nDid the whole thing as asked.\n")


def test_none_with_an_explanation_asks_for_nothing(env):
    d = start(env)
    post(env, "gpt", d, TASK)
    post(env, "claude", d, result(approval="none (drafts only; sending is left for later, as you asked)"))
    assert env.store.turns(d.id)[-1].open_issues == []
    assert "Every task of round 1 is finished" in post(env, "gpt", d, review())  # accept goes straight through
    assert "Approval needed" not in env.notifier.sent[-1][0]


def test_no_stand_in_in_task_mode_only_a_reminder(env):
    d = start(env)
    post(env, "gpt", d, TASK)
    env.clock.t += env.settings.live_wait + 60
    assert live.check(env.store, env.settings, env.notifier, d.id) is False
    assert not env.store.seats(d.id)["claude"].stand_in
    assert env.notifier.sent[-1][0] == "Your Claude chat stopped: Garage queue"
