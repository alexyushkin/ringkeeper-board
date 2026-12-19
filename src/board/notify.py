"""Tell the user when something needs them: a debate is done, or it paused and needs a fix.

Every message goes to data/notifications.log. With BOARD_NTFY_TOPIC set it also goes to the ntfy
phone app (free, no account: https://ntfy.sh). The topic name works like a password, so the board
uses a long random one. A notification that fails to send is logged and never stops a debate."""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Protocol

from board.config import Settings


def status_text(status: str, more: str = "") -> str:
    """A notification's whole body: the status in plain words, never a quote from the session (it may hold Google
    Workspace content, which stays on the board). The title and the link to the board page go with it."""
    return f"Status: {status}." + (f" {more}" if more else "")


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

    def __init__(self, *notifiers, log: LogNotifier | None = None, email: EmailSender | None = None,
                 webhook: WebhookSender | None = None):
        self.notifiers = [n for n in notifiers if n is not None]
        self.log = log
        self.email = email  # team rooms' email to one person; None when the board has no SMTP settings
        self.webhook = webhook  # the done webhook; None without BOARD_WEBHOOK_URL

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


class EmailSender:
    """Email to one person through any SMTP server. Messages hold only the board's own words and a link: never a
    comment, a turn or anything else from a session. The SMTP password is never logged or put in an error."""

    def __init__(self, host: str, port: int = 587, user: str | None = None, password: str | None = None,
                 sender: str | None = None, security: str = "starttls", timeout: float = 20):
        self.host, self.port, self.user, self.password = host, port, user, password
        self.sender = sender or user or "ringkeeper-board@localhost"
        self.security, self.timeout = security, timeout

    def send(self, to: str, subject: str, body: str, link: str | None = None) -> None:
        import smtplib
        import ssl
        from email.message import EmailMessage

        msg = EmailMessage()
        msg["From"], msg["To"], msg["Subject"] = self.sender, to, subject[:200]
        msg.set_content(f"{body}\n\n{link}\n" if link else f"{body}\n")
        try:
            if self.security == "ssl":
                server = smtplib.SMTP_SSL(self.host, self.port, timeout=self.timeout, context=ssl.create_default_context())
            else:
                server = smtplib.SMTP(self.host, self.port, timeout=self.timeout)
            with server:
                if self.security == "starttls":
                    server.starttls(context=ssl.create_default_context())
                if self.user and self.password:
                    server.login(self.user, self.password)
                server.send_message(msg)
        except smtplib.SMTPAuthenticationError:
            raise RuntimeError(f"The email server {self.host} refused the sign-in. Check BOARD_SMTP_USER and "
                               "BOARD_SMTP_PASSWORD.") from None
        except (OSError, smtplib.SMTPException) as e:
            raise RuntimeError(f"Could not send email through {self.host}:{self.port} ({type(e).__name__}). Check "
                               "the BOARD_SMTP_ settings.") from None


def build_email(s: Settings) -> EmailSender | None:
    if not s.smtp_host:
        return None
    return EmailSender(s.smtp_host, s.smtp_port, s.smtp_user, s.smtp_password, s.smtp_from, s.smtp_security)


WEBHOOK_GIVE_UP = 24  # tries (about a day, with the outbox's back-off) before a webhook is dropped


class WebhookSender:
    """POST a small JSON message to one URL when a debate or task session is done. The fields fit OpenClaw's
    /hooks/agent (message, name, idempotencyKey; extra fields such as channel and to come from
    BOARD_WEBHOOK_FIELDS) and any other receiver can read event, debate_id and link. The token is never logged or
    put in an error."""

    name = "webhook"

    def __init__(self, url: str, token: str | None = None, fields: dict | None = None, timeout: float = 15, post=None):
        self.url, self.token, self.fields, self.timeout = url, token, dict(fields or {}), timeout
        self.post = post or self._post

    def payload(self, item: dict) -> dict:
        key = item.get("key") or ""
        event = "tasks_done" if key.startswith("webhook:tasks_done:") else "debate_done"
        body = {**self.fields, "message": item["body"], "name": "Ringkeeper Board", "idempotencyKey": key[:200],
                "event": event, "debate_id": item.get("debate_id") or "", "subject": item["subject"],
                "link": item.get("link") or ""}
        return body

    def _post(self, data: bytes, headers: dict) -> None:
        req = urllib.request.Request(self.url, data=data, headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=self.timeout) as r:
            r.read()

    def send(self, item: dict) -> None:
        headers = {"Content-Type": "application/json", "User-Agent": "ringkeeper-board"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        try:
            self.post(json.dumps(self.payload(item)).encode("utf-8"), headers)
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"The webhook answered {e.code}. Check BOARD_WEBHOOK_URL and BOARD_WEBHOOK_TOKEN.") from None
        except (OSError, ValueError) as e:
            raise RuntimeError(f"Could not reach the webhook ({type(e).__name__}). Check BOARD_WEBHOOK_URL.") from None


def queue_webhook(store, s: Settings, d, key: str, subject: str, status: str, link: str, c=None) -> None:
    """Queue the done webhook with the notification that marks the session done, when a webhook is set up."""
    if not s.webhook_url:
        return
    message = (f"Ringkeeper Board: {subject}. {status} Its id is {d.id}: an agent with a board key can read the "
               f"result with get_conclusion (debate_id \"{d.id}\"). {link}")
    store.enqueue(d.id, f"webhook:{key}", subject, message, link=link, c=c, channel="webhook")


def notifier_name(n) -> str:
    return getattr(n, "name", None) or type(n).__name__


def build(s: Settings, echo: bool = True) -> Notifiers:
    log = LogNotifier(s.data_dir / "notifications.log", echo=echo)
    push = NtfyNotifier(s.ntfy_server, s.ntfy_topic, s.ntfy_token) if s.ntfy_topic else None
    hook = WebhookSender(s.webhook_url, s.webhook_token, s.webhook_fields) if s.webhook_url else None
    return Notifiers(log, push, log=log, email=build_email(s), webhook=hook)
