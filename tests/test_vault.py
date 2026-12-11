"""The Obsidian link: debates and saved contexts filed as notes, and chats reading the vault."""

import pytest

from board import debates, tools, vault
from board.models import Turn
from conftest import GOOD_BRIEF

SUMMARY = ("Spring pricing for Brightline Cleaning: a flat monthly fee of $149 with a 10% discount for annual "
           "prepay, because churn is highest in month two.")


@pytest.fixture
def vt(env, tmp_path):
    root = tmp_path / "My Vault"
    (root / ".obsidian").mkdir(parents=True)
    (root / ".obsidian" / "workspace.md").write_text("secret settings pricing", encoding="utf-8")
    (root / "Projects").mkdir()
    (root / "Projects" / "Brightline plan.md").write_text(
        "---\ntags: [plan]\n---\n# Brightline plan\n\nWe will raise prices in April. Pricing test in March.\n",
        encoding="utf-8")
    env.settings.vault_dir = root
    env.settings.public_url = "https://board.example"
    return root


def open_(env, **kw):
    args = dict(title="Spring pricing: flat or tiered?", brief=GOOD_BRIEF, documents=None, invite=None, focus="",
                max_rounds=3, mode="handoff", client=None, caller_app="gpt")
    args.update(kw)
    return tools.open_debate(env.store, env.settings, **args)


def debate_note(root):
    (note,) = (root / "Ringkeeper Board" / "Debates").glob("*.md")
    return note


def test_a_new_debate_is_filed_with_an_index(env, vt):
    text = open_(env)
    assert "filed in Obsidian" in text
    note = debate_note(vt)
    d = env.store.list_debates()[0]
    assert note.name.endswith(f"Spring pricing flat or tiered ({d.id}).md")  # ':' and '?' are not allowed
    body = note.read_text(encoding="utf-8")
    assert body.startswith("---\nboard_id: ") and 'started_from: "ChatGPT"' in body
    assert f'board_link: "https://board.example/d/{d.id}"' in body and "## Brief" in body
    index = (vt / "Ringkeeper Board" / "Ringkeeper Board.md").read_text(encoding="utf-8")
    assert f"[[Ringkeeper Board/Debates/{note.stem}|" in index


def test_every_turn_updates_the_note_and_the_decision_goes_on_top(env, vt):
    open_(env)
    d = env.store.list_debates()[0]
    now = env.clock()
    env.store.add_turn(Turn(d.id, 3, "claude", "writer", "conclusion", "## Decision\nGo flat at $149.\n",
                            sections={"Decision": "Go flat at $149."}, started_at=now, finished_at=now))
    env.store.add_turn(Turn(d.id, 3, "gpt", "reviewer", "signoff", "## Verdict\nsign-off\n",
                            sections={"Verdict": "sign-off"}, started_at=now, finished_at=now))
    env.store.transition(d.id, "start_final")
    env.store.transition(d.id, "signed_off")
    env.runner.write_transcript(d.id)
    body = debate_note(vt).read_text(encoding="utf-8")
    assert "> [!summary] Decision\n> Go flat at $149.\n>\n> Both sides agree." in body
    assert 'status: "Done"' in body


def test_saved_contexts_are_filed_and_removed(env, vt):
    tools.save_context(env.store, env.settings, caller_app="claude", name="Business: spring pricing",
                       summary=SUMMARY, project="Business")
    note = vt / "Ringkeeper Board" / "Saved contexts" / "Business spring pricing (Claude).md"
    assert 'project: "Business"' in note.read_text(encoding="utf-8")
    ctx = env.store.list_contexts()[0]
    env.store.delete_context(ctx.id)
    vault.sync_context(env.settings, ctx, deleted=True)
    assert not note.exists()


def test_search_skips_obsidian_settings_and_ranks_titles(env, vt):
    out = tools.search_notes(env.store, env.settings, "pricing")
    assert "Projects/Brightline plan.md" in out and ".obsidian" not in out
    assert "No note" in tools.search_notes(env.store, env.settings, "kubernetes")


