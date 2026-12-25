"""A made-up task session with several workers, for test_several.py, test_questions.py and test_rounds.py: a Claude chat
leads, the worker program holds "Export" (and "Demo site"). Fake chats, a fake worker and a fake runner only. The same
cases as cloud/test/tasks.test.ts, questions.test.ts and rounds.test.ts."""

import asyncio
import re
import sqlite3
from contextlib import contextmanager

import httpx2

from board import approvals, debates, live, project_board as pb, seats, task_flow, tasks, team, tools, worker_seats
from board.auth import Sessions
from board.store import OWNER_ID
from board.threads import rounds_view, tasks_in, threads, view_of

BRIEF = {
    "summary": "A made-up bakery, Harbor Bakery, wants a menu page, a demo site that shows it, and an export of the menu as "
               "a file.",
    "goal": "The export works and the demo site uses it.",
    "decisions_so_far": ["prices are in dollars"], "open_questions": ["Which format should the export use?"],
    "constraints": ["No claims that can't be checked"],
}
A = "a" * 40
OFFERS = [{"name": "publish", "command": "npm publish"}]
BROKEN = "The Download button does nothing."


def T(what, who="", waits=""):
    return (f"## Task\n{what}, exactly as the brief describes it.\n\n" + (f"## For\n{who}\n\n" if who else "")
            + (f"## Waits for\n{waits}\n\n" if waits else "") + "## Acceptance criteria\n- it does what the task says\n")


def R(what="Done as asked, with the test output.", asks="- none"):
    return f"## Result\n{what} It is ready for a look.\n\n## Needs approval\n{asks}\n"


def V(rev, verdict="accept", more=""):
    return ((f"## Reviewed\n{rev}\n\n" if rev else "") + f"## Verdict\n{verdict}\n\n## Notes\nChecked against the criteria, one "
            f"by one.\n\n{more}")


def CHECK(verdict, rev=""):
    return ((f"## Checked\n{rev}\n\n" if rev else "") + f"## Verdict\n{verdict}\n\n## Notes\nRead it against the criteria.\n"
            + ("\n## Changes\n- name the file format\n" if verdict == "fix" else ""))


def TEST(failed=(), more="", left="none"):
    return ("## Tested\n- Opened the demo page and pressed Download.\n\n## Failed\n"
            + ("\n".join(f"- {x}" for x in failed) or "none") + f"\n\n## Not tested\n{left}\n\n{more}")


FIX = T("Make the Download button work", "Export")


