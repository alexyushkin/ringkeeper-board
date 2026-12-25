"""Approval grants on the Python board: the rules, the check key, and moving old approvals to grants. The
shared scenarios in shared/scenarios.json run the full write flows on both boards."""

import json
import sqlite3
from pathlib import Path

from board import approvals, debates, live, tasks
from board.grants import Grant, block_message, env_mismatch, env_of, matching, stamp_on
from board.store import Store
from conftest import GOOD_BRIEF
from older import before_tasks


def grant(**over) -> Grant:
    base = dict(id=1, debate_id="", client_id="client-7f3a9c", client="Harbor Bakery", connection="orders-staging",
                connection_name="Orders (staging)", environment="staging", action="update_records", scope="until_revoked",
                state="granted", source="check", request_text="Mark the orders shipped", requested_at=1_800_000_000,
                granted_at=1_800_000_000, note="yes, but only in staging", args_hash="a" * 64)
    return Grant(**{**base, **over})


def test_a_connection_without_an_environment_is_production():
    assert env_of(None) == env_of("") == env_of("prod") == "production"
    assert env_of("Development") == "dev" and env_of("staging") == "staging"
    assert env_of("qa") is None  # unknown: the check is refused, so Connect blocks the write


def test_the_page_turns_approve_off_when_the_words_name_another_environment():
    assert "this connection is production" in env_mismatch(grant(environment="production", request_text="the staging table"))
    assert env_mismatch(grant(environment="production", request_text="the orders table")) == ""
    assert env_mismatch(grant(environment="staging", request_text="only in staging")) == ""


def test_a_block_quotes_the_approval_and_the_revocation():
    g = grant(revoked_at=1_800_090_000, granted_by="Dana", revoked_by="Alexey",
              revoke_reason="Dana was removed from Harbor Bakery")
    msg = block_message([g], "client-7f3a9c", "Harbor Bakery", "orders-prod", "Orders (production)", "production",
                        "update_records", 1_800_100_000, "https://board.example/d/d1")
    assert msg.startswith("Blocked: production isn't covered.")
    assert (f"Approved by Dana on {stamp_on(g.granted_at)} for staging only, on Orders (staging): 'yes, but only in "
            "staging'.") in msg
    assert f"Revoked by Alexey on {stamp_on(g.revoked_at)}: Dana was removed from Harbor Bakery." in msg
    assert "doesn't count" in msg
    assert stamp_on(1_800_000_000) == "Jan 15 at 08:00 UTC"


def test_grants_match_ids_never_names_and_a_once_only_grant_matches_its_arguments():
    once = grant(scope="once")
    assert matching([once], "client-7f3a9c", "orders-staging", "staging", "update_records", "a" * 64) is once
    assert matching([once], "client-7f3a9c", "orders-staging", "staging", "update_records", "b" * 64) is None
    assert matching([once], "Harbor Bakery", "orders-staging", "staging", "update_records", "a" * 64) is None
    standing = grant()
    assert matching([standing], "client-7f3a9c", "orders-staging", "staging", "update_records", "b" * 64) is standing
    assert matching([grant(scope="once", args_hash="")], "client-7f3a9c", "orders-staging", "staging",
                    "update_records", "") is None
    msg = block_message([once], "client-7f3a9c", "Harbor Bakery", "orders-staging", "Orders (staging)", "staging",
                        "update_records", 1_800_100_000, "")
    assert msg.startswith("Blocked: the one-time approval for staging was for other details")
    moved = block_message([standing], "client-7f3a9c", "Harbor Bakery", "orders-staging", "Orders (staging)",
                          "production", "update_records", 1_800_100_000, "", env_from="staging")
    assert moved.startswith("Blocked: This connection's environment changed from staging to production; approve again.")


def test_a_check_is_refused_without_a_client_id_or_an_argument_hash(env):
    good = {"client": {"id": "client-7f3a9c", "name": "Harbor Bakery"}, "connection": {"id": "c1"},
            "action": "update_records", "args_hash": "a" * 64}
    for bad, words in (({**good, "client": "Harbor Bakery"}, "client.id"), ({**good, "args_hash": "abc"}, "args_hash"),
                       ({**good, "connection": {"id": "c1", "env": "qa"}}, "production, staging or dev")):
        try:
            approvals.check_write(env.store, "https://board.example", bad)
        except approvals.ApprovalError as e:
            assert words in str(e)
        else:
            raise AssertionError(bad)
    assert env.store.checks() == []


def test_one_outcome_report_for_an_allowed_write_and_none_for_a_blocked_one(env):
    req = {"client": {"id": "client-7f3a9c", "name": "Harbor Bakery"}, "connection": {"id": "c1", "name": "Orders"},
           "action": "update_records", "args_hash": "a" * 64, "scope": "until_revoked"}
    blocked, _ = approvals.check_write(env.store, "https://board.example", req)
    approvals.decide_write(env.store, env.store.grants(writes=True)[0].id, True, "until_revoked")
    allowed, _ = approvals.check_write(env.store, "https://board.example", req)
    assert allowed["allowed"]
    assert approvals.report_result(env.store, blocked["check_id"], "ok", "") == "not_allowed"
    assert approvals.report_result(env.store, "chk_nothing", "ok", "") == "unknown"
    try:
        approvals.report_result(env.store, allowed["check_id"], "done", "")
    except approvals.ApprovalError as e:
        assert '"ok" or "failed"' in str(e)
    else:
        raise AssertionError("an unknown outcome was taken")
    assert approvals.report_result(env.store, allowed["check_id"], "failed", "Orders said\nrecord 4 is locked") == "recorded"
    assert approvals.report_result(env.store, allowed["check_id"], "ok", "") == "already"
    c = next(x for x in env.store.checks() if x.id == allowed["check_id"])
    assert (c.result, c.result_error) == ("failed", "Orders said record 4 is locked")
    from board import web

    assert web.ran_words(c) == "Ran, but failed: Orders said record 4 is locked"


