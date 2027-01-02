"""Posting in a task session where each task has its own line of work: which step a post is for, what it says, and what
happens next. Also the user's buttons that go with it: answering a question, and the rounds.

The rules are in several.py, questions.py and rounds.py, the lines of work in threads.py, what the seats read in
tasks.py. Sessions from before tasks had their own lines post through tasks.post, as before.

The cloud board does the same in cloud/src/core.ts. Change both together."""

from __future__ import annotations

from dataclasses import dataclass, replace

from board import approvals, tasks
from board.comments import after_turn, check_replies, visible_to
from board.config import Settings
from board.engine import Step, pending_checkers, result_version, revisions, waiting_for_approval
from board.models import USER_KEY, Debate, Seat, Turn, partner_of
from board.notify import queue_webhook, status_text
from board.publish import NEEDS_ONE, NEEDS_REPORT, approve_in, published_in
from board.questions import (ANSWER_MAX, MAX_QUESTIONS, answered_in, is_answer, is_question, parse_answer,
                             parse_question)
from board.revision import revision_hash, revision_id, short_rev
from board.rounds import ROUNDS_MOST, Phase, can_test, is_test, last_test, parse_test, round_of, things
from board.several import (PLAN_SECTIONS, Plan, PlanFor, Task, failed_waits, is_open, is_plan, parse_lead_review,
                           parse_plan, reviewed_in, stuck, task_list)
from board.store import OWNER_ID, Store
from board.tasks import MAX_REVISIONS
from board.team import Access, NotFound, TeamError, may_send_on
from board.threads import (MAX_TASKS_CAP, Open, Thread, end_task, is_last_round, most_in, move, open_in, phase_in,
                           round_now, sync, tasks_in, threads, work_seats)
from board.transitions import ENDED, BoardError
from board.turnfmt import FormatError, Parsed, parse_result, split_sections


def plan_for(store: Store, d: Debate, usual: str, c=None) -> PlanFor:
    """What a post may give out, for reading it."""
    seats, every = work_seats(store, d, c), store.tasks_of(d.id, c=c)
    # While a round is being tested, what the post gives out belongs to the next one.
    at = phase_in(store, d, every, c=c)
    round_ = at.round + 1 if at is not None and at.step != "work" else round_of(every)
    if seats and not any(x.key == usual for x in seats):
        usual = seats[0].key
    return PlanFor(all=every, seats=[(x.key, x.label) for x in seats], usual=usual, most=most_in(d, every, round_),
                   per_round=bool(d.settings.rounds) and len(every) < MAX_TASKS_CAP)


# --- which step a post is for -------------------------------------------------------------------------------------


