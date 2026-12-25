"""Seats the board runs on its own (the Docker board): a checker run by `claude -p` or `codex exec`, faked here by
tests/fakes/fake_cli.py, so no test spends subscription usage. Same safety setup as background debates: read-only
tools, web search, the turn timeout, usage-limit waits, every call logged."""

import asyncio
import re

import pytest

from board import debates, files, live, seats, tools
from board.runner import LIMIT_BACKOFF_START

BRIEF = {
    "summary": "A made-up bakery, Harbor Bakery, wants a one-page spring menu with prices and allergy notes, written for "
               "its website.",
    "goal": "A finished menu page the owner can paste into the website.",
    "decisions_so_far": ["none yet"],
    "open_questions": ["Which items and prices go on the spring menu?"],
    "constraints": ["No claims that can't be checked"],
}
TASK = ("## Task\nWrite the spring menu page: six items with prices and allergy notes, in plain English.\n\n"
        "## Acceptance criteria\n- six items, each priced\n")
RESULT = "## Result\nVersion 1: six items with prices and allergy notes, ready to paste.\n\n## Needs approval\n- none\n"
PNG = bytes([0x89, 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A]) + bytes(range(200))


def handle_of(text: str) -> str:
    return re.search(r"handle for d[0-9a-f]{8}: (h-[0-9a-f]+)", text).group(1)


def session(env, checker_app="claude", job="fact-check every claim with real sources"):
    """The lead (Claude) and the worker (ChatGPT) are chats; a fact-checker that runs on its own must pass results.
    Returns the session id, the lead's and worker's handles, and the checker's key. The result is posted."""
    s, store = env.settings, env.store
    opened = tools.open_debate(store, s, title="Spring menu", brief=BRIEF, documents=None, invite=None, focus="",
                               max_rounds=None, mode="tasks", client=None, caller_app="claude")
    d = re.search(r"Task session (d[0-9a-f]{8})", opened).group(1)
    lead = handle_of(opened)
    worker = handle_of(live.join(store, s, "gpt", d))
    said = seats.add_seat(store, s, "claude", d, lead, app=checker_app, label="Fact-checker", job=job,
                          switches={"must_pass": True, "runs_headless": True},
                          users_words=f"Bring in a fact-checker that runs on its own: {job}.")
    assert "which the board runs on its own" in said
    asyncio.run(live.wait_for_turn(store, s, "claude", d, wait=0, poll=0.01, handle=lead))
    live.post_turn(store, s, env.runner, "claude", d, TASK, handle=lead)
    files.page_share(store, d, "menu-photo.png", PNG, "", files.Limits.from_settings(s), "the Owner")
    files.page_share(store, d, "price-list.md", b"Croissant $3.50\nScone $3.00\n", "", files.Limits.from_settings(s),
                     "the Owner")
    assert "Fact-checker must pass it" in live.post_turn(store, s, env.runner, "gpt", d, RESULT, handle=worker)
    key = next(x.key for x in store.seats(d).values() if x.label == "Fact-checker")
    return d, lead, worker, key


def lead_turn(env, d, lead):
    return asyncio.run(live.wait_for_turn(env.store, env.settings, "claude", d, wait=0, poll=0.01, handle=lead))


def test_a_checker_that_runs_on_its_own_passes_the_result_and_the_lead_gets_it(env):
    d, lead, _, key = session(env)
    env.script(claude=[{"do": "check", "verdict": "pass"}])
    assert env.store.get_debate(d).status == "in_review"
    env.runner.tick()
    assert env.store.get_debate(d).status == "running"
    assert "checked and passed by Fact-checker" in lead_turn(env, d, lead)
    [call] = env.calls()
    # Its job is at the top of its turn, with the result, the brief, the files and the thread.
    ctx = call["context"]
    assert '"fact-check every claim with real sources"' in ctx and "posted version 1 of the result" in ctx
    assert "Croissant $3.50" in ctx and "files/menu-photo.png" in ctx and "Spring menu" in ctx
    from pathlib import Path

    assert (Path(call["cwd"]) / "files" / "menu-photo.png").read_bytes() == PNG  # Claude can read the image
    # The same tools as a background debate: web search and fetch, read-only, no write, no shell.
    args = call["args"]
    allowed = args[args.index("--allowedTools") + 1:]
    assert "WebSearch" in allowed and "WebFetch" in allowed
    assert not any(a.startswith(("Write", "Bash")) for a in allowed) and "Edit(./turn.md)" in allowed
    assert call["relay_token"] is None and not call["env_has_api_key"]
    turn = env.store.turns(d)[-1]
    assert (turn.kind, turn.author, turn.sections["Verdict"]) == ("check", key, "pass")
    assert turn.log_path and turn.tool_log  # every call is logged


