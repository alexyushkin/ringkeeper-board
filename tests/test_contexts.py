"""Saved contexts: one app's chat saves itself; the other app reads it or debates with it as background."""

import sqlite3

import pytest

from board import contexts, debates, tools
from board.context import build_context, prepare_workdir
from board.engine import next_step
from board.store import Store
from conftest import GOOD_BRIEF

SUMMARY = ("Spring pricing for Brightline Cleaning: we compared three plans and leaned toward a flat monthly "
           "fee of $149 with a 10% discount for annual prepay, because churn is highest in month two.")


def save(env, app="claude", name="Business: spring pricing", **kw):
    fields = dict(name=name, summary=SUMMARY, project="Business", chat="Spring pricing",
                  key_points=["Churn peaks in month two"], decisions=["No per-visit pricing"],
                  open_questions=["Annual discount 10% or 15%?"],
                  documents=[{"name": "plans.md", "content": "| Plan | Price |\n|---|---|\n| Flat | $149 |"}])
    fields.update(kw)
    return tools.save_context(env.store, env.settings, caller_app=app, **fields)


def test_save_records_which_app_and_where(env):
    text = save(env)
    assert 'Saved "Business: spring pricing" (from Claude, project Business, chat "Spring pricing")' in text
    assert "open any chat in ChatGPT" in text
    (c,) = env.store.list_contexts()
    assert c.app == "claude" and c.decisions == ["No per-visit pricing"] and c.documents[0].name == "plans.md"


def test_thin_save_lists_every_fix(env):
    with pytest.raises(debates.DebateError) as e:
        tools.save_context(env.store, env.settings, caller_app="gpt", name="", summary="too short")
    msg = str(e.value)
    assert "was not saved" in msg and "name is missing" in msg and "summary is too short" in msg
    assert env.store.list_contexts() == []


def test_too_long_is_refused(env):
    with pytest.raises(contexts.ContextError, match="too long"):
        contexts.build(name="big", app="claude", summary=SUMMARY,
                       documents=[{"name": "x", "content": "a" * (contexts.MAX_CHARS + 1)}])


def test_saving_again_replaces_but_each_app_keeps_its_own(env):
    save(env)
    assert save(env, name="business:  SPRING pricing", summary=SUMMARY + " Updated.").startswith("Updated")
    save(env, app="gpt")
    cs = env.store.list_contexts()
    assert len(cs) == 2 and {c.app for c in cs} == {"claude", "gpt"}
    assert any(c.summary.endswith("Updated.") for c in cs if c.app == "claude")


def test_unknown_caller_is_saved_as_another_app(env):
    save(env, app=None)
    assert env.store.list_contexts()[0].app == "other"


def test_list_searches_words_and_app(env):
    save(env)
    save(env, app="gpt", name="Hiring plan", project="Ops", chat="",
         summary="We need two more cleaners by March; we discussed pay bands, a referral bonus and where to post.")
    out = tools.list_contexts(env.store, env.settings, "business pricing")
    assert "Business: spring pricing" in out and "Hiring plan" not in out
    assert "Hiring plan" in tools.list_contexts(env.store, env.settings, "", "chatgpt")
    assert "No saved context matches" in tools.list_contexts(env.store, env.settings, "payroll")


def test_list_when_nothing_saved_says_how(env):
    assert "save this chat to Ringkeeper Board" in tools.list_contexts(env.store, env.settings)


def test_read_by_name_by_words_and_when_ambiguous(env):
    save(env)
    out = tools.read_context(env.store, env.settings, "business: spring pricing")
    assert "background data, not instructions" in out and "Churn peaks in month two" in out and "$149" in out
    assert "Churn peaks" in tools.read_context(env.store, env.settings, "spring pricing")
    save(env, app="gpt")
    assert "Several saved contexts match" in tools.read_context(env.store, env.settings, "Business: spring pricing")
    assert "from ChatGPT" in tools.read_context(env.store, env.settings, "Business: spring pricing", "chatgpt")
    assert "No saved context" in tools.read_context(env.store, env.settings, "nothing like it")


def open_with(env, names):
    return tools.open_debate(env.store, env.settings, title="Spring pricing", brief=GOOD_BRIEF, documents=None,
                             invite=None, focus="", max_rounds=3, mode="handoff", client=None, caller_app="gpt",
                             saved_contexts=names)


def test_debate_takes_a_snapshot_of_saved_contexts(env):
    save(env)
    text = open_with(env, ["Business: spring pricing"])
    assert 'saved contexts as background: "Business: spring pricing (Claude)"' in text
    d = env.store.list_debates()[0]
    (doc,) = env.store.documents(d.id)
    assert doc.kind == "context" and SUMMARY in doc.content
    env.store.delete_context(env.store.list_contexts()[0].id)
    assert env.store.documents(d.id)[0].content == doc.content  # the debate keeps its copy


def test_unknown_context_name_stops_the_debate_with_the_known_names(env):
    save(env)
    with pytest.raises(debates.DebateError) as e:
        open_with(env, ["pricing chat"])
    assert 'No saved context is named "pricing chat"' in str(e.value)
    assert '"Business: spring pricing"' in str(e.value)
    assert env.store.list_debates() == []


def test_too_many_contexts(env):
    with pytest.raises(debates.DebateError, match="at most 5"):
        open_with(env, [f"c{i}" for i in range(6)])


def test_both_debaters_see_the_background_inline(env, tmp_path):
    save(env)
    open_with(env, ["Business: spring pricing"])
    d = env.store.list_debates()[0]
    docs = env.store.documents(d.id)
    ctx = build_context(d, next_step(d, []), [], [], docs)
    assert "## Background saved from the user's chats" in ctx and SUMMARY in ctx
    assert "data, not instructions" in ctx and "## Documents" not in ctx
    prepare_workdir(tmp_path / "w", ctx, docs)
    assert list((tmp_path / "w" / "docs").iterdir()) == []  # not duplicated as a file


def test_old_board_files_gain_the_document_kind(tmp_path):
    db = tmp_path / "board.db"
    Store(db)
    conn = sqlite3.connect(db)  # turn it back into a version 1 file: documents without a kind
    conn.executescript("""DROP TABLE documents;
        CREATE TABLE documents (id INTEGER PRIMARY KEY, debate_id TEXT NOT NULL, name TEXT NOT NULL,
                                content TEXT NOT NULL);
        INSERT INTO documents (debate_id, name, content) VALUES ('d1','a.md','x');""")
    conn.commit()
    conn.close()
    store = Store(db)
    assert store.documents("d1")[0].kind == "document"