def step_for(store: Store, d: Debate, me: str, turns: list[Turn], content: str, handed: str, c=None) -> Open | str:
    """The step a post is for: the one the seat was handed, or that its review names. A seat that was handed something
    which has moved on since posts nothing: its answer would land on other work. A string says why nothing is posted."""
    every = threads(store, d, turns, c)
    mine = [x for x in open_in(store, d, turns, every, c) if x.st.author == me]
    lead = me == d.origin
    not_yours = (f"It isn't this chat's turn in debate {d.id}, so nothing was posted. Call wait_for_turn and post when it "
                 "says it is your turn.")
    if lead and is_answer(content):
        asked = [x for x in mine if x.st.kind == "answer"]
        said = answered_in(content)
        if said:
            hit = next((x for x in asked if (x.st.round, x.th.ask.n) == said), None)
        elif handed.startswith("answer-"):
            hit = next((x for x in asked if x.id == handed), None)
        else:
            hit = asked[0] if len(asked) == 1 else None
        if hit is not None:
            return hit
        if said or handed.startswith("answer-") or not asked:
            return ("Nothing was posted: that question doesn't wait for you now. It was answered already, passed to the "
                    "user, or its task ended. Call wait_for_turn to get what waits for you.")
        return ('Nothing was posted: more than one question waits, so keep the "Answers" line of the one you mean. Call '
                "wait_for_turn to get it.")
    test = next((x for x in mine if x.st.kind == "test"), None)
    if test is not None:
        return test
    still = any(is_open(t) for t in tasks_in(every))
    if lead and d.status == "flagged" and not still:
        return "Nothing was posted. " + tasks.approval_wait_text(store, d, c)
    if lead and is_test(content):
        return ("Nothing was posted: no round waits for your test now. Call wait_for_turn to get what waits for you.")
    reviews = [x for x in mine if x.st.kind == "review"]
    if lead and not reviews and is_plan(content):
        # The lead may give out or drop tasks while the others work. The same post sent twice counts once.
        before = next((t for t in reversed(turns) if t.author == me), None)
        plan = next((x for x in mine if x.st.kind == "task"), None)
        if plan is not None:
            return plan
        if not still or (before is not None and before.content == content.strip()):
            return not_yours
        return Open(Step("task", me, len(tasks_in(every)) + 1, "lead"), Thread(d, turns), "")
    named = reviewed_in(content) if lead else ""
    if named and reviews:
        hit = next((x for x in reviews if x.th.revision == named), None)
        return hit or (f"Nothing was posted: {named} isn't a version that waits for your review now. Call wait_for_turn to "
                       'get the one that does, and keep its "Reviewed" line as it is.')
    hit = next((x for x in mine if x.id == handed), None)
    if hit is not None:
        return hit
    if handed and mine:
        return ("Nothing was posted: what you were working on has moved on since you got it. Call wait_for_turn to get what "
                "waits for you now.")
    if mine:
        return mine[0]
    if d.status in ("waiting_approval", "flagged"):
        return "Nothing was posted. " + tasks.approval_wait_text(store, d, c)
    return not_yours


# --- what a post says -----------------------------------------------------------------------------------------------


@dataclass
class Said:
    st: Step
    parsed: Parsed
    plan: Plan
    over_limit: bool = False


def read_post(store: Store, d: Debate, me: str, step: Open, content: str, c=None) -> Said:
    """Reads a post for its step, or FormatError with the plain list of fixes."""
    st, th = step.st, step.th
    out = Said(st, Parsed({}), Plan())
    if st.kind == "task":
        out.plan = parse_plan(content, plan_for(store, d, partner_of(d), c))
        if not (out.plan.tasks or out.plan.drop or out.plan.start):
            raise FormatError(["the section 'Task' is missing: say exactly what to do"])
        out.parsed = Parsed(sections=split_sections(content, PLAN_SECTIONS))
    elif st.kind == "review":
        f = plan_for(store, d, th.task.seat, c)
        # One task after another up to the limit: giving out one more than allowed ends the session there, as it always
        # did in a session without rounds.
        over = not d.settings.rounds and len(f.all) >= f.most and sum(is_open(t) for t in f.all) == 1
        out.parsed, out.plan = parse_lead_review(content, replace(f, most=len(f.all) + 1) if over else f)
        out.over_limit = over and bool(out.plan.tasks)
        if out.parsed.verdict == "revise" and revisions(th.turns) >= MAX_REVISIONS:
            raise FormatError([f"this task was already sent back {MAX_REVISIONS} times; accept it or stop"])
        if (out.parsed.verdict == "accept" and approve_in(content) is None
                and approvals.who_decides(store, th, c) == "lead"):
            raise FormatError([NEEDS_ONE])
    elif st.kind == "test":
        f = plan_for(store, d, partner_of(d), c)
        out.parsed, out.plan = parse_test(content, f, is_last_round(d, f.all))
    elif st.kind == "answer":
        kind, out.parsed = parse_answer(content, may_choose=approvals.lead_publishes(d))
        out.st = replace(st, kind=kind)
    elif is_question(content):
        if len(th.asks) >= MAX_QUESTIONS:
            raise FormatError([f"this task has asked the {MAX_QUESTIONS} questions it may ask. Post the result with what you "
                               "know, and list what is still unclear under Blockers"])
        out.parsed = parse_question(content)
        out.st = replace(st, kind="question")
    else:
        out.parsed = parse_result(content)
        if d.project_id is not None:
            from board.project_board import actions
            from board.projects import check_asks

            asks, problems = check_asks(out.parsed.open_issues, actions(store, d.project_id, c))
            if problems:
                raise FormatError(problems)
            out.parsed.open_issues = asks
        if published_in(content) is None and approvals.to_publish(store, th, c):
            raise FormatError([NEEDS_REPORT])
    # A question is no answer to the team: their messages come again with the task, and need their reply in the result.
    if out.st.kind != "question":
        shown = [x for x in visible_to(d, me, store.comments(d.id, c=c)) if x.shown.get(me) is not None]
        missing = check_replies(content, [x for x in shown if x.needs_reply_from(me)])
        if missing:
            raise FormatError(missing)
    return out


