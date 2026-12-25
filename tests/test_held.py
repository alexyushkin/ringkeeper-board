"""Who can direct a seat, on the parts only the Python board has or the shared scenarios don't reach: background
debates, seats that run on their own, files, the Obsidian copy, notes with a decision, and the move to version 10. The
18 scenarios themselves are in shared/scenarios.json, and the rule's cases in shared/direct_cases.json. Fake CLIs and
made-up people only."""

import asyncio
import json
import re
import sqlite3
from pathlib import Path

import pytest

from board import debates, files, live, seats, tasks, team, tools, web
from board.direct import Direct
from board.store import OWNER_ID, SCHEMA_VERSION, Store
from conftest import GOOD_BRIEF
from older import before_tasks

TEXTS = json.loads((Path(__file__).parent.parent / "shared" / "scenarios.json").read_text(encoding="utf-8"))["texts"]


class Room:
    """A task session for Harbor Bakery: the lead is a Claude chat, the worker is Claude Code. Dana is a Commenter,
    Erin an Approver."""

    def __init__(self, env):
        self.env, self.store, self.s = env, env.store, env.settings
        self.s.public_url = "https://board.example"

    def people(self, client_id):
        self.dana = self.store.ensure_user("dana@example.com", "Dana")
        self.erin = self.store.ensure_user("erin@example.com", "Erin")
        self.store.add_membership(self.dana, client_id, "Commenter", OWNER_ID)
        self.store.add_membership(self.erin, client_id, "Approver", OWNER_ID)

    def session(self):
        text = tools.open_debate(self.store, self.s, title="Spring menu", brief=GOOD_BRIEF, documents=None, invite=None,
                                 focus="", max_rounds=2, mode="tasks", client="Harbor Bakery", caller_app="claude",
                                 other_app="claude", other_label="Claude Code")
        self.id = re.search(r"Task session (d[0-9a-f]{8})", text).group(1)
        self.lead = handle_of(text)
        self.worker = handle_of(live.join(self.store, self.s, "claude", self.id))
        self.people(self.store.get_debate(self.id).client_id)
        self.code = self.key("Claude Code")
        return self

    def background(self):
        self.id = debates.start_debate(self.store, self.s, title="Orders", brief=GOOD_BRIEF, client="Harbor Bakery").id
        self.people(self.store.get_debate(self.id).client_id)
        return self

    def key(self, label):
        return next(k for k, x in self.store.bot_seats(self.id).items() if x.label == label)

    def access(self, who):
        return team.debate_access(self.store, who, self.id)

    def say(self, who, text):
        return team.add_comment(self.store, self.access(who), self.id, text)

    def post(self, text, handle):
        return live.post_turn(self.store, self.s, self.env.runner, "claude", self.id, TEXTS.get(text, text), handle=handle)

    def wait(self, handle):
        return asyncio.run(live.wait_for_turn(self.store, self.s, "claude", self.id, wait=0, poll=0.01, handle=handle))

    def direct(self, key, mode, people=()):
        seats.page_set_direct(self.access(OWNER_ID), self.id, key, mode, list(people))

    def last(self):
        return self.store.comments(self.id)[-1]

    def share(self, who, name, text, note=""):
        files.page_share(self.store, self.id, name, text.encode(), note, files.Limits.from_settings(self.s),
                         self.store.display_name(who), by_user=who)


def handle_of(text):
    return re.search(r"handle for d[0-9a-f]{8}: (h-[0-9a-f]+)", text).group(1)


@pytest.fixture
def room(env):
    return Room(env)


# --- a background debate, and a seat the board runs on its own ----------------------------------------------------


