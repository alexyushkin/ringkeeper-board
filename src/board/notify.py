"""Tell the user when something needs them: a debate is done, or it paused and needs a fix.

Every message goes to data/notifications.log. With BOARD_NTFY_TOPIC set it also goes to the ntfy
phone app (free, no account: https://ntfy.sh). The topic name works like a password, so the board
uses a long random one. A notification that fails to send is logged and never stops a debate."""

from __future__ import annotations

import json
import time
import urllib.request
from pathlib import Path
from typing import Protocol

from board.config import Settings


class Notifier(Protocol):
    def send(self, subject: str, body: str, link: str | None = None, urgent: bool = False) -> None: ...


class LogNotifier:
    name = "log"

    def __init__(self, path: Path, echo: bool = True):
        self.path = path
        self.echo = echo
        self.sent: list[tuple[str, str]] = []

    def send(self, subject: str, body: str, link: str | None = None, urgent: bool = False) -> None:
        text = f"{body}\n\n{link}" if link else body
        self.sent.append((subject, text))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        with self.path.open("a", encoding="utf-8") as f:
            f.write(f"[{stamp}] {subject}\n{text}\n\n")
        if self.echo:
            print(f"\n*** {subject}\n{text}\n", flush=True)


class NtfyNotifier:
    """Push to the ntfy app. Uses JSON publishing, so titles and text can hold any characters."""

    name = "phone"

    def __init__(self, server: str, topic: str, token: str | None = None, timeout: float = 15, post=None):
        self.server = server.rstrip("/")
        self.topic = topic
        self.token = token
        self.timeout = timeout
        self.post = post or self._post

    def payload(self, subject: str, body: str, link: str | None, urgent: bool) -> dict:
        msg = {"topic": self.topic, "title": subject[:250], "message": (body.strip() or subject)[:3500],
               "tags": ["warning"] if urgent else ["speech_balloon"], "priority": 4 if urgent else 3}
        if link:
            msg["click"] = link
            msg["actions"] = [{"action": "view", "label": "Open the board", "url": link}]
        return msg

    def _post(self, data: bytes, headers: dict) -> None:
        req = urllib.request.Request(self.server, data=data, headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=self.timeout) as r:
            r.read()

    def send(self, subject: str, body: str, link: str | None = None, urgent: bool = False) -> None:
        headers = {"Content-Type": "application/json", "User-Agent": "ringkeeper-board"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        self.post(json.dumps(self.payload(subject, body, link, urgent)).encode("utf-8"), headers)


class Notifiers:
    """Send to every notifier; one failing never stops the others or the debate."""

    def __init__(self, *notifiers, log: LogNotifier | None = None):
        self.notifiers = [n for n in notifiers if n is not None]
        self.log = log

    @property
    def sent(self) -> list[tuple[str, str]]:
        return self.log.sent if self.log else []

    def send(self, subject: str, body: str, link: str | None = None, urgent: bool = False) -> None:
        """Send to every notifier; one failing never stops the others. Raises afterwards if a phone push failed,
        so the board's outbox keeps the message and tries again later."""
        _, problems = self.send_each(subject, body, link, urgent)
        if problems:
            raise RuntimeError("; ".join(problems))

    def send_each(self, subject: str, body: str, link: str | None = None, urgent: bool = False,
                  skip: set[str] | frozenset[str] = frozenset()) -> tuple[list[str], list[str]]:
        """Send to every notifier not in `skip`. Returns the names that got it and the problems, so a retry goes
        only to the ones that failed and nobody gets the same message twice."""
        sent, problems = [], []
        for n in self.notifiers:
            name = notifier_name(n)
            if name in skip:
                continue
            try:
                n.send(subject, body, link, urgent)
                sent.append(name)
            except Exception as e:
                problem = f"Could not send the notification '{subject}' ({type(n).__name__}): {e}"
                print(problem, flush=True)
                problems.append(problem)
                if self.log and n is not self.log:
                    self.log.send("Notification not sent", problem)
        return sent, problems


def notifier_name(n) -> str:
    return getattr(n, "name", None) or type(n).__name__


def build(s: Settings, echo: bool = True) -> Notifiers:
    log = LogNotifier(s.data_dir / "notifications.log", echo=echo)
    push = NtfyNotifier(s.ntfy_server, s.ntfy_topic, s.ntfy_token) if s.ntfy_topic else None
    return Notifiers(log, push, log=log)