def test_only_the_newest_check_key_works(env):
    assert approvals.user_for_key(env.store, "rkb_nothing") is None
    first = approvals.new_check_key(env.store)
    assert approvals.user_for_key(env.store, first) == 1
    second = approvals.new_check_key(env.store)
    assert approvals.user_for_key(env.store, first) is None and approvals.user_for_key(env.store, second) == 1
    assert approvals.user_for_key(env.store, second[:-1]) is None


TEXTS = json.loads((Path(__file__).resolve().parent.parent / "shared" / "scenarios.json").read_text(encoding="utf-8"))["texts"]
TASK, ACCEPT = TEXTS["task"], TEXTS["accept"]
RESULT = TEXTS["result_approval"].replace("Pay $200 for the faster page", "{ask}")


def test_old_approvals_become_grants_and_the_old_fields_go(env):
    ids = []
    for ask in ("Send the 12 drafts", "Pay $200 for the faster page"):
        d = debates.start_debate(env.store, env.settings, title="Queue", brief=GOOD_BRIEF, origin="gpt", mode="tasks",
                                 max_rounds=3, turn_interval=0)
        live.open_seats(env.store, env.settings, d, "", "", None, "", "", "")
        live.join(env.store, env.settings, "claude", d.id, "", "")
        for app, text in (("gpt", TASK), ("claude", RESULT.format(ask=ask)), ("gpt", ACCEPT)):
            live.post_turn(env.store, env.settings, env.runner, app, d.id, text)
        ids.append(d.id)
    # Make the file look like version 4: the first session approved in its settings, an allow_writes column.
    conn = sqlite3.connect(env.settings.db_path)
    conn.execute("DELETE FROM grants")
    raw = json.loads(conn.execute("SELECT settings_json FROM debates WHERE id = ?", (ids[0],)).fetchone()[0])
    raw.update(approval_turn=1, approval="approved", approval_decided_at=3)
    conn.execute("UPDATE debates SET settings_json = ?, status = 'running', wait_reason = '' WHERE id = ?",
                 (json.dumps(raw), ids[0]))
    conn.execute("ALTER TABLE debates ADD COLUMN allow_writes INTEGER NOT NULL DEFAULT 0")
    before_tasks(conn)
    conn.execute("UPDATE meta SET value = '4' WHERE key = 'schema_version'")
    conn.commit()
    conn.close()

    store = Store(env.settings.db_path, clock=env.clock)
    assert store.backup is not None
    assert [(g.debate_id, g.action, g.state) for g in store.grants()] == [
        (ids[0], "Send the 12 drafts", "granted"), (ids[1], "Pay $200 for the faster page", "pending")]
    conn = sqlite3.connect(env.settings.db_path)
    assert "allow_writes" not in {r[1] for r in conn.execute("PRAGMA table_info(debates)")}
    assert "approval" not in conn.execute("SELECT settings_json FROM debates WHERE id = ?", (ids[0],)).fetchone()[0]
    conn.close()
    import asyncio

    assert "the user APPROVED these actions" in asyncio.run(
        live.wait_for_turn(store, env.settings, "claude", ids[0], wait=0, poll=0.01))
    tasks.decide(store, ids[1], approve=False)
    assert store.get_debate(ids[1]).status == "running"


def test_the_page_shows_what_would_be_approved_and_keeps_approve_off_on_a_mismatch():
    from board import web

    pending = grant(state="pending", environment="production", connection="orders-prod",
                    connection_name="Orders (production)", scope="once", request_text="Update the staging orders")
    card = web.request_card(pending, "/d/d1")
    for words in ("Harbor Bakery", "Orders (production)", "<strong>production</strong>", "update_records"):
        assert words in card
    assert "<button disabled>Approve</button>" in card and 'value="until_revoked"' not in card
    assert "every update_records on Orders (production) (production) for Harbor Bakery, whatever the details" in \
        web.request_card(grant(state="pending", environment="production", connection_name="Orders (production)",
                               request_text="Mark the orders shipped"), "/d/d1")
    assert "with these details. The same action with any other details needs a new approval" in card
    moved = web.request_card(grant(state="pending", env_from="production", request_text="Mark the orders shipped"),
                             "/approvals")
    assert "This connection&#x27;s environment changed from production to staging; approve again." in moved
    assert "Revoke</button>" in web.grant_row(grant(), "/approvals")
    assert "Revoke</button>" not in web.grant_row(grant(revoked_at=1_800_000_001), "/approvals")