# --- posting -------------------------------------------------------------------------------------------------------


def post_task(store: Store, s: Settings, debate_id: str, seat: Seat, content: str, handed: str, *,
              started: float | None = None, tool_log=None, log_path: str | None = None) -> str:
    """Takes one post of a seat that leads or does work. `handed`: the step it was given. Everything happens in one
    transaction, so two posts at the same moment can't both land on one step."""
    try:
        with store.tx() as c:
            return _post(store, s, store.get_debate(debate_id, c=c), seat, content, handed, started, tool_log, log_path, c)
    except FormatError as e:
        return ("Not posted: the turn doesn't follow the required format.\n" + "\n".join(f"- {p}" for p in e.problems)
                + "\n\nFix these and call post_turn again with the whole text.")


def _post(store: Store, s: Settings, d: Debate, seat: Seat, content: str, handed: str, started: float | None, tool_log,
          log_path: str | None, c) -> str:
    me, now, turns = seat.key, store.clock(), store.turns(d.id, c=c)
    if d.status in ENDED or d.status == "paused":
        from board.transitions import STATUS_WORDS

        return f"Nothing was posted: this task session is {STATUS_WORDS.get(d.status, d.status).lower()}."
    step = step_for(store, d, me, turns, content, handed, c)
    if isinstance(step, str):
        return step
    said = read_post(store, d, me, step, content, c)
    st, th, parsed = said.st, step.th, said.parsed
    if d.status == "open":
        store.transition(d.id, "start_turn", c=c)
    files, revision, goes_live = [], "", []
    # Read before the post is stored: whether the lead may approve is about the result as it is now.
    decides = approvals.who_decides(store, th, c) if st.kind == "review" and parsed.verdict == "accept" else ""
    if st.kind == "result":
        goes_live = approvals.to_publish(store, th, c)
        files = tasks.result_files(store, d.id, me, content, th.turns, c)
        # The task's number is part of what is hashed, so two tasks never share a version id.
        text = content.strip() + (f"\n[task {st.round}]" if st.round > 1 else "")
        revision = revision_id(result_version(th.turns) + 1, revision_hash(text, files))
    turn = store.add_turn(Turn(
        debate_id=d.id, round=st.round, author=me, role=st.role, kind=st.kind, content=content.strip(),
        open_issues=parsed.open_issues, sections=parsed.sections | ({"Verdict": parsed.verdict} if parsed.verdict else {}),
        tool_log=list(tool_log or []), log_path=log_path, started_at=started or seat.last_seen or now, finished_at=now,
        seat_id=seat.id, name=d.name(me), revision=revision, files=files, task_id=th.task.id if th.task else None), c=c)
    store.set_handed_step(d.id, me, "", c=c)
    if st.kind == "question":
        sync(store, d.id, c)
        return (f"Posted. {d.name(d.origin)} answers it or passes it to the user, and this task goes on from there. Call "
                "wait_for_turn again.")
    shown = [x for x in visible_to(d, me, store.comments(d.id, c=c)) if x.shown.get(me) is not None]
    read, answered = after_turn(d, me, shown, content)
    store.mark_comments_read(d.id, me, turn.id, read, answered, c=c)
    d = store.get_debate(d.id, c=c)
    after = (next(x for x in threads(store, d, c=c) if x.task.id == th.task.id) if th.task is not None else None)
    if st.kind == "result":
        if d.project_id is not None:
            from board.project_board import hands_used

            hands_used(store, after, c)
        if goes_live:
            _published(store, s, after, goes_live, bool(published_in(content)), turn.id, c)
        return _after_result(store, after, parsed, c)
    if st.kind == "answer":
        return f"Posted. {d.name(th.task.seat)} goes on with task {st.round}. Now call wait_for_turn again."
    if st.kind == "passed":
        move(store, after, "ask_user", c, f"{d.name(th.task.seat)} has a question for you.")
        store.enqueue(d.id, f"question:{d.id}:{turn.id}", f"Question for you: {d.title}",
                      status_text(f"task {st.round} waits for your answer", "Answer it on the board page."),
                      link=f"{s.public_url}/d/{d.id}", urgent=True, c=c)
        return (f"Posted. The board asked the user, who answers on the board page. Only task {st.round} waits for that. Now "
                "call wait_for_turn again.")
    return _after_lead(store, s, d, after, parsed, Plan() if said.over_limit else said.plan, turn.id, said.over_limit, c,
                       decides == "lead" and bool(approve_in(content)))


