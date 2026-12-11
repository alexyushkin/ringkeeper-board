"""Phone notifications: what goes to ntfy, and that a failed send never stops a debate. No real network."""

import json

import pytest

from board import notify
from board.notify import LogNotifier, Notifiers, NtfyNotifier


class Capture:
    def __init__(self, fail: bool = False):
        self.calls, self.fail = [], fail

    def __call__(self, data: bytes, headers: dict) -> None:
        if self.fail:
            raise OSError("network is down")
        self.calls.append((json.loads(data), headers))


def test_done_message_opens_the_board(tmp_path):
    post = Capture()
    NtfyNotifier("https://ntfy.example/", "rb-abc", post=post).send(
        "Debate done: Spring pricing — flat or tiered?", "Go flat at $149.", link="https://board.example/d/d1")
    msg, headers = post.calls[0]
    assert msg["topic"] == "rb-abc" and msg["title"].endswith("flat or tiered?")  # any characters are fine
    assert msg["click"] == "https://board.example/d/d1" and msg["priority"] == 3
    assert msg["actions"][0]["url"] == "https://board.example/d/d1"
    assert headers["Content-Type"] == "application/json" and "Authorization" not in headers


def test_paused_is_urgent_and_a_token_is_sent_when_set():
    post = Capture()
    NtfyNotifier("https://ntfy.example", "t", token="tk_1", post=post).send("Debate paused: x", "Fix it", urgent=True)
    msg, headers = post.calls[0]
    assert msg["priority"] == 4 and msg["tags"] == ["warning"] and headers["Authorization"] == "Bearer tk_1"


def test_long_messages_are_cut():
    msg = NtfyNotifier("https://n", "t").payload("s" * 500, "b" * 9000, None, False)
    assert len(msg["title"]) == 250 and len(msg["message"]) == 3500 and "click" not in msg


def test_a_failed_push_is_logged_and_then_raised_so_the_outbox_retries(tmp_path, capsys):
    log = LogNotifier(tmp_path / "n.log", echo=False)
    both = Notifiers(log, NtfyNotifier("https://n", "t", post=Capture(fail=True)), log=log)
    with pytest.raises(RuntimeError, match="network is down"):
        both.send("Debate done: x", "body", link="https://board.example/d/d1")
    assert log.sent[0] == ("Debate done: x", "body\n\nhttps://board.example/d/d1")
    assert log.sent[1][0] == "Notification not sent" and "network is down" in log.sent[1][1]
    assert "Could not send" in capsys.readouterr().out


def test_build_adds_the_phone_only_when_a_topic_is_set(env):
    assert len(notify.build(env.settings, echo=False).notifiers) == 1
    env.settings.ntfy_topic = "rb-secret"
    n = notify.build(env.settings, echo=False)
    assert isinstance(n.notifiers[1], NtfyNotifier) and n.notifiers[1].server == "https://ntfy.sh"