def test_a_chatgpt_checker_runs_through_codex_with_live_web_search_and_no_shell(env):
    d, lead, _, _ = session(env, checker_app="chatgpt")
    env.script(codex=[{"do": "check", "verdict": "pass"}])
    env.runner.tick()
    [call] = env.calls()
    assert call["agent"] == "codex"
    joined = " ".join(call["args"])
    assert "web_search=live" in joined and "features.shell_tool=false" in joined and "read-only" in joined
    assert "menu-photo.png" in call["stdin"] and "Croissant $3.50" in call["stdin"]
    assert "files/menu-photo.png" not in call["stdin"]  # listed by name only: Codex can't open it
    assert "checked and passed by Fact-checker" in lead_turn(env, d, lead)


def test_a_broken_answer_is_retried_once(env):
    d, _, _, _ = session(env)
    env.script(claude=[{"do": "bad"}, {"do": "check", "verdict": "fix"}])
    env.runner.tick()
    calls = env.calls()
    assert len(calls) == 2 and "Your previous answer was rejected" in calls[1]["context"]
    assert env.store.get_debate(d).status == "running"  # the fix sent it back to the worker
    assert env.store.turns(d)[-1].sections["Verdict"] == "fix"


def test_three_failures_in_a_row_flag_the_result_for_the_user_never_pass_it(env):
    d, lead, _, key = session(env)
    env.script(claude=[{"do": "crash"}] * 3)
    for _ in range(3):
        env.runner.tick()
        env.clock.t += env.settings.failure_retry_delay + 1
    deb = env.store.get_debate(d)
    assert deb.status == "flagged"
    assert "Fact-checker, which runs on its own, failed 3 times in a row" in deb.wait_reason
    assert not any(t.kind == "check" for t in env.store.turns(d))  # never passed
    assert any(o["subject"] == "Look at this: Spring menu" for o in env.store.outbox(d))
    assert "result for task 1" not in lead_turn(env, d, lead)
    assert len(env.calls()) == 3


def test_a_usage_limit_waits_and_is_never_a_failure(env):
    d, lead, _, key = session(env)
    env.script(claude=[{"do": "limit"}, {"do": "check", "verdict": "pass"}])
    env.runner.tick()
    seat = env.store.seats(d)[key]
    assert env.store.get_debate(d).status == "in_review" and seat.failures == 0
    assert "usage limit" in seat.wait_reason
    assert "usage limit" in tools.get_status(env.store, env.settings, d)
    env.runner.tick()
    assert len(env.calls()) == 1  # it waits: no second try yet
    env.clock.t += LIMIT_BACKOFF_START + 120
    env.runner.tick()
    assert "checked and passed by Fact-checker" in lead_turn(env, d, lead)


def test_a_seat_that_runs_on_its_own_never_takes_a_join_and_gets_no_nudge(env):
    d, _, _, key = session(env)
    with pytest.raises(live.LiveError, match="the board itself"):
        live.join(env.store, env.settings, "claude", d, seat="Fact-checker")
    env.clock.t += env.settings.live_nudge * 5
    live.check(env.store, env.settings, env.notifier, d)
    assert not any("Fact-checker chat stopped" in o["subject"] for o in env.store.outbox(d))


def test_the_desktop_app_shows_runs_on_its_own_unavailable_and_nothing_breaks(env):
    env.settings.live_only = True
    opened = tools.open_debate(env.store, env.settings, title="Desktop", brief=BRIEF, documents=None, invite=None,
                               focus="", max_rounds=None, mode="tasks", client=None, caller_app="claude")
    d = re.search(r"Task session (d[0-9a-f]{8})", opened).group(1)
    lead = handle_of(opened)
    with pytest.raises(debates.DebateError) as e:
        seats.add_seat(env.store, env.settings, "claude", d, lead, app="claude", label="Fact-checker",
                       switches={"runs_headless": True}, users_words="Bring in a fact-checker that runs on its own.")
    assert str(e.value) == seats.NO_HEADLESS
    assert "Fact-checker" not in [x.label for x in env.store.seats(d).values()]
    # The same seat as a chat works.
    assert "join the board debate" in seats.add_seat(env.store, env.settings, "claude", d, lead, app="claude",
                                                     label="Fact-checker", switches={"must_pass": True},
                                                     users_words="Bring in a fact-checker.")
    assert env.runner.headless_due() == []