def test_read_by_path_or_title_but_never_outside_the_vault(env, vt):
    assert "raise prices in April" in tools.read_note(env.store, env.settings, "Projects/Brightline plan.md")
    assert "raise prices in April" in tools.read_note(env.store, env.settings, "Brightline plan")
    assert "raise prices in April" in tools.read_note(env.store, env.settings, "[[Brightline plan]]")
    (vt.parent / "outside.md").write_text("private", encoding="utf-8")
    for bad, msg in (("../outside.md", "outside the vault"), (".obsidian/workspace.md", "settings"),
                     ("Nope", "no note")):
        with pytest.raises(debates.DebateError, match=msg):
            tools.read_note(env.store, env.settings, bad)


def test_save_note_stays_in_the_board_folder(env, vt):
    out = tools.save_note(env.store, env.settings, title="../../Plan: v2", content="Ship in May.", caller_app="gpt")
    assert "Ringkeeper Board/Notes/" in out
    (note,) = (vt / "Ringkeeper Board" / "Notes").glob("*.md")
    assert 'saved_from: "ChatGPT"' in note.read_text(encoding="utf-8") and "Ship in May." in note.read_text("utf-8")
    assert not (vt.parent / "Plan v2.md").exists()
    assert tools.save_note(env.store, env.settings, title="../../Plan: v2", content="Ship in June.",
                           caller_app="gpt").startswith("Updated")
    with pytest.raises(debates.DebateError, match="empty"):
        tools.save_note(env.store, env.settings, title="Blank", content=" ", caller_app="gpt")


def test_a_debate_can_take_vault_notes_as_background(env, vt):
    text = open_(env, notes=["Projects/Brightline plan.md"])
    assert 'background: "Obsidian note: Projects/Brightline plan.md"' in text
    (doc,) = env.store.documents(env.store.list_debates()[0].id)
    assert doc.kind == "context" and "raise prices in April" in doc.content and "tags:" not in doc.content
    with pytest.raises(debates.DebateError, match="no note"):
        open_(env, notes=["Missing note"])


def test_vault_off_says_how_to_turn_it_on(env):
    with pytest.raises(debates.DebateError, match="BOARD_VAULT_DIR"):
        tools.search_notes(env.store, env.settings, "x")


def test_a_broken_vault_never_stops_a_debate(env, tmp_path, capsys):
    blocker = tmp_path / "not-a-folder"
    blocker.write_text("x")
    env.settings.vault_dir = blocker
    open_(env)  # writing fails, the debate still starts
    assert env.store.list_debates() and "Could not write debate" in capsys.readouterr().out


def test_unsafe_titles_become_safe_file_names():
    assert vault.safe_title('a/b\\c:d*e?f"g<h>i|j#k^l[m]n') == "a b c d e f g h i j k l m n"
    assert vault.safe_title("...") == "Untitled"


def test_server_lists_vault_tools_only_when_the_vault_is_on(env, vt):
    import asyncio

    from board.auth import BoardOAuth
    from board.server import build_mcp

    def names():
        mcp = build_mcp(env.store, env.settings, BoardOAuth(env.settings.db_path, env.settings.public_url))
        return {t.name for t in asyncio.run(mcp.list_tools())}

    assert {"search_notes", "read_note", "save_note"} <= names()
    env.settings.vault_dir = None
    assert not {"search_notes", "read_note", "save_note"} & names()



def test_start_up_files_everything_saved_before(env, vt):
    env.settings.vault_dir = None
    open_(env)
    tools.save_context(env.store, env.settings, caller_app="claude", name="Earlier chat", summary=SUMMARY)
    assert not (vt / "Ringkeeper Board").exists()
    env.settings.vault_dir = vt
    assert vault.sync_all(env.store, env.settings) == 2
    assert debate_note(vt).exists()
    assert (vt / "Ringkeeper Board" / "Saved contexts" / "Earlier chat (Claude).md").exists()


def test_long_names_are_cut_at_a_word_and_never_mid_bracket():
    name = vault.safe_title("Business: Contractor Growth Lab 30-day strategy and prospect lists (Dec 6, 2026)", 70)
    assert name == "Business Contractor Growth Lab 30-day strategy and prospect lists"