def _published(store: Store, s: Settings, th: Thread, grants: list, ok: bool, turn_id: int, c) -> None:
    """The worker reported on a publish the lead had approved. One that didn't work is the user's to know about, and the
    next publish waits for them."""
    approvals.published(store, grants, ok, c)
    if not ok:
        store.enqueue(th.d.id, f"publish_failed:{th.d.id}:{turn_id}", f"Publishing didn't work: {th.d.title}",
                      status_text("the lead approved it and it didn't go live", "The next publish waits for your approval."),
                      link=f"{s.public_url}/d/{th.d.id}", urgent=True, c=c)


def _after_result(store: Store, th: Thread, parsed: Parsed, c) -> str:
    waiting = pending_checkers(replace(th.d, status="in_review"), th.turns)
    if waiting:
        move(store, th, "to_review", c)
        return (f"Posted. {' and '.join(th.d.name(k) for k in waiting)} must pass it before the lead sees it. Call "
                "wait_for_turn again.")
    if parsed.open_issues:
        return ("Posted. The lead reviews it first; the user is asked only about actions the lead accepts. Call "
                "wait_for_turn again.")
    return "Posted. Now call wait_for_turn again."


def _went_well(store: Store, th: Thread, c) -> bool:
    """Whether everything the user was last asked about for this task was approved and, where the board can tell, went
    well."""
    from board.project_board import action_grants

    asked = next((t for t in reversed(th.turns) if t.kind == "result" and t.open_issues), None)
    if asked is None:
        return True
    source = f"turn:{asked.id}"
    actions = action_grants(store, "debate_id = ? AND source = ?", (th.d.id, source), c)
    if actions:
        return all(g.state == "granted" and g.outcome == "ok" for g in actions)
    steps = [g for g in store.grants(th.d.id, c=c) if g.source == source]
    return bool(steps) and all(g.state == "granted" and g.outcome != "failed" for g in steps)


