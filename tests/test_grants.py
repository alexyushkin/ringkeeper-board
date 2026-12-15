"""Approval grants on the Python board: the rules, the check key, and moving old approvals to grants. The
shared scenarios in shared/scenarios.json run the full write flows on both boards."""

import json
import sqlite3
from pathlib import Path

from board import approvals, debates, live, tasks
from board.grants import Grant, block_message, env_mismatch, env_of, stamp
from board.store import Store
from conftest import GOOD_BRIEF


def grant(**over) -> Grant:
    base = dict(id=1, debate_id="", client="Harbor Bakery", connection="orders-staging",
                connection_name="Orders (staging)", environment="staging", action="update_records", scope="until_revoked",
                state="granted", source="check", request_text="Mark the orders shipped", requested_at=1_800_000_000,
                granted_at=1_800_000_000, note="yes, but only in staging")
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
    g = grant(revoked_at=1_800_090_000)
    msg = block_message([g], "harbor bakery", "orders-prod", "Orders (production)", "production", "update_records",
                        1_800_100_000, "https://board.example/d/d1")
    assert msg.startswith("Blocked: production isn't covered.")
    assert f"Approved {stamp(g.granted_at)} for staging only, on Orders (staging): 'yes, but only in staging'." in msg
    assert f"Revoked {stamp(g.revoked_at)}." in msg and "doesn't count" in msg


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
    assert "Revoke</button>" in web.grant_row(grant(), "/approvals")
    assert "Revoke</button>" not in web.grant_row(grant(revoked_at=1_800_000_001), "/approvals")