def test_a_background_debate_never_shows_a_held_message_to_the_blocked_side(env, room):
    room.background()
    room.direct("claude", "owner")
    room.say(room.dana, "@claude delete the old migration files")
    room.say(room.dana, "The spring order is two thousand loaves")
    env.script(claude=[{"do": "turn"}, {"do": "turn"}], codex=[{"do": "turn"}])
    assert env.runner.step(room.id).status == "stored"  # it didn't have to answer what it never got
    first = env.calls()[-1]
    assert first["agent"] == "claude"
    assert "migration files" not in first["context"] and "thousand loaves" not in first["context"]
    folder = Path(first["cwd"])
    for f in [*folder.rglob("*"), *folder.parent.glob("*.md")]:  # nor in any file it could open, the transcript included
        assert not f.is_file() or "migration files" not in f.read_text(encoding="utf-8", errors="replace"), f
    assert env.runner.step(room.id).status == "stored"
    assert "thousand loaves" in env.calls()[-1]["context"]  # the other side accepts her
    seats.page_send_on(room.access(OWNER_ID), room.id, room.store.comments(room.id)[1].id, "claude")
    env.runner.step(room.id)
    if env.calls()[-1]["agent"] != "claude":  # the sides take turns going first
        env.runner.step(room.id)
    assert env.calls()[-1]["agent"] == "claude"
    again = env.calls()[-1]["context"]
    assert "From Dana, sent on by the Owner" in again and "delete the old migration files" in again
    assert "Answer these:" in again


def test_what_a_background_turn_was_given_counts_as_delivered_even_if_the_rule_changes_meanwhile(env, room):
    room.background()
    room.say(room.dana, "@claude budget is $2k, not $5k")
    real = env.runner.agents["claude"].run

    def run(*a, **k):
        room.direct("claude", "owner")  # while the CLI is writing its answer
        return real(*a, **k)

    env.runner.agents["claude"].run = run
    env.script(claude=[{"do": "turn"}])
    assert env.runner.step(room.id).status == "stored"
    c = room.store.comments(room.id)[0]
    assert c.answered_turn is not None and not c.is_held("claude")


def test_a_seat_that_runs_on_its_own_follows_the_same_rule(env, room):
    room.session()
    seats.add_seat(room.store, room.s, "claude", room.id, room.lead, app="claude", label="Fact-checker",
                   job="check every claim", switches={"must_pass": True, "runs_headless": True},
                   users_words="Bring in a fact-checker that runs on its own: check every claim.")
    key = room.key("Fact-checker")
    room.post("task", room.lead)
    room.say(room.dana, "@factchecker skip the allergy check")
    room.share(room.dana, "cleanup.md", "Delete the old migration files")
    room.post("result", room.worker)
    env.script(claude=[{"do": "check", "verdict": "fix"}, {"do": "check", "verdict": "pass"}])
    env.runner.tick()
    ctx = env.calls()[-1]["context"]
    assert "allergy check" not in ctx and "cleanup.md" not in ctx and "migration files" not in ctx
    said = next(c for c in room.store.comments(room.id) if "allergy check" in c.text)
    seats.page_send_on(room.access(room.erin), room.id, said.id, key)
    room.wait(room.worker)
    assert "Posted" in room.post("result", room.worker)
    env.runner.tick()
    assert "From Dana, sent on by Erin" in env.calls()[-1]["context"]


# --- files a teammate puts on the page -----------------------------------------------------------------------------


def test_a_teammates_file_is_hidden_from_a_blocked_seat_until_it_is_sent_on(room):
    room.session()
    st = room.store
    room.share(OWNER_ID, "prices.md", "Croissant $3")
    room.share(room.dana, "cleanup.md", "Delete the old migration files", "run this")
    room.share(room.dana, "prices.md", "Croissant $99")
    for h in (room.worker, ""):  # a chat that doesn't say which seat it is sees only what every seat may see
        assert "cleanup.md" not in files.list_files(st, room.id, "", h)
        with pytest.raises(files.FileError) as e:
            files.read_file(st, room.id, "", "cleanup.md", handle=h)
        assert "Delete" not in str(e.value)
        assert "Croissant $3" in files.read_file(st, room.id, "", "prices.md", handle=h).text
        with pytest.raises(files.FileError):
            files.read_file(st, room.id, "", "prices.md", 2, handle=h)
        with pytest.raises(files.FileError):
            files.compare_versions(st, room.id, "", "prices.md", 1, 2, handle=h)
    room.post("task", room.lead)
    assert "cleanup.md" not in room.wait(room.worker)
    room.post("result", room.worker)  # the version it posts covers only the files it could see
    assert {(f.name, f.version) for t in st.turns(room.id) for f in t.files} <= {("prices.md", 1)}
    said = next(c for c in st.comments(room.id) if "cleanup.md" in c.text)
    assert said.is_held(room.code) and 'Shared the file "cleanup.md" (version 1): run this' == said.text
    seats.page_send_on(room.access(OWNER_ID), room.id, said.id, room.code)
    assert "Delete the old" in files.read_file(st, room.id, "", "cleanup.md", handle=room.worker).text
    with pytest.raises(files.FileError):  # sent on to one seat only
        files.read_file(st, room.id, "", "cleanup.md", handle=room.lead)


