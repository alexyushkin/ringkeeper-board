"""Team rooms on the Python board: tags, the one access rule, links, removal, email and the schema move. The shared
scenarios in shared/scenarios.json run the full flows through the web routes."""

import json
import smtplib
import sqlite3

import pytest

from board import debates, team
from board.models import Debate
from board.notify import EmailSender
from board.runner import flush_outbox
from board.store import OWNER_ID, SCHEMA_VERSION, Store
from conftest import GOOD_BRIEF

PEOPLE = [{"user_id": 2, "name": "Dana Lee"}, {"user_id": 3, "name": "Erin"}, {"user_id": 4, "name": "Dan Ito"}]


def test_tags_pick_the_side_and_the_people():
    assert team.parse_tags("@gpt budget is $2k", PEOPLE) == ("gpt", [])
    assert team.parse_tags("@chatgpt and @erin, look", PEOPLE) == ("gpt", [3])
    assert team.parse_tags("@Claude please", PEOPLE) == ("claude", [])
    assert team.parse_tags("@claude @gpt both of you", PEOPLE) == ("both", [])
    assert team.parse_tags("@bots and @danalee", PEOPLE) == ("both", [2])
    assert team.parse_tags("no tag at all", PEOPLE) == ("both", [])
    assert team.parse_tags("mail me at dana@example.com", PEOPLE) == ("both", [])  # not a mention
    assert team.parse_tags("@dan", PEOPLE) == ("both", [4])  # "dan" is Dan Ito's first name; Dana's is "dana"


def start(env, client="Harbor Bakery"):
    return debates.start_debate(env.store, env.settings, title="Orders", brief=GOOD_BRIEF, client=client)


def member(store, email, name, client_id, role):
    uid = store.ensure_user(email, name)
    store.add_membership(uid, client_id, role, OWNER_ID)
    return uid


def test_a_debate_with_a_client_name_belongs_to_that_board_client(env):
    d = start(env, "  harbor   BAKERY ")
    again = start(env, "Harbor Bakery")
    assert d.client_id is not None and again.client_id == d.client_id
    assert env.store.client(d.client_id)["name"] == "harbor BAKERY"
    assert start(env, None).client_id is None


def test_only_a_membership_on_the_boards_client_opens_a_session(env):
    d, other = start(env), start(env, "Quay Florist")
    dana = member(env.store, "dana@example.com", "Dana", d.client_id, "Commenter")
    a = team.debate_access(env.store, dana, d.id)
    assert a.role == "Commenter" and a.can("comment") and not a.can("approve") and not a.can("control")
    for nobody in (dana,):
        with pytest.raises(team.NotFound):
            team.debate_access(env.store, nobody, other.id)
    with pytest.raises(team.NotFound):
        team.debate_access(env.store, dana, "d00000000")  # the same answer as for another client's session
    assert team.debate_access(env.store, OWNER_ID, other.id).role == "Owner"
    # Connect's id for the client is only a label.
    env.store.learn_connect_id(other.client_id, "client-7f3a9c")
    env.store.learn_connect_id(d.client_id, "client-7f3a9c")
    with pytest.raises(team.NotFound):
        team.debate_access(env.store, dana, other.id)


def test_a_viewer_can_read_but_not_comment(env):
    d = start(env)
    val = member(env.store, "val@example.com", "Val", d.client_id, "Viewer")
    a = team.debate_access(env.store, val, d.id)
    with pytest.raises(team.TeamError, match="can read this session but not comment"):
        team.add_comment(env.store, a, d.id, "approved, go ahead")
    assert env.store.comments(d.id) == []


def test_links_work_once_and_expire(env):
    d = start(env)
    token = team.invite(env.store, OWNER_ID, d.client_id, "Dana@Example.com", "Dana", "Commenter")
    uid = team.use_link(env.store, token, "invite")
    assert env.store.role_of(uid, d.client_id) == "Commenter"
    with pytest.raises(team.TeamError, match="already used"):
        team.use_link(env.store, token, "invite")
    late = team.invite(env.store, OWNER_ID, d.client_id, "fay@example.com", "Fay", "Viewer")
    env.clock.t += team.INVITE_TTL + 1
    with pytest.raises(team.TeamError, match="expired"):
        team.use_link(env.store, late, "invite")
    with pytest.raises(team.TeamError, match="isn't valid"):
        team.use_link(env.store, token, "sign_in")  # an invite isn't a sign-in link
    with pytest.raises(team.TeamError, match="Only the Owner"):
        team.invite(env.store, uid, d.client_id, "x@example.com", "X", "Approver")
    # Only hashes are kept.
    rows = sqlite3.connect(env.store.path).execute("SELECT token_hash FROM invites").fetchall()
    assert all(token not in r[0] and len(r[0]) == 64 for r in rows)