def test_in_a_live_debate_a_seat_that_runs_on_its_own_takes_its_turns_like_a_stand_in(env):
    from board import team
    from board.store import OWNER_ID

    opened = tools.open_debate(env.store, env.settings, title="Live", brief=BRIEF, documents=None, invite=None,
                               focus="", max_rounds=1, mode="live", client=None, caller_app="claude")
    d = re.search(r"Live debate (d[0-9a-f]{8})", opened).group(1)
    lead = handle_of(opened)
    a = team.debate_access(env.store, OWNER_ID, d)
    seats.page_set_seat(env.store, env.settings, a, d, "gpt", "push back on every cost", {"runs_headless": True})
    asyncio.run(live.wait_for_turn(env.store, env.settings, "claude", d, wait=0, poll=0.01, handle=lead))
    turn = ("## Position\nPick option B: it is cheaper and simpler to run for this team.\n\n## Evidence\n- Costs.\n\n"
            "## Objections\n- Setup takes a week.\n- Support costs extra.\n\n## Alternatives\n- A\n\n## Open issues\n\n"
            "## Agree\nyes\n")
    live.post_turn(env.store, env.settings, env.runner, "claude", d, turn, handle=lead)
    assert live.check(env.store, env.settings, env.notifier, d)
    env.script(codex=[{"do": "turn", "agree": True}])
    env.runner.step(d)
    [call] = env.calls()
    assert call["agent"] == "codex" and '"push back on every cost"' in call["stdin"]
    assert [t.author for t in env.store.turns(d)] == ["claude", "gpt"]


def test_two_seats_that_run_on_their_own_work_side_by_side_and_one_asks_a_question(env):
    s, store = env.settings, env.store
    opened = tools.open_debate(store, s, title="Spring menu", brief=BRIEF, documents=None, invite=None, focus="",
                               max_rounds=None, mode="tasks", client=None, caller_app="claude")
    d = re.search(r"Task session (d[0-9a-f]{8})", opened).group(1)
    lead = handle_of(opened)
    for app, label in (("claude", "Writer"), ("chatgpt", "Allergy desk")):
        seats.add_seat(store, s, "claude", d, lead, app=app, label=label, job="do your task",
                       switches={"runs_headless": True}, users_words=f"Bring in a {label} that runs on its own: do your task.")

    def post(text):
        return live.post_turn(store, s, env.runner, "claude", d, text, handle=lead)

    lead_turn(env, d, lead)
    tasks = [("Write the spring menu page with six priced items.", "Writer"),
             ("List the allergens of every item on the menu.", "Allergy desk")]
    said = post("\n".join(f"## Task\n{what}\n\n## Acceptance criteria\n- complete\n\n## For\n{who}\n\n## Waits for\n- none\n"
                          for what, who in tasks))
    assert "Task 1, for Writer: started." in said and "Task 2, for Allergy desk: started." in said
    assert len(env.runner.headless_due()) == 2
    env.script(claude=[{"do": "say", "text": "## Question\nShould the prices have cents?\n\n## Why it matters\nThe page "
                                             "layout depends on it.\n"}],
               codex=[{"do": "turn"}])
    env.runner.tick()
    by_app = {c["agent"]: c["context"] + c["stdin"] for c in env.calls()}
    assert "six priced items" in by_app["claude"] and "List the allergens" not in by_app["claude"].split("## Task")[-1]
    assert "List the allergens" in by_app["codex"]
    assert sorted(t.kind for t in store.turns(d) if t.kind in ("question", "result")) == ["question", "result"]
    assert env.runner.headless_due() == []  # one waits for an answer, the other for the lead
    assert "Should the prices have cents?" in lead_turn(env, d, lead)
    post("## Answers\ntask 1, question 1\n\n## Answer\nYes, with cents.\n\n## Source\nThe brief, summary.\n")
    env.script(claude=[{"do": "turn"}])
    env.runner.tick()
    assert "Yes, with cents." in env.calls()[-1]["context"]
    for _ in range(2):
        turn = lead_turn(env, d, lead)
        rev = re.search(r"## Reviewed\n(v\d+-[0-9a-f]+)", turn).group(1)
        post(f"## Reviewed\n{rev}\n\n## Verdict\naccept\n\n## Notes\nChecked against the criteria, one by one.\n")
    assert "## Tested" in lead_turn(env, d, lead)
