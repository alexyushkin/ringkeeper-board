"""Which board is which: the desktop app calls itself "Ringkeeper Board (this PC)" and tells the chats to use the
online board when the user has one; Docker has no label unless BOARD_LABEL sets one."""
import re

from board import desktop, server, web
from board.config import Settings
from board.desktop import DesktopConfig


def test_desktop_app_is_the_board_on_this_pc(tmp_path):
    s = desktop.board_settings(tmp_path, DesktopConfig(password="correct horse battery", public_url="https://pc.example.test"))
    assert s.board_label == "this PC" and s.on_this_pc
    assert server.board_name(s) == "Ringkeeper Board (this PC)"
    said = server.instructions(s)
    assert "only while that computer is on" in said
    assert "online Ringkeeper Board connected, open new debates there" in said


def test_docker_board_has_no_label_unless_set(tmp_path, monkeypatch):
    s = Settings(data_dir=tmp_path)
    assert server.board_name(s) == "Ringkeeper Board"
    assert "this PC" not in server.instructions(s)
    monkeypatch.setenv("BOARD_LABEL", "  office   server ")
    labelled = Settings.from_env()
    assert labelled.board_label == "office server" and not labelled.on_this_pc
    assert server.board_name(labelled) == "Ringkeeper Board (office server)"
    assert "only while that computer is on" not in server.instructions(labelled)


def test_every_page_shows_the_label(monkeypatch):
    monkeypatch.setattr(web, "LABEL", "this PC")
    out = web.page("Debates", "<p>x</p>")
    assert "<title>Debates · Ringkeeper Board (this PC)</title>" in out
    assert '<span class="pill">this PC</span>' in out
    monkeypatch.setattr(web, "LABEL", "<b>")
    assert "&lt;b&gt;" in web.page("Debates", "") and "<b>" not in web.page("Debates", "").split("<main>")[0].split("</style>")[1]
    monkeypatch.setattr(web, "LABEL", "")
    assert 'class="pill"' not in web.page("Debates", "").split("<main>")[0]


def test_file_picker_button_matches_the_board():
    assert re.search(r"input\[type=file\]::file-selector-button\{[^}]*background:var\(--line\)", web.page("Debate", ""))