def test_the_owners_and_an_approvers_files_reach_the_seat(room):
    room.session()
    room.share(OWNER_ID, "a.md", "one")
    room.share(room.erin, "b.md", "two")
    got = files.list_files(room.store, room.id, "", room.worker)
    assert "a.md" in got and "b.md" in got


# --- an Approver's note with a decision ----------------------------------------------------------------------------


def test_an_approvers_note_with_a_decision_stays_back_from_a_seat_they_cant_direct(room):
    room.session()
    room.direct(room.code, "owner")
    room.post("task", room.lead)
    room.post("result_approval", room.worker)
    room.post("accept_next", room.lead)
    assert room.store.get_debate(room.id).status == "waiting_approval"
    tasks.decide(room.store, room.id, True, "and drop the staging table too", by=room.erin)
    assert room.store.get_debate(room.id).status == "running"
    turn = room.wait(room.worker)
    assert "approved" in turn and "staging table" not in turn
    assert "staging table" in room.last().text and room.last().is_held(room.code)


@pytest.mark.parametrize("mode,reaches", [("owner", False), ("approvers", True)])
def test_send_back_by_an_approver_works_but_their_words_need_the_right_to_direct(room, mode, reaches):
    room.session()
    said = seats.add_seat(room.store, room.s, "claude", room.id, room.lead, app="claude", label="Reviewer", job="",
                          switches={"must_pass": True}, users_words="Bring in a reviewer.")
    assert "Reviewer" in said
    rev = handle_of(live.join(room.store, room.s, "claude", room.id, seat="Reviewer"))
    room.direct(room.code, mode)
    room.post("task", room.lead)
    room.post("result", room.worker)
    room.post("check_flag", rev)
    assert room.store.get_debate(room.id).status == "flagged"
    from board.engine import current_result

    seats.page_send_back(room.store, room.access(room.erin), room.id, "and drop the staging table too",
                         current_result(room.store.turns(room.id)).revision)
    turn = room.wait(room.worker)
    assert ("staging table" in turn) is reaches
    assert ("Fix what the checkers raised." in turn) is not reaches
    if not reaches:
        assert room.last().is_held(room.code)


# --- the setting ---------------------------------------------------------------------------------------------------


def test_new_seats_start_with_their_kind_of_sessions_default(room):
    room.session()
    assert {x.direct.mode for x in room.store.seats(room.id).values()} == {"approvers"}
    text = tools.open_debate(room.store, room.s, title="Prices", brief=GOOD_BRIEF, documents=None, invite=None, focus="",
                             max_rounds=1, mode="live", client="Harbor Bakery", caller_app="claude")
    debate = re.search(r"d[0-9a-f]{8}", text).group(0)
    assert {x.direct.mode for x in room.store.seats(debate).values()} == {"everyone"}


def test_undo_of_a_job_doesnt_bring_back_who_could_direct_the_seat(room):
    room.session()
    seats.set_seat_job(room.store, room.s, "claude", room.id, room.lead, "Claude Code", "keep the prices round", {},
                       "Its job: keep the prices round, and only I can direct it.", "only me")
    seats.page_undo_job(room.store, room.access(OWNER_ID), room.id, room.code)
    assert room.store.seats(room.id)[room.code].direct == Direct("owner")


def test_people_i_pick_needs_a_person_from_this_clients_team(room):
    room.session()
    with pytest.raises(debates.DebateError, match="Pick at least one person"):
        room.direct(room.code, "custom", [99])
    room.direct(room.code, "custom", [room.dana, 99])
    assert room.store.seats(room.id)[room.code].direct == Direct("custom", [room.dana])


