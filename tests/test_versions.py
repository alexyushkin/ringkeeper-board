"""Every verdict is tied to the exact version it checked: late verdicts are kept but never counted, re-verdicts
replace the earlier one, the page's buttons name their version, and reads default to the version under check. Fake
chats only: the same cases as cloud/test/versions.test.ts."""
import re
import sqlite3

import pytest

from board import files, seats
from board.files import Limits
from board.store import SCHEMA_VERSION, Store
from board.debates import DebateError
from board.engine import current_result
from board.tasks import check_format
from test_jobs import FIX, FLAG, PASS, Board, handle_of, id_of
from older import before_tasks

LIMITS = Limits(5 * 1024 * 1024, 1024 * 1024 * 1024)
TASK = ("## Task\nWrite the spring menu page: six items with prices and allergy notes, in plain English.\n\n"
        "## Acceptance criteria\n- six items, each priced\n- allergy notes on each\n")


def result(v: int, extra: str = "") -> str:
    return f"## Result\nVersion {v}: six items with prices and allergy notes, ready to paste.{extra}\n\n## Needs approval\n- none\n"


class Versions(Board):
    def team(self, fact=None, rev=None):
        opened = self.open(other_app="claude", other_label="Claude Code")
        debate_id, lead = id_of(opened), handle_of(opened)
        worker = handle_of(self.join("claude", debate_id, "repo"))
        self.add_seat(debate_id, lead, app="chatgpt", label="Fact-checker", job="fact-check every claim",
                      switches={"must_pass": True, "sees_every_version": fact},
                      users_words="Bring in a fact-checker to fact-check every claim; it must pass every result.")
        self.add_seat(debate_id, lead, app="claude", label="Reviewer", job="review every result",
                      switches={"must_pass": True, "sees_every_version": rev},
                      users_words="And a reviewer to review every result; it must pass results.")
        fact_h = handle_of(self.join("gpt", debate_id, "Fact-check chat", "Fact-checker"))
        rev_h = handle_of(self.join("claude", debate_id, "Reviewer chat", "Reviewer"))
        self.wait("claude", debate_id, lead)
        self.post("claude", debate_id, TASK, lead)
        return debate_id, lead, worker, fact_h, rev_h

    def labels(self, debate_id):
        names = {x.key: x.label for x in self.store.seats(debate_id).values()}
        return sorted(names[k] for k in self.pending(debate_id))

    def current(self, debate_id):
        res = current_result(self.store.turns(debate_id))
        return res.revision if res else ""


@pytest.fixture
def v(env):
    return Versions(env)


def rev_in(text: str) -> str:
    return re.search(r"\bv\d+-[0-9a-f]{12}\b", text).group(0)


def test_a_late_pass_on_version_1_is_kept_and_shown_but_doesnt_count_for_version_2(v):
    d, lead, worker, fact, rev = v.team()
    v.post("claude", d, result(1), worker)
    shown = v.wait("claude", d, rev)
    v1 = rev_in(shown)
    assert f"## Checked\n{v1}" in shown
    v.post("gpt", d, FLAG, fact)
    seats.page_send_back(v.store, v.owner(d), d, "Check the rye claim.")
    v.post("claude", d, result(2), worker)
    late = v.post("claude", d, PASS, rev)
    assert f"You checked v1 ({v1}). The current version is v2" in late
    assert "so your verdict doesn't count for it" in late
    assert v.status(d) == "in_review"
    assert v.labels(d) == ["Fact-checker", "Reviewer"]
    stale = [t for t in v.store.all_turns(d) if t.stale]
    assert [(t.revision, t.sections["Verdict"]) for t in stale] == [(v1, "pass")]
    assert "Still" in v.wait("claude", d, lead)
    from board import tools
    assert "Still to pass it: Fact-checker and Reviewer" in tools.get_status(v.store, v.s, d)


def test_a_checker_that_names_the_version_it_checked_is_held_to_it(v):
    d, lead, worker, fact, rev = v.team()
    v.post("claude", d, result(1), worker)
    v1 = rev_in(v.wait("claude", d, rev))
    v.post("gpt", d, FLAG, fact)
    seats.page_send_back(v.store, v.owner(d), d, "Check the rye claim.")
    v.post("claude", d, result(2), worker)
    v2 = rev_in(v.wait("claude", d, rev))
    assert v2 != v1
    assert "You checked v1" in v.post("claude", d, f"## Checked\n{v1}\n\n{PASS}", rev)
    assert "Still waiting for Fact-checker" in v.post("claude", d, f"## Checked\n{v2}\n\n{PASS}", rev)


def test_an_id_that_names_no_version_is_refused_and_nothing_is_stored(v):
    d, lead, worker, fact, rev = v.team()
    v.post("claude", d, result(1), worker)
    out = v.post("claude", d, f"## Checked\nv9-0123456789ab\n\n{PASS}", rev)
    assert "there is no version v9-0123456789ab in this session" in out
    assert not [t for t in v.store.all_turns(d) if t.kind == "check"]


def test_a_checker_may_change_its_verdict_while_the_version_is_checked(v):
    d, lead, worker, fact, rev = v.team()
    v.post("claude", d, result(1), worker)
    assert "Still waiting for Reviewer" in v.post("gpt", d, FIX, fact)
    assert ("Posted your new verdict on v1; it replaces your earlier one, which stays on record"
            in v.post("gpt", d, PASS, fact))
    assert "Every checker passed it" in v.post("claude", d, PASS, rev)
    assert [t.sections["Verdict"] for t in v.store.all_turns(d) if t.kind == "check"] == ["fix", "pass", "pass"]
    assert "checked and passed by Fact-checker and Reviewer" in v.wait("claude", d, lead)


