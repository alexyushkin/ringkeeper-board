"""How long the board keeps what could hold Google Workspace content, and the daily job that enforces it.

Google's Workspace AI Tools Addendum (https://workspace.google.com/terms/ai-tools/, effective Feb 1, 2027) limits what
agents may keep from Workspace. The board reads it cautiously: anything that could hold Gmail, Drive or Calendar
content the debaters fetched through Ringkeeper (transcripts, tool results, saved contexts) counts, for at most 30
days. See docs/WORKSPACE.md.

The daily job:
- deletes the raw CLI logs (debates/<id>/logs/*) older than the retention period, whatever they contain: they hold
  every tool result word for word;
- deletes board-file backups (board.before-v6-*.db and the like) older than it;
- runs each redactor in REDACTORS. Redacting Workspace content inside transcripts and tool results needs to know
  which results came from Workspace: Ringkeeper will tag each tool result with its source ("ringkeeper/source": client,
  connection, product, workspace). Until those tags exist, there are no redactors, and nothing a person wrote is ever
  deleted by this job.

The cloud board has the same job in cloud/src/core.ts (dailyRetention). Change both together."""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from board.config import Settings
from board.store import Store

MAX_DAYS = 30  # the most the board keeps Workspace-derived content; a lower setting is fine
DAY = 24 * 3600
BACKUP = re.compile(r"\.before-v\d+-\d{8}-\d{6}$")


@dataclass
class Report:
    logs: int = 0
    backups: int = 0
    redacted: dict[str, int] = field(default_factory=dict)

    def line(self) -> str:
        parts = [f"{self.logs} raw CLI log(s)", f"{self.backups} old board backup(s)"]
        parts += [f"{n} {what}" for what, n in self.redacted.items()]
        return "Daily clean-up: removed " + ", ".join(parts) + "."


# A redactor gets the store and the cutoff (a time: everything older may be redacted) and returns how many records it
# changed. The tag-based Workspace redaction plugs in here once Ringkeeper's tool results carry their source.
Redactor = Callable[[Store, float], int]
REDACTORS: dict[str, Redactor] = {}


def days(s: Settings) -> int:
    return max(1, min(s.retention_days, MAX_DAYS))


def _old_files(paths, cutoff: float) -> list[Path]:
    out = []
    for p in paths:
        try:
            if p.is_file() and p.stat().st_mtime < cutoff:
                out.append(p)
        except OSError:
            continue
    return out


def purge(store: Store, s: Settings, now: float | None = None) -> Report:
    """One run of the clean-up. Safe to run any number of times."""
    now = time.time() if now is None else now
    cutoff = now - days(s) * DAY
    report = Report()
    for p in _old_files(s.debates_dir.glob("*/logs/*"), cutoff):
        try:
            p.unlink()
            report.logs += 1
        except OSError as e:
            print(f"Could not remove the old log {p.name}: {e}", flush=True)
    db = s.db_path
    backups = [p for p in db.parent.glob(f"{db.stem}.before-v*{db.suffix}") if BACKUP.search(p.stem)]
    for p in _old_files(backups, cutoff):
        try:
            p.unlink()
            report.backups += 1
        except OSError as e:
            print(f"Could not remove the old backup {p.name}: {e}", flush=True)
    for what, redact in REDACTORS.items():
        report.redacted[what] = redact(store, cutoff)
    return report


def maybe_run(store: Store, s: Settings, now: float | None = None) -> Report | None:
    """Run the clean-up once a day: the first call after the day's run is due. Returns the report when it ran."""
    now = time.time() if now is None else now
    last = store.meta_value("retention_last_run")
    if last is not None and now - float(last) < DAY:
        return None
    store.set_meta_value("retention_last_run", repr(now))
    report = purge(store, s, now)
    if report.logs or report.backups or any(report.redacted.values()):
        print(report.line(), flush=True)
    return report