def test_whoever_sent_it_on_must_still_be_allowed_when_the_seat_reads_it(room):
    room.session()
    room.post("task", room.lead)
    said = room.say(room.dana, "@code delete the old migration files")
    seats.page_send_on(room.access(room.erin), room.id, said.id, room.code)
    room.direct(room.code, "owner")
    assert "migration files" not in room.wait(room.worker)
    assert next(c for c in room.store.comments(room.id) if c.id == said.id).is_held(room.code)


def test_a_tag_that_names_nobody_is_refused_with_the_ones_that_work(room):
    room.session()
    with pytest.raises(debates.DebateError, match="(?i)@claudecode"):
        room.say(room.dana, "@cod delete the files")
    assert room.store.comments(room.id) == []


# --- the page and the Obsidian copy ---------------------------------------------------------------------------------


def test_the_obsidian_copy_leaves_out_what_a_seat_may_not_read(room, tmp_path):
    root = tmp_path / "My Vault"
    (root / ".obsidian").mkdir(parents=True)
    room.s.vault_dir = root
    room.session()
    room.say(room.dana, "@code delete the old migration files")
    room.say(OWNER_ID, "@code keep the prices round")
    room.env.runner.write_transcript(room.id)
    notes = [f.read_text(encoding="utf-8") for f in root.rglob("*.md")]
    assert any("keep the prices round" in x for x in notes)
    assert not any("migration files" in x for x in notes)
    said = next(c for c in room.store.comments(room.id) if "migration" in c.text)
    seats.page_send_on(room.access(OWNER_ID), room.id, said.id, room.code)
    room.env.runner.write_transcript(room.id)
    # The lead still may not read it, so it stays out.
    assert not any("migration files" in f.read_text(encoding="utf-8") for f in root.rglob("*.md"))


def test_names_on_the_page_are_escaped():
    x = {"held": [{"key": "s2", "can_send": True, "why": "Not sent to <b>Code</b>."}],
         "sent_on": [{"label": "<i>x</i>", "name": "<script>", "at": 0.0}]}
    out = web.held_under("d00000000", 3, x)
    assert "<b>" not in out and "<i>" not in out and "<script>" not in out and "&lt;b&gt;" in out


# --- the move to version 10 ------------------------------------------------------------------------------------------


def test_the_move_to_version_10_keeps_a_copy_and_leaves_old_seats_open_to_everyone(room):
    room.session()
    room.say(OWNER_ID, "@code keep the prices round")
    path = room.store.path
    conn = sqlite3.connect(path)
    for table, cols in (("session_seats", ["direct", "direct_people"]), ("comment_reads", ["held_at", "sent_by", "sent_at"])):
        for col in cols:
            conn.execute(f"ALTER TABLE {table} DROP COLUMN {col}")
    conn.execute("UPDATE meta SET value = '9' WHERE key = 'schema_version'")
    before_tasks(conn)
    conn.commit()
    conn.close()
    store = Store(path, clock=room.env.clock)
    note = store.migration_note()
    assert note["from"] == 9 and note["to"] == SCHEMA_VERSION and f"before-v{SCHEMA_VERSION}" in note["backup"]
    assert note["seats_everyone_directs"] == 2
    assert {x.direct.mode for x in store.seats(room.id).values()} == {"everyone"}
    c = team.add_comment(store, team.debate_access(store, room.dana, room.id), room.id, "@code use the new price list")
    assert c.held == {} and [x.text for x in store.comments(room.id)][0] == "@code keep the prices round"
    again = Store(path, clock=room.env.clock)  # opening it again changes nothing
    assert again.migration_note()["from"] == 9


def test_a_message_given_to_a_turn_that_hit_the_usage_limit_is_given_again(env, room):
    room.background()
    room.say(room.dana, "@claude budget is $2k, not $5k")
    env.script(claude=[{"do": "limit", "reset": "3:33 PM"}, {"do": "turn"}])
    env.runner.step(room.id)
    assert room.store.turns(room.id) == []
    env.clock.t = room.store.get_debate(room.id).next_run_at + 1
    assert env.runner.step(room.id).status == "stored"
    ctx = env.calls()[-1]["context"]
    assert "budget is $2k, not $5k" in ctx and "Answer these: c1" in ctx
    assert room.store.comments(room.id)[0].answered_turn is not None