def test_a_sign_in_link_is_only_for_someone_still_on_a_team(env):
    d = start(env)
    dana = member(env.store, "dana@example.com", "Dana", d.client_id, "Commenter")
    assert team.sign_in_link(env.store, "nobody@example.com") is None
    token, u = team.sign_in_link(env.store, "DANA@example.com")
    assert team.use_link(env.store, token, "sign_in") == dana
    team.remove(env.store, OWNER_ID, d.client_id, dana)
    assert team.sign_in_link(env.store, "dana@example.com") is None


def test_removal_ends_sessions_and_revokes_what_they_approved(env):
    d = start(env)
    erin = member(env.store, "erin@example.com", "Erin", d.client_id, "Approver")
    before = env.clock()
    assert team.session_ok(env.store, erin, before)
    gid = env.store.add_grant(debate_id=d.id, client_id="client-7f3a9c", client="Harbor Bakery",
                              connection="orders-staging", environment="staging", action="update_records",
                              scope="until_revoked", state="granted", granted_by="Erin", granted_by_user=erin,
                              granted_at=before)
    env.clock.t += 5
    assert team.remove(env.store, OWNER_ID, d.client_id, erin) == 1
    g = env.store.grant(gid)
    assert g.revoked_at is not None and g.revoke_reason == "Erin was removed from Harbor Bakery"
    assert not team.session_ok(env.store, erin, before)  # the cookie from before is refused
    with pytest.raises(team.NotFound):
        team.debate_access(env.store, erin, d.id)
    with pytest.raises(team.TeamError, match="can't be removed"):
        team.remove(env.store, OWNER_ID, d.client_id, OWNER_ID)


def test_emails_follow_each_persons_choice_and_never_quote_the_session(env):
    d = start(env)
    dana = member(env.store, "dana@example.com", "Dana", d.client_id, "Commenter")
    erin = member(env.store, "erin@example.com", "Erin", d.client_id, "Approver")
    fay = member(env.store, "fay@example.com", "Fay", d.client_id, "Commenter")
    env.store.update_user(fay, notify="none")
    env.store.update_user(erin, notify="mentions")
    a = team.debate_access(env.store, dana, d.id)
    c = team.add_comment(env.store, a, d.id, "@erin @fay the secret budget is $2k")
    team.notify_mention(env.store, "https://board.example", env.store.get_debate(d.id), c)
    team.notify_approval(env.store, "https://board.example", env.store.get_debate(d.id), "write:1")
    sent = []

    class Mail:
        def send(self, to, subject, body, link=None):
            sent.append((to, subject, body, link))

    class Note:
        email = Mail()

        def send(self, *a, **k):
            pass

    flush_outbox(env.store, Note())
    assert [x[0] for x in sent] == ["erin@example.com"]  # Fay chose none; Erin chose mentions only
    assert "Dana mentioned you" in sent[0][1] and "budget" not in sent[0][1] + sent[0][2]
    assert sent[0][3] == f"https://board.example/d/{d.id}"


def test_the_smtp_password_never_shows_in_an_error(monkeypatch):
    class Refuses:
        def __init__(self, *a, **k):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def starttls(self, **k):
            pass

        def login(self, user, password):
            raise smtplib.SMTPAuthenticationError(535, f"bad password {password}".encode())

    monkeypatch.setattr(smtplib, "SMTP", Refuses)
    sender = EmailSender("smtp.example.com", 587, "board@example.com", "hunter2-secret", "board@example.com")
    with pytest.raises(RuntimeError) as e:
        sender.send("dana@example.com", "Hi", "Body", "https://board.example")
    assert "hunter2-secret" not in str(e.value) and e.value.__cause__ is None and "BOARD_SMTP_PASSWORD" in str(e.value)