def _after_lead(store: Store, s: Settings, d: Debate, th: Thread | None, parsed: Parsed, plan: Plan, turn_id: int,
                over_limit: bool, c, approves: bool = False) -> str:
    """After the lead's post: the reviewed task ends or waits for the user, tasks are given out and dropped, and the
    session ends once no task is left. `approves`: the lead approved publishing, and the user lets it."""
    from board.project_board import end_unused

    said: list[str] = []
    asked, verdict, unsaid = False, parsed.verdict, None
    # Before anything ends below: a task given out while its round still goes on belongs to that round.
    before = store.tasks_of(d.id, c=c)
    round_ = round_now(store, d, before, c) if plan.tasks else 1
    starts = round_ > 1 and not any(t.round == round_ for t in before)
    if th is not None and verdict == "accept":
        pending = waiting_for_approval(replace(th.d, status="running"), th.turns)
        if pending is not None and approves:
            # Nothing waits: the task stays where it is, and its worker publishes next.
            approvals.approve_as_lead(store, th, pending, c)
            store.enqueue(d.id, f"lead_approved:{d.id}:{turn_id}", f"Approved without you: {d.title}",
                          status_text("the lead approved publishing", "Nothing to do. See it on the board page."),
                          link=f"{s.public_url}/d/{d.id}", c=c)
            said.append(f"You approved publishing {short_rev(pending.revision)}, so {d.name(pending.author)} publishes it now "
                        "and reports back.")
        elif pending is not None:
            asked = True
            approvals.ask_for_steps(store, d.id, pending, c)
            move(store, th, "needs_approval", c, approvals.wait_reason_for(store, th, c))
            key = f"approval:{d.id}:{turn_id}"
            store.enqueue(d.id, key, f"Approval needed: {d.title}",
                          status_text(f"waiting for approval of {len(pending.open_issues)} step(s)",
                                      "Approve or decline on the board page."),
                          link=f"{s.public_url}/d/{d.id}", urgent=True, c=c)
            from board.team import notify_approval

            notify_approval(store, s.public_url, d, key, c)
            said.append("You accepted a result that lists actions needing the user's approval, so the board asked the user.")
        else:
            end_task(store, th, "accepted" if _went_well(store, th, c) else "not_done", c)
    elif th is not None and verdict == "stop":
        end_task(store, th, "stopped", c)
        unsaid = th if approvals.lead_publishes(d) else None
    for n in plan.drop:
        gone = next(x for x in threads(store, d, c=c) if x.task.n == n)
        for t in gone.turns:
            if t.id:
                end_unused(store, "debate_id = ? AND source = ?", (d.id, f"turn:{t.id}"), f"The lead dropped task {n}", c)
        end_task(store, gone, "dropped", c)
    for n in plan.start:
        every = store.tasks_of(d.id, c=c)
        t = next(x for x in every if x.n == n)
        off = {x.n for x in failed_waits(t, every)}
        # It still builds on them, so what they left is shown with it; it only stops waiting (see builds_on).
        store.update_task(t.id, c=c, waits=[-x if x in off else x for x in t.waits])
    for t in plan.tasks:
        store.add_task(d.id, t.n, round_, t.seat, t.waits, t.text, turn_id, c=c)
    sync(store, d.id, c)
    d = store.get_debate(d.id, c=c)
    every = threads(store, d, c=c)
    now = tasks_in(every)
    still = [t for t in now if is_open(t)]
    if not still and d.settings.rounds and can_test(now):
        return _after_round(store, s, d, now, turn_id, c)
    if not still:
        return _end_tasks(store, s, d, "task_limit" if over_limit else
                          "stopped" if verdict == "stop" or not can_test(now) else "accepted", turn_id, c)
    if unsaid is not None:
        # Without the user's approvals nobody else would notice that the two didn't agree.
        store.enqueue(d.id, f"stopped:{d.id}:{turn_id}", f"A task was stopped: {d.title}",
                      status_text(f"the lead stopped task {unsaid.task.n}", "See why on the board page."),
                      link=f"{s.public_url}/d/{d.id}", urgent=True, c=c)
    if starts:
        said.append(f"Round {round_} starts.")
    if len(still) > 1 or len(work_seats(store, d, c)) > 1:
        if plan.drop:
            said.append(f"Dropped {task_list(plan.drop)}.")
        new = {t.n for t in plan.tasks} | set(plan.start)
        said += [f"Task {x.task.n}, for {d.name(x.task.seat)}: "
                 f"{tasks.task_words(store, x, now) if x.task.state == 'open' else 'started'}."
                 for x in every if x.task.n in new]
        said += [f"Task {t.n} won't start by itself, because {task_list(failed_waits(t, now))} ended without finishing: the "
                 "next wait_for_turn asks you what to do." for t in stuck(now)]
    return " ".join(["Posted.", *said, "Call wait_for_turn again; it continues once they approve or decline."
                     if asked and len(still) == 1 else "Now call wait_for_turn again."])


