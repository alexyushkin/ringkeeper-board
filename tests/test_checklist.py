"""The handoff checklist: one page in docs/, copied into both boards, sent to the chats unless switched off."""

import importlib.util
from pathlib import Path

from board.checklist import CHECKLIST
from board.config import Settings
from board.server import INSTRUCTIONS, instructions

ROOT = Path(__file__).resolve().parent.parent


def _sync():
    spec = importlib.util.spec_from_file_location("sync_shared", ROOT / "scripts" / "sync_shared.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_both_boards_carry_the_checklist_from_the_doc():
    sync = _sync()
    text = sync.checklist_text()
    assert text.startswith("Handoff checklist.") and "---" not in text
    assert CHECKLIST == text, "src/board/checklist.py differs from the doc: run scripts/sync_shared.py"
    ts = ROOT / "cloud" / "src" / "checklist.ts"
    if ts.exists():
        assert ts.read_text(encoding="utf-8") == sync.ts_module(text), "cloud/src/checklist.ts differs: run scripts/sync_shared.py"


def test_the_checklist_covers_what_the_chats_need():
    for words in ("list_debates", "client", "project", "save_context", "brief", "handle", "waiting",
                  "paused", "never say it's done", "get_conclusion", "as the board gives them", "Blocked:",
                  "don't retry", "only the user's approve on the board counts"):
        assert words.lower() in CHECKLIST.lower(), words


def test_the_checklist_goes_out_unless_switched_off(tmp_path):
    off = instructions(Settings(data_dir=tmp_path, checklist=False))
    on = instructions(Settings(data_dir=tmp_path))
    assert CHECKLIST not in off and INSTRUCTIONS.split("%HANDOFF%")[0] in off
    assert on.startswith(off) and on.endswith(CHECKLIST)


def test_the_switch_reads_the_environment(monkeypatch):
    for value, expected in (("on", True), ("", True), ("off", False), ("0", False), ("No", False)):
        monkeypatch.setenv("BOARD_CHECKLIST", value)
        assert Settings.from_env().checklist is expected