def test_once_a_version_moved_on_a_verdict_on_it_is_refused(v):
    d, lead, worker, fact, rev = v.team()
    v.post("claude", d, result(1), worker)
    v.post("gpt", d, FLAG, fact)
    seats.page_accept_anyway(v.store, v.owner(d), d, "Fine by me.")
    assert "Nothing was posted: version v1 already moved on" in v.post("claude", d, PASS, rev)


def test_must_see_every_version_is_on_by_default_and_follows_must_pass(v):
    d, lead, worker, fact, rev = v.team()
    assert all(x.sees_every_version for x in v.store.seats(d).values() if x.must_pass)
    v.set_seat_job(d, lead, "Reviewer", None, {"must_pass": False, "sees_every_version": False},
                   "The reviewer doesn't need to pass results any more.")
    v.set_seat_job(d, lead, "Reviewer", None, {"must_pass": True}, "The reviewer must pass results again.")
    assert next(x for x in v.store.seats(d).values() if x.label == "Reviewer").sees_every_version


def test_switch_off_keeps_a_pass_through_other_checkers_fixes_but_not_the_users_send_back(v):
    from board import tools

    d, lead, worker, fact, rev = v.team(fact=False, rev=False)
    v.post("claude", d, result(1), worker)
    v.post("gpt", d, PASS, fact)
    v.post("claude", d, FIX, rev)
    v.post("claude", d, result(2), worker)
    assert v.labels(d) == ["Reviewer"]
    assert 'Fact-checker: passed v1, kept because "Must see every version" is off' in tools.get_status(v.store, v.s, d)
    assert "Nothing was posted" in v.post("gpt", d, PASS, fact)
    v.post("claude", d, FLAG, rev)
    seats.page_send_back(v.store, v.owner(d), d, "Redo the prices.")
    v.post("claude", d, result(3), worker)
    assert v.labels(d) == ["Fact-checker", "Reviewer"]


def test_accept_anyway_pressed_on_an_older_version_is_refused(v):
    d, lead, worker, fact, rev = v.team()
    v.post("claude", d, result(1), worker)
    v1 = v.current(d)
    v.post("gpt", d, FLAG, fact)
    seats.page_send_back(v.store, v.owner(d), d, "Redo it.", v1)
    v.post("claude", d, result(2), worker)
    v.post("gpt", d, FLAG, fact)
    with pytest.raises(DebateError, match="version v2 is current now"):
        seats.page_accept_anyway(v.store, v.owner(d), d, "", v1)
    with pytest.raises(DebateError, match="changed since you opened the page"):
        seats.page_accept_anyway(v.store, v.owner(d), d, "", "")
    seats.page_accept_anyway(v.store, v.owner(d), d, "", v.current(d))
    assert v.status(d) == "running"


def test_a_result_covers_the_files_it_names_and_reads_default_to_them(v):
    d, lead, worker, fact, rev = v.team()
    files.share_file(v.store, "claude", limits=LIMITS, debate_id=d, handle=worker, name="menu.md", text="Croissant $3.00")
    files.share_file(v.store, "claude", limits=LIMITS, debate_id=d, handle=worker, name="notes.md", text="draft notes")
    v.post("claude", d, result(1, " The page is in menu.md."), worker)
    res = current_result(v.store.turns(d))
    assert [(f.name, f.version) for f in res.files] == [("menu.md", 1)]
    assert "- menu.md version 1" in v.wait("gpt", d, fact)
    files.share_file(v.store, "claude", limits=LIMITS, debate_id=d, handle=worker, name="menu.md", text="Croissant $3.50")
    assert "Croissant $3.00" in files.read_file(v.store, d, name="menu.md").text
    assert "Croissant $3.50" in files.read_file(v.store, d, name="menu.md", version=2).text
    v.post("gpt", d, PASS, fact)
    v.post("claude", d, PASS, rev)
    assert "Croissant $3.50" in files.read_file(v.store, d, name="menu.md").text


def test_a_result_that_names_no_file_covers_the_files_shared_during_its_task(v):
    d, lead, worker, fact, rev = v.team()
    files.share_file(v.store, "claude", limits=LIMITS, debate_id=d, handle=worker, name="menu.md", text="Croissant $3.00")
    v.post("claude", d, result(1), worker)
    assert [f.name for f in current_result(v.store.turns(d)).files] == ["menu.md"]


def test_the_move_to_version_9_keeps_a_copy_and_gives_old_turns_their_ids(v, env):
    d, lead, worker, fact, rev = v.team()
    v.post("claude", d, result(1), worker)
    v.post("gpt", d, PASS, fact)
    before = [t.revision for t in v.store.all_turns(d)]
    path = v.store.path
    conn = sqlite3.connect(path)
    conn.executescript("UPDATE turns SET revision = '', files_json = '[]'; "
                       "UPDATE meta SET value = '8' WHERE key = 'schema_version';")
    before_tasks(conn)
    conn.commit()
    conn.close()
    store = Store(path, clock=env.clock)
    note = store.migration_note()
    assert note["from"] == 8 and note["to"] == SCHEMA_VERSION and f"before-v{SCHEMA_VERSION}" in note["backup"]
    assert note["revisions"] == {"results_with_revision": 1, "checks_with_revision": 1}
    assert [t.revision for t in store.all_turns(d)] == before


def test_the_verdict_format_names_the_version():
    assert "## Checked\nv2-0123456789ab" in check_format("v2-0123456789ab")