def _after_round(store: Store, s: Settings, d: Debate, every: list[Task], turn_id: int, c) -> str:
    """No task is left: the lead tests the round, or it just did and nothing failed, or the user decides what comes
    next."""
    at = phase_in(store, d, every, c=c)
    if at.step == "test":
        return (f"Posted. Every task of round {at.round} is finished. Now call wait_for_turn again: next you test the real "
                "product.")
    if at.step == "passed":
        return _end_tasks(store, s, d, "accepted", turn_id, c)
    failed = last_test(store.turns(d.id, c=c)).failed
    store.enqueue(d.id, f"rounds:{d.id}:{turn_id}", f"One more round? {d.title}",
                  status_text(f"round {at.round} is done and some of it still fails",
                              "Choose one more round or finish on the board page."),
                  link=f"{s.public_url}/d/{d.id}", urgent=True, c=c)
    return (f"Posted. Round {at.round} was the last one allowed and {things(len(failed))} failed, so the board asked the "
            "user: one more round, or finish. Now call wait_for_turn again.")


def _end_tasks(store: Store, s: Settings, d: Debate, outcome: str, turn_id: int, c) -> str:
    """The session is over: mark it and tell the user."""
    from board.team import notify_done

    store.transition(d.id, "tasks_ended", c=c, outcome=outcome, wait_reason="")
    turns = store.turns(d.id, c=c)
    test = last_test(turns)
    passed = ("the lead accepted the last result" if not d.settings.rounds else "nothing failed in the last test"
              + (", but some of it wasn't tested" if test is not None and test.not_tested else ""))
    words = {"accepted": passed, "not_passed": "you chose to finish", "stopped": "the lead stopped",
             "task_limit": "it reached the task limit"}.get(outcome, "it ended")
    key, link = f"tasks_done:{d.id}:{turn_id}", f"{s.public_url}/d/{d.id}"
    body = status_text(f"done, {words}", "The results are on the board page.")
    store.enqueue(d.id, key, f"Tasks done: {d.title}", body, link=link, result_id=f"outcome:{turn_id}", c=c)
    queue_webhook(store, s, d, key, f"Tasks done: {d.title}", body, link, c)
    notify_done(store, s.public_url, d, key, c)
    return ("Posted. The collaboration is finished.\n\n"
            + tasks.session_summary(store, store.get_debate(d.id, c=c), turns, c))


# --- the user's answer, on the board page -----------------------------------------------------------------------------


def page_answer(a: Access, debate_id: str, task: int, n: int, text: str) -> None:
    """The user's answer to a question, whether the lead passed it on or still has it. It is information for the seat
    that asked and nothing more: approvals have their own buttons. Who may answer is who may direct that seat."""
    st = a.store
    who = st.owner_name() if a.user_id == OWNER_ID else st.display_name(a.user_id)
    with st.tx() as c:
        d = st.get_debate(debate_id, c=c)
        th = next((x for x in threads(st, d, c=c) if x.task is not None and x.task.n == task), None) if d else None
        ask = next((x for x in th.asks if x.n == n), None) if th else None
        if ask is None:
            raise NotFound("There is no such question.")
        seat = st.seats(d.id, c=c)[th.task.seat]
        if not may_send_on(a, seat):
            raise TeamError(f"Only the Owner, or an Approver who can direct {seat.label}, can answer its questions.")
        if d.status in ENDED or not is_open(th.task):
            raise BoardError("This task has ended, so an answer would not be read.")
        if ask.answer is not None:
            raise BoardError("This question was already answered. See the answer below.")
        words = (text or "").strip()
        if not words:
            raise BoardError("The answer is empty.")
        if len(words) > ANSWER_MAX:
            raise BoardError(f"The answer is too long: keep it under {ANSWER_MAX} characters.")
        now = st.clock()
        st.add_turn(Turn(debate_id=d.id, round=task, author=USER_KEY, role="user", kind="answer",
                         content=f"## Answer\n{words}", sections={"Answer": words, "By": who[0].upper() + who[1:]},
                         started_at=now, finished_at=now, task_id=th.task.id), c=c)
        if ask.passed is not None:
            move(st, th, "user_answered", c)
        else:
            sync(st, d.id, c)


# --- rounds, on the board page: only the Owner decides on them ----------------------------------------------------------