def one_connection(store):
    """The board opens its file anew for every small step, which takes most of the time of a test with hundreds of them.
    Here one connection stays open, with the same transactions. A step inside another step's transaction, which would
    wait for a lock on a real board, fails at once."""
    conn = sqlite3.connect(store.path, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")

    @contextmanager
    def step():
        assert not conn.in_transaction, "a step outside the transaction it belongs to: pass it `c`"
        conn.execute("BEGIN IMMEDIATE")
        try:
            yield conn
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise

    store._conn = step


class Crew:
    def __init__(self, env, *, demo=True, checker=False, most=12, project=False, client=None):
        self.env, self.store, self.s, self.app = env, env.store, env.settings, None
        one_connection(self.store)
        env.settings.public_url, env.settings.password = "https://board.example", "board-test-password"
        self.opened = tools.open_debate(self.store, self.s, title="Menu export", brief=BRIEF, documents=None, invite=None,
                                        focus="", client=client, max_rounds=most, caller_app="claude", mode="tasks",
                                        other_app="claude", other_label="Export")
        self.id = re.search(r"d[0-9a-f]{8}", self.opened).group(0)
        self.handle = re.search(r"h-[0-9a-f]+", self.opened).group(0)
        self.checker = self.demo = ""
        if demo:
            self.add_seat("claude", "Demo site", "", {}, "add a worker for the demo site")
        if checker:
            self.add_seat("chatgpt", "Reviewer", "Check every result.", {"must_pass": True},
                          "add a reviewer who must pass results. Check every result.")
            said = live.join(self.store, self.s, "gpt", self.id, "", "", seat="Reviewer")
            self.checker = re.search(r"h-[0-9a-f]+", said).group(0)
        self.runner = ""
        if project:
            self.project = pb.page_add_project(self.store, OWNER_ID, "Harbor export", None)
            self.runner = pb.make_runner_key(self.store, OWNER_ID, self.project)
            pb.page_set_project(self.store, OWNER_ID, self.id, self.project)
            self.offer()
        self.exp = worker_seats.make_key(self.access(), self.id, self.key_of("Export"))
        if demo:
            self.demo = worker_seats.make_key(self.access(), self.id, self.key_of("Demo site"))
        self.told = 0
        self.alerts()

    def add_seat(self, app, label, job, switches, words):
        return seats.add_seat(self.store, self.s, "claude", self.id, self.handle, app=app, label=label, job=job,
                              switches=switches, users_words=words)

    # --- the chats and the worker

    def lead(self, text):
        return live.post_turn(self.store, self.s, self.env.runner, "claude", self.id, text, handle=self.handle)

    def leads(self):
        return self.wait("claude", self.handle)

    def wait(self, app, handle):
        return asyncio.run(live.wait_for_turn(self.store, self.s, app, self.id, wait=0, poll=0.01, handle=handle))

    def check_post(self, text):
        return live.post_turn(self.store, self.s, self.env.runner, "gpt", self.id, text, handle=self.checker)

    def next(self, key, have=None, instance="pc-1", **report):
        st, w = worker_seats.for_key(self.store, key)
        return worker_seats.worker_next(st, w, instance, {"commands": [], "have": have, **report})

    def answer(self, key, step, text):
        st, w = worker_seats.for_key(self.store, key)
        return worker_seats.worker_post(st, self.s, self.env.runner, w, "pc-1", step, text)

    def work(self, key, text):
        """The worker of one seat takes its work and answers it."""
        w = self.next(key)
        assert w["state"] == "work", w
        return self.answer(key, w["step"], text)

    def finish(self, verdict="accept"):
        """The worker does every task that is open for Export, and the lead reviews each."""
        said = ""
        while (w := self.next(self.exp))["state"] == "work":
            assert self.answer(self.exp, w["step"], R())["status"] == "posted"
            said = self.lead(V(self.asked_for(self.leads()), verdict))
        return said

    @staticmethod
    def asked_for(turn):
        """The version a turn asks the lead to review."""
        m = re.search(r"## Reviewed\n(v\d+-[0-9a-f]{12})", turn)
        return m.group(1) if m else ""

    # --- the project's runner

    def offer(self):
        return pb.runner_next(self.store, self.runner, OFFERS)

    def start(self, o):
        return pb.runner_start(self.store, self.runner, o["id"], o["command"], o["commit"], o["revision"])

    def decide_action(self, yes, note=""):
        g = next(g for g in pb.of_debate(self.store, self.id) if g.state == "pending")
        approvals.decide_write(self.store, g.id, yes, "once", note, by=OWNER_ID)

    # --- the user and the board page

    def access(self, who=OWNER_ID):
        return team.debate_access(self.store, who, self.id)

    def decide(self, yes, note="", task=0):
        tasks.decide(self.store, self.id, yes, note, task=task)

    def user_answers(self, task, n, text, who=OWNER_ID):
        task_flow.page_answer(self.access(who), self.id, task, n, text)

    def set_rounds(self, n, who=OWNER_ID):
        task_flow.page_set_rounds(self.access(who), self.id, n)

    def decide_round(self, more, round_, who=OWNER_ID):
        task_flow.page_decide_round(self.s, self.access(who), self.id, more, round_)

    def pause(self):
        debates.pause(self.store, self.id)

    def resume(self):
        debates.resume(self.store, self.id)

    def page(self, who=OWNER_ID):
        from board.server import build_app

        self.app = self.app or build_app(self.store, self.s, self.env.runner)
        cookie = Sessions(self.s.data_dir / "session.key").make(who)

        async def get():
            async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app=self.app), base_url="https://board.example",
                                          cookies={"board_session": cookie}) as c:
                return await c.get(f"/d/{self.id}")

        r = asyncio.run(get())
        assert r.status_code == 200, r.text[:500]
        return r.text

    # --- where it stands

    @property
    def debate(self):
        return self.store.get_debate(self.id)

    @property
    def turns(self):
        return self.store.turns(self.id)

    def key_of(self, label):
        return next(x.key for x in self.store.seats(self.id).values() if x.label == label)

    def views(self):
        every = threads(self.store, self.debate)
        return [view_of(self.store, th, tasks_in(every)) for th in every]

    def task(self, n):
        return next(v for v in self.views() if v.n == n)

    def states(self):
        return [v.status for v in self.views()]

    def rounds(self):
        return rounds_view(self.store, self.debate, self.store.tasks_of(self.id), self.turns)

    def alerts(self):
        """The phone messages since the last time this was asked, as (subject, body)."""
        self.env.runner.flush_outbox()
        new, self.told = self.env.notifier.sent[self.told:], len(self.env.notifier.sent)
        return new

    def subjects(self):
        return [x[0] for x in self.alerts()]

    def remind(self):
        """What the board does every few minutes: look for chats that went quiet."""
        live.check(self.store, self.s, self.env.notifier, self.id, now=self.env.clock())


def roller(seed):
    """The same made-up dice as in the cloud tests."""
    x = seed * 7919

    def roll(n):
        nonlocal x
        x = (x * 1103515245 + 12345) % 2147483648
        return int(x / 2147483648 * n)

    return roll
