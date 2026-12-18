"""The daily clean-up: raw CLI logs and old board backups go after the retention period, whatever they contain; the
tag-based Workspace redaction plugs into REDACTORS later. Nothing here deletes what a person wrote."""

import os

from board import retention
from board.config import Settings
from board.store import Store

DAY = retention.DAY


def setup(tmp_path, days=30):
    s = Settings(data_dir=tmp_path / "data", retention_days=days)
    store = Store(s.db_path)
    return s, store


def touch(path, age_days, now):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("tool result: a Gmail message body", encoding="utf-8")
    t = now - age_days * DAY
    os.utime(path, (t, t))
    return path


def test_old_logs_and_backups_go_new_ones_and_everything_else_stay(tmp_path):
    s, store = setup(tmp_path)
    now = 1_800_000_000.0
    old_log = touch(s.debates_dir / "d00000001" / "logs" / "r1-claude-turn-1.jsonl", 31, now)
    old_err = touch(s.debates_dir / "d00000001" / "logs" / "r1-claude-turn-1.err", 31, now)
    new_log = touch(s.debates_dir / "d00000001" / "logs" / "r2-gpt-turn-1.jsonl", 29, now)
    transcript = touch(s.debates_dir / "d00000001" / "transcript.md", 90, now)
    old_backup = touch(s.data_dir / "board.before-v6-20261101-120000.db", 45, now)
    new_backup = touch(s.data_dir / "board.before-v6-20261210-120000.db", 8, now)
    other = touch(s.data_dir / "board.mine.db", 90, now)  # not a backup the board made
    report = retention.maybe_run(store, s, now)
    assert (report.logs, report.backups) == (2, 1)
    assert not old_log.exists() and not old_err.exists() and not old_backup.exists()
    assert new_log.exists() and new_backup.exists() and transcript.exists() and other.exists() and s.db_path.exists()
    assert "2 raw CLI log(s), 1 old board backup(s)" in report.line()


def test_it_runs_once_a_day(tmp_path):
    s, store = setup(tmp_path)
    now = 1_800_000_000.0
    assert retention.maybe_run(store, s, now) is not None
    touch(s.debates_dir / "d1" / "logs" / "x.jsonl", 40, now)
    assert retention.maybe_run(store, s, now + DAY - 60) is None  # not yet
    assert retention.maybe_run(store, s, now + DAY).logs == 1


def test_the_setting_can_be_shorter_but_never_longer_than_30_days(tmp_path):
    assert retention.days(Settings(retention_days=7)) == 7
    assert retention.days(Settings(retention_days=90)) == 30
    assert retention.days(Settings(retention_days=0)) == 1
    s, store = setup(tmp_path, days=7)
    now = 1_800_000_000.0
    log = touch(s.debates_dir / "d1" / "logs" / "x.jsonl", 8, now)
    retention.purge(store, s, now)
    assert not log.exists()


def test_tag_based_redaction_plugs_in_as_a_redactor(tmp_path, monkeypatch):
    s, store = setup(tmp_path)
    seen = []
    monkeypatch.setitem(retention.REDACTORS, "Workspace tool result(s)", lambda st, cutoff: seen.append(cutoff) or 3)
    now = 1_800_000_000.0
    report = retention.purge(store, s, now)
    assert seen == [now - 30 * DAY] and report.redacted == {"Workspace tool result(s)": 3}
    assert "3 Workspace tool result(s)" in report.line()