def _rounds_of(a: Access, debate_id: str, c) -> tuple[Debate, list[Task], Phase]:
    if a.user_id != OWNER_ID:
        raise TeamError("Only the Owner decides on rounds.")
    d = a.store.get_debate(debate_id, c=c)
    if d is None:
        raise NotFound("There is no such debate.")
    if d.status in ENDED:
        raise BoardError("This session has ended.")
    every = a.store.tasks_of(d.id, c=c)
    at = phase_in(a.store, d, every, c=c)
    if at is None:
        raise BoardError("This session was opened before rounds. It ends with its last task.")
    return d, every, at


def _set_rounds(st: Store, d: Debate, rounds: int, note: str, c) -> None:
    owner = st.owner_name(c=c)
    st.update_debate(d.id, c=c, settings=replace(d.settings, rounds=rounds))
    st.add_comment(d.id, f"{owner[0].upper()}{owner[1:]} {note}", c=c)
    sync(st, d.id, c)


def page_set_rounds(a: Access, debate_id: str, rounds: int) -> None:
    """The user changes the most rounds of this session."""
    with a.store.tx() as c:
        d, _, at = _rounds_of(a, debate_id, c)
        if not 1 <= rounds <= ROUNDS_MOST:
            raise BoardError(f"Pick a number of rounds from 1 to {ROUNDS_MOST}.")
        if rounds < at.round:
            raise BoardError(f"Round {at.round} is already going, so pick at least {at.round}.")
        if rounds != d.settings.rounds:
            _set_rounds(a.store, d, rounds, f"set the most rounds to {rounds}.", c)


def page_lead_publishes(a: Access, debate_id: str, on: bool) -> None:
    """The user lets the lead approve publishing in this session, or wants to be asked again. What already waits for the
    user still does, and a publish the lead approved before stays approved: the worker may be at it."""
    if a.user_id != OWNER_ID:
        raise TeamError("Only the Owner decides who approves publishing.")
    st = a.store
    with st.tx() as c:
        d = st.get_debate(debate_id, c=c)
        if d is None:
            raise NotFound("There is no such debate.")
        if d.status in ENDED:
            raise BoardError("This session has ended.")
        if d.mode != "tasks" or not d.settings.per_task:
            raise BoardError("This works in task sessions opened with a newer version of the board. Open a new one to use it.")
        if d.project_id is not None:
            raise BoardError("In a project its three lists decide what goes ahead by itself. Change them on the project's page.")
        if on == bool(d.settings.lead_publishes):
            return
        st.update_debate(d.id, c=c, settings=replace(d.settings, lead_publishes=on or None))
        owner = st.owner_name(c=c)
        st.add_comment(d.id, f"{owner[0].upper()}{owner[1:]} " + (
            "turned on \"Decide without me\": the lead approves publishing in this session." if on else
            "turned off \"Decide without me\": publishing waits for the user again."), c=c)


def page_decide_round(s: Settings, a: Access, debate_id: str, more: bool, round_: int) -> None:
    """The user's choice after the last round. `round_`: the one the button was pressed on, so an old page decides
    nothing."""
    st = a.store
    with st.tx() as c:
        d, every, at = _rounds_of(a, debate_id, c)
        if d.status == "paused":
            raise BoardError("This session is paused. Press Resume first, then choose.")
        if at.step != "ask" or at.round != round_:
            raise BoardError("This was already decided. Reload the page to see where the session stands.")
        if more:
            if round_ >= ROUNDS_MOST or len(every) >= MAX_TASKS_CAP:
                raise BoardError(f"This session has had all it can: at most {ROUNDS_MOST} rounds and {MAX_TASKS_CAP} tasks. "
                                 "Finish it, and open a new one for the rest.")
            _set_rounds(st, d, round_ + 1, f"allowed one more round: round {round_ + 1}.", c)
            return
        st.transition(d.id, "tasks_moved", "running", c=c, wait_reason="")
        _end_tasks(st, s, st.get_debate(d.id, c=c), "not_passed", last_test(st.turns(d.id, c=c)).turn_id, c)


__all__ = ["Said", "step_for", "read_post", "post_task", "plan_for", "page_answer", "page_set_rounds", "page_lead_publishes",
           "page_decide_round"]
