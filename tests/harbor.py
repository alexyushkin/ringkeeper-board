"""A made-up project, "Harbor site", with a saved setup, for test_setup.py and test_now.py: seats, the user's texts, lasting
worker keys and rounds that start from one sentence. Fake chats and a fake worker only."""

import re

from board import live, now, project_board as pb, project_setup as ps, worker_seats
from board.store import OWNER_ID
from crew import one_connection

WORDS = "Start a round on Harbor site: the Download link is broken"
TEXTS = {"rules": "Prices are always shown with cents.", "test": "Open the menu page and press Download.",
         "publish": "Push main.", "links": "Live site: https://harbor-bakery.example"}
EXPORT = {"label": "Export", "app": "claude", "worker": True, "folder": "export package", "job": "Work on the menu export.",
          "may": "Only the export package, on its own branch"}
DEMO = {"label": "Demo", "app": "claude", "worker": True, "folder": "demo site", "job": "Work on the demo page."}
CHECK = {"label": "Reviewer", "app": "gpt", "must_pass": True, "job": "Check the prices."}
ACCEPT = "## Verdict\naccept\n\n## Notes\nMeets the criteria.\n"
QUESTION = ("## Question\nShould the file name have the date <b>in it</b>?\n\n## Why it matters\nThe page shows the name. I would "
            "leave the date out.\n")
PASS = ("## Answers\ntask 1, question 1\n\n## Pass to the user\nNothing in the brief or the rules says it, and it changes what "
        "customers see.\n")


def task(seat, waits="none", what="Fix the Download link on the menu page so it opens the file the export makes."):
    return f"## Task\n{what}\n\n## For\n{seat}\n\n## Waits for\n{waits}\n\n## Acceptance criteria\n- the link opens the file\n"


def result(asks="- none"):
    return f"## Result\nThe link opens export.csv now, tried in the page itself.\n\n## Needs approval\n{asks}\n"


def report(failed="none"):
    return f"## Tested\n- Opened the demo page and pressed Download.\n\n## Failed\n{failed}\n\n## Not tested\n- the phone layout\n"


class Pc:
    """The worker program as it is: it remembers which work it has and which session its agent knows."""

    def __init__(self, lab, key, name="pc-1"):
        self.lab, self.key, self.name, self.have, self.knows = lab, key, name, "", ""

    def ask(self, state="idle"):
        found = worker_seats.for_key(self.lab.store, self.key)
        if found is None:
            return None
        got = worker_seats.worker_next(*found, self.name, {"commands": ["npm test"], "state": state, "have": self.have,
                                                           "knows": self.knows})
        if got["state"] == "work" and got["step"] != self.have:
            self.have, self.knows = got["step"], got["session"]
        return got

    def post(self, text, step=None):
        st, w = worker_seats.for_key(self.lab.store, self.key)
        return worker_seats.worker_post(st, self.lab.s, self.lab.env.runner, w, self.name, self.have if step is None else step,
                                        text)["status"]

    def does(self, text):
        assert self.ask()["state"] == "work"
        assert self.post(text) == "posted"


class Round:
    """One session of the project, as its lead chat sees it."""

    def __init__(self, lab, text, app="claude"):
        self.lab, self.text, self.app = lab, text, app
        self.id = re.search(r"d[0-9a-f]{8}", text).group(0)
        self.handle = re.search(r"h-[0-9a-f]+", text).group(0)

    def post(self, text):
        return live.post_turn(self.lab.store, self.lab.s, self.lab.env.runner, self.app, self.id, text, handle=self.handle)

    def listen(self):
        import asyncio
        return asyncio.run(live.wait_for_turn(self.lab.store, self.lab.s, self.app, self.id, wait=0, poll=0.01,
                                              handle=self.handle))

    @property
    def debate(self):
        return self.lab.store.get_debate(self.id)

    @property
    def seats(self):
        return list(self.lab.store.seats(self.id).values())

    def seat(self, label):
        return next(x for x in self.seats if x.label == label)

    def access(self):
        from board import team
        return team.debate_access(self.lab.store, OWNER_ID, self.id)


class Harbor:
    def __init__(self, env, seats=(EXPORT, DEMO, CHECK), name="Harbor site", store=None, texts=True):
        self.env, self.store, self.s = env, store or env.store, env.settings
        if store is None:
            one_connection(self.store)
            env.settings.public_url, env.settings.password = "https://board.example", "board-test-password"
        self.p, self.keys = pb.page_add_project(self.store, OWNER_ID, name, None), {}
        for x in seats:
            self.save("", x)
        if texts:
            ps.page_save_texts(self.store, OWNER_ID, self.p, TEXTS)
        for x in self.setup.seats:
            if x.worker:
                self.keys[x.label] = ps.make_seat_key(self.store, OWNER_ID, self.p, x.id)

    @property
    def setup(self):
        return ps.setup_of(self.store, self.p)

    def save(self, seat_id, seat, by=OWNER_ID):
        ps.page_save_seat(self.store, self.s, by, self.p, seat_id, **seat)

    def start(self, app="claude", **more):
        text = ps.start_round(self.store, self.s, app, runner=self.env.runner,
                              **{"project": "Harbor site", "users_words": WORDS, **more})
        return Round(self, text, app)

    def pc(self, label, name="pc-1"):
        return Pc(self, self.keys[label], name)

    def view(self):
        return pb.project_view(self.store, OWNER_ID, self.p, self.s.max_seats)

    def now(self):
        return now.project_now(self.store, OWNER_ID, self.p)

    def seat_now(self, name):
        return next(x["now"] for x in self.now()["seats"] if x["name"] == name)

    def states(self):
        return {x["name"]: x["now"].state for x in self.now()["seats"]}

    def stop_all(self):
        return now.page_stop_all(self.store, OWNER_ID, self.p)

    def go_on(self, debate_id):
        now.page_go_on(self.store, OWNER_ID, self.p, debate_id)

    def dana(self):
        """A teammate who may approve for a client of this board."""
        client = self.store.client_for_name("Harbor Bakery")
        dana = self.store.ensure_user("dana@example.com", "Dana")
        self.store.add_membership(dana, client, "Approver", OWNER_ID)
        return dana
