"""Tell the user when something needs them. M1 writes to a log file and the console; email and
ntfy arrive with the web page (M3)."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Protocol


class Notifier(Protocol):
    def send(self, subject: str, body: str) -> None: ...


class LogNotifier:
    def __init__(self, path: Path, echo: bool = True):
        self.path = path
        self.echo = echo
        self.sent: list[tuple[str, str]] = []

    def send(self, subject: str, body: str) -> None:
        self.sent.append((subject, body))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        with self.path.open("a", encoding="utf-8") as f:
            f.write(f"[{stamp}] {subject}\n{body}\n\n")
        if self.echo:
            print(f"\n*** {subject}\n{body}\n", flush=True)