def test_a_cli_turn_must_answer_an_addressed_comment_and_gets_one_retry(env):
    d = start(env)
    dana = member(env.store, "dana@example.com", "Dana", d.client_id, "Commenter")
    team.add_comment(env.store, team.debate_access(env.store, dana, d.id), d.id, "@claude budget is $2k, not $5k")
    env.script(claude=[{"do": "turn", "replies": False}, {"do": "turn"}])
    out = env.runner.step(d.id)
    assert out.status == "stored", out
    calls = env.calls()
    assert len(calls) == 2 and "Your previous answer was rejected" in calls[1]["context"]
    assert "Comments from the team" in calls[0]["context"] and "not an approval" in calls[0]["context"]
    c = env.store.comments(d.id)[0]
    assert c.answered_turn == env.store.turns(d.id)[0].id and c.read_by["claude"] is not None
    # Twice without the reply counts as one failed try, like any broken format.
    d2 = start(env)
    team.add_comment(env.store, team.debate_access(env.store, OWNER_ID, d2.id), d2.id, "@claude say hi")
    env.script(claude=[{"do": "turn", "replies": False}, {"do": "turn", "replies": False}])
    assert env.runner.step(d2.id).status == "failed"


def test_the_other_side_reads_an_addressed_comment_as_context_only(env):
    d = start(env)
    team.add_comment(env.store, team.debate_access(env.store, OWNER_ID, d.id), d.id, "@gpt check the cost table")
    env.script(claude=[{"do": "turn"}], codex=[{"do": "turn"}])
    env.runner.step(d.id)
    first = env.calls()[-1]
    assert "context for you" in first["context"] and "Answer these" not in first["context"]
    env.runner.step(d.id)
    assert "Answer these: c1" in env.calls()[-1]["context"]
    turns = env.store.turns(d.id)
    assert "Replies to comments" not in turns[0].sections and "Replies to comments" in turns[1].sections


def test_a_task_worker_sees_only_comments_addressed_to_it():
    from board.comments import must_answer, visible_to
    from board.models import Comment

    d = Debate(id="d1", title="t", status="running", origin="gpt", mode="tasks", brief={})
    cs = [Comment("d1", "for the lead", 1, id=1, author_id=1, addressed_to="gpt"),
          Comment("d1", "for the worker", 2, id=2, author_id=1, addressed_to="claude"),
          Comment("d1", "for both", 3, id=3, author_id=1, addressed_to="both")]
    assert [c.id for c in visible_to(d, "claude", cs)] == [2, 3]  # the worker
    assert [c.id for c in visible_to(d, "gpt", cs)] == [1, 2, 3]  # the lead sees all of them
    assert [c.id for c in must_answer(d, "gpt", cs)] == [1, 3]


def test_an_old_board_file_gets_its_clients_and_keeps_old_notes_read(tmp_path):
    path = tmp_path / "board.db"
    Store(path)
    conn = sqlite3.connect(path)
    conn.executescript("""
        INSERT INTO debates (id, title, status, origin, mode, brief_json, client, next_run_at, created_at, updated_at)
        VALUES ('d00000001', 'One', 'running', 'gpt', 'handoff', '{}', 'Harbor Bakery', 0, 1, 1),
               ('d00000002', 'Two', 'running', 'gpt', 'handoff', '{}', 'harbor bakery', 0, 1, 1);
        UPDATE debates SET client_id = NULL;
        DELETE FROM clients;
        INSERT INTO comments (debate_id, text, created_at, used_in_turn) VALUES ('d00000001', 'old note', 1, 7);
        UPDATE comments SET read_by_claude_turn = NULL, read_by_gpt_turn = NULL;
        UPDATE meta SET value = '5' WHERE key = 'schema_version';
    """)
    conn.commit()
    conn.close()
    store = Store(path)
    assert store.backup is not None and store.backup.name.startswith(f"board.before-v{SCHEMA_VERSION}-")
    a, b = store.get_debate("d00000001"), store.get_debate("d00000002")
    assert a.client_id is not None and a.client_id == b.client_id and len(store.clients()) == 1
    c = store.comments("d00000001")[0]
    assert c.author_id is None and c.read_by == {"claude": 7, "gpt": 7} and not c.needs_reply_from("claude")
    assert json.loads(sqlite3.connect(path).execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0]) == SCHEMA_VERSION
