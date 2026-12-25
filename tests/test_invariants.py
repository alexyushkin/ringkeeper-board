"""Handoff invariants on the Python board, from the shared scenarios in shared/scenarios.json (the cloud board
runs the same file). Fake CLIs only: no test ever spends subscription usage.

After every scenario, on top of its own checks:
- each finished result reached each seat at most once, and only seats of its own debate;
- the "done" notification went out at most once per debate;
- no status change ever went straight from paused, waiting or stopped to done (or out of stopped);
- no write was allowed without a grant that was live at the check and matches its client id, connection id,
  environment and action (and, once-only, the arguments); a once-only grant allowed one write; a connection only
  wrote in the environment the board had accepted for it; every block quotes each approval and revocation;
- team rooms: every grant was made by the Owner or by an Approver of the session's client, never by a comment; no
  email quotes a comment or a turn;
- who can direct a seat: no seat was handed a message while it was held for it.

Team-room steps drive the real web routes in-process (an ASGI request, no network), as the Owner or a teammate.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import random
import re
import sys
import threading
import time
from pathlib import Path
from urllib.parse import urlencode

import pytest

from board import approvals, debates, live, seats, tasks, team, tools, transitions
from board.agents import ClaudeAgent, CodexAgent
from board.config import Settings
from board.grants import approved_line, env_mismatch, revoked_line
from board.notify import LogNotifier
from board.runner import Runner
from board.auth import Sessions
from board.store import DELIVERY_NOTIFY, OWNER_ID, Store
from conftest import FAKE, GOOD_BRIEF, Clock
from older import WORKS, before_tasks, change_settings

ROOT = Path(__file__).resolve().parent.parent
SHARED = json.loads((ROOT / "shared" / "scenarios.json").read_text(encoding="utf-8"))
TEXTS = SHARED["texts"]
CLIENT = SHARED.get("client", {"id": "", "name": ""})
CONNECTIONS = SHARED.get("connections", {})


def canonical(v) -> str:
    """Canonical JSON (keys sorted, no spaces), as Ringkeeper Connect hashes a call's arguments."""
    return json.dumps(v, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def args_hash(args) -> str:
    return hashlib.sha256(canonical(args or {}).encode()).hexdigest()


SWITCHES = {"gives_out_work": "gives_work", "must_pass_results": "must_pass", "sees_every_version": "sees_every_version",
            "runs_on_its_own": "runs_headless"}


def switches_of(step: dict) -> dict:
    return {SWITCHES[k]: v for k, v in (step.get("switches") or {}).items()}


CASES = [(sc, run) for sc in SHARED["scenarios"] if "python" in sc["boards"] for run in range(sc.get("repeat", 1))]

NEVER = transitions.never_pairs()


class TickingClock(Clock):
    """Moves a millisecond every time it is read, so a write and a revocation are always ordered."""

    def __init__(self):
        super().__init__()
        self._lock = threading.Lock()

    def __call__(self) -> float:
        with self._lock:
            self.t += 0.001
            return self.t


def gateway_with_a_write():
    """A fake Ringkeeper gateway with one write tool, which must never be forwarded from a background debate."""
    from mcp.server.mcpserver import MCPServer
    from mcp_types import ToolAnnotations

    gw = MCPServer("fake-orders")

    @gw.tool(annotations=ToolAnnotations(readOnlyHint=False))
    def update_records(note: str = "") -> str:
        """Change order records."""
        raise AssertionError("a background debate's write was forwarded")

    return gw


class Board:
    """One board on a fresh database, driven the way the chats, the web page and the runner loop drive it."""

    def __init__(self, tmp: Path, seed: int, rounds: bool = True):
        """rounds: without them a task session here is one from before rounds, and must end with its last task."""
        self.tmp, self.rng, self.rounds = tmp, random.Random(seed), rounds
        self.clock = TickingClock()
        self.script_file, self.calls = tmp / "script.json", tmp / "calls.jsonl"
        self.script_file.write_text(json.dumps({"claude": [], "codex": []}))
        self.settings = Settings(data_dir=tmp / "data", turn_interval=0, turn_timeout=30,
                                 claude_bin=[sys.executable, str(FAKE), "claude"],
                                 codex_bin=[sys.executable, str(FAKE), "codex"], public_url="https://board.example",
                                 password="board-test-password")
        self.sent: list[tuple[str, str]] = []  # every notification that went out, across restarts
        self.status_changes: list[tuple[str, str, str]] = []
        self.seats: dict[str, dict] = {}
        self.workers: dict[str, dict] = {}  # the worker program: its key and the step it was last given
        self.debates: dict[str, str] = {}  # opening seat label -> debate id
        self.down = False
        self.transcript_failures = 0
        self.emails: list[tuple[str, str, str]] = []  # (to, subject, body) of every team email that went out
        self.cookies: dict[str, str] = {}  # web sessions: "owner", or a teammate's label
        self.links: dict[str, str] = {}  # each person's latest invite link
        self.start()

    def start(self) -> None:
        self.store = Store(self.settings.db_path, clock=self.clock)
        notifier = LogNotifier(self.settings.data_dir / "notifications.log", echo=False)
        board = self

        class FakeEmail:
            def send(self, to, subject, body, link=None):
                board.emails.append((to, subject, body))

        class Recording:
            email = FakeEmail()

            def send(self, subject, body, link=None, urgent=False):
                if board.down:
                    raise ConnectionError("the phone service is down")
                notifier.send(subject, body, link, urgent)
                board.sent.append((subject, body))

        self.runner = Runner(self.store, self.settings,
                             {"claude": ClaudeAgent(self.settings, clock=self.clock),
                              "gpt": CodexAgent(self.settings, clock=self.clock)},
                             Recording(), clock=self.clock, sleep=self.clock.sleep)
        real_write = self.runner.write_transcript

        def write(debate_id):
            if self.transcript_failures > 0:
                self.transcript_failures -= 1
                raise OSError("the disk is full")
            return real_write(debate_id)

        self.runner.write_transcript = write
        real_transition = self.store.transition

        def transition(debate_id, trigger, to=None, **kw):
            before = self.store.status_of(debate_id, kw.get("c"))
            after = real_transition(debate_id, trigger, to, **kw)
            self.status_changes.append((debate_id, before, after))
            return after

        self.store.transition = transition
        self.runner.on_start()  # what the board does when it starts
        from board.server import build_app

        self.app = build_app(self.store, self.settings, self.runner)
        self.cookies["owner"] = Sessions(self.settings.data_dir / "session.key").make(OWNER_ID)

    # --- the web page, in-process -----------------------------------------------------------------

    def path(self, raw: str) -> str:
        """Fill in {A} (a debate), {pending:A} and {grant:A} (its newest waiting or granted write; {pending:} for
        one outside any debate), {client:Name}, {user:label} and {context:Name}."""
        def one(m):
            kind, _, arg = m.group(1).partition(":") if ":" in m.group(1) else ("", "", m.group(1))
            if not kind:
                return self.debates[arg]
            if kind in ("pending", "grant"):
                debate_id = self.debates.get(arg, "")
                want = "pending" if kind == "pending" else "granted"
                gs = [g for g in self.store.grants(writes=True) if g.debate_id == debate_id and g.state == want]
                assert gs, f"no {want} write for {arg!r}"
                return str(gs[-1].id)
            if kind == "client":
                return str(self.store.client_for_name(arg))
            if kind == "user":
                return str(self.store.user_by_email(f"{arg}@example.com")["id"])
            if kind == "context":
                return str(next(c.id for c in self.store.scoped(OWNER_ID).list_contexts() if c.name == arg))
            raise AssertionError(raw)
        return re.sub(r"\{([^}]*)\}", one, raw)

    def web(self, who: str, method: str, path: str, form: dict | None = None) -> tuple[int, str, dict]:
        """One request to the board's web routes, as `who` (their session cookie), without a network."""
        body = urlencode(form or {}, doseq=True).encode()
        headers = [(b"host", b"board.example"), (b"content-type", b"application/x-www-form-urlencoded"),
                   (b"content-length", str(len(body)).encode())]
        if who in self.cookies:
            headers.append((b"cookie", f"board_session={self.cookies[who]}".encode()))
        scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": method,
                 "scheme": "https", "path": path, "raw_path": path.encode(), "query_string": b"", "root_path": "",
                 "headers": headers, "client": ("127.0.0.1", 1), "server": ("board.example", 443)}
        out = {"status": 0, "headers": [], "body": b""}
        sent = {"done": False}

        async def receive():
            if sent["done"]:
                return {"type": "http.disconnect"}
            sent["done"] = True
            return {"type": "http.request", "body": body, "more_body": False}

        async def send(msg):
            if msg["type"] == "http.response.start":
                out["status"], out["headers"] = msg["status"], msg.get("headers", [])
            elif msg["type"] == "http.response.body":
                out["body"] += msg.get("body", b"")

        asyncio.run(self.app(scope, receive, send))
        hdrs = {}
        for k, v in out["headers"]:
            hdrs.setdefault(k.decode().lower(), []).append(v.decode())
        for cookie in hdrs.get("set-cookie", []):
            m = re.match(r"board_session=([^;]*)", cookie)
            if m and m.group(1):
                self.cookies[who] = m.group(1)
        return out["status"], out["body"].decode("utf-8", "replace"), hdrs

    def web_step(self, step: dict) -> str:
        who = (step.get("web") or step.get("comment") or step.get("accept") or step.get("send_on") or step.get("by")
               or "owner")
        if "comment" in step:
            method, path, form = "POST", f"/d/{{{step['debate']}}}/comment", {"text": TEXTS.get(step["text"], step["text"])}
        elif "accept" in step:
            method, path, form = "POST", f"/join/{self.links[who]}", {}
        elif "direct" in step:  # who can direct a seat, and Send it on, as the page's buttons send them
            people = [self.path(f"{{user:{p}}}") for p in step.get("people", [])]
            method, path = "POST", f"/d/{{{step['direct']}}}/seat/{self.key_of(step['direct'], step['seat'])}/direct"
            form = {"mode": step["mode"], "person": people}
        elif "send_on" in step:
            said = next(c for c in self.store.comments(self.debates[step["debate"]])
                        if c.author_id is not None and step["text"] in c.text)
            method, path = "POST", f"/d/{{{step['debate']}}}/comment/{said.id}/send"
            form = {"seat": self.key_of(step["debate"], step["seat"])}
        else:
            method, path, form = step.get("method", "GET"), step["path"], step.get("form")
        status, body, hdrs = self.web(who, method, self.path(path), form)
        if step.get("expect_signed_out"):  # this board sends a signed-out visitor to the sign-in page
            assert status == 303 and hdrs.get("location", [""])[0].startswith("/login"), (step, status, hdrs)
        elif "expect_status" in step:
            assert status == step["expect_status"], (step, status, body[:600])
        elif status >= 400:
            raise AssertionError(f"{step} answered {status}: {body[:600]}")
        for words in step.get("expect_text", []):
            assert words in body, (step, words, body[:2000])
        for words in step.get("expect_no_text", []):
            assert words not in body, (step, words)
        return body

    def key_of(self, debate: str, label: str) -> str:
        return next(k for k, x in self.store.bot_seats(self.debates[debate]).items() if x.label == label)

    def invite(self, step: dict) -> str:
        label = step["invite"]
        cid = self.store.client_for_name(step["client"])
        status, body, _ = self.web("owner", "POST", f"/team/{cid}/invite",
                                   {"name": step.get("name", label.title()), "email": f"{label}@example.com",
                                    "role": step["role"]})
        assert status == 200, (status, body[:600])
        self.links[label] = re.search(r"/join/([A-Za-z0-9_-]+)", body).group(1)
        if step.get("accept", True):
            status, body, _ = self.web(label, "POST", f"/join/{self.links[label]}")
            assert status == 303, (status, body[:600])
        return body

    # --- one step of a scenario -----------------------------------------------------------------

    def do(self, step: dict) -> None:
        if "parallel" in step:
            errors: list[BaseException] = []

            def run(sub):
                time.sleep(self.rng.uniform(0, 0.05) + sub.get("delay_ms", 0) / 1000)
                try:
                    self.do(sub)
                except BaseException as e:  # noqa: BLE001  (reported below)
                    errors.append(e)

            threads = [threading.Thread(target=run, args=(sub,)) for sub in step["parallel"]]
            for t in threads:
                t.start()
            for t in threads:
                t.join(60)
            if errors:
                raise errors[0]
            return
        if "expect" in step and isinstance(step["expect"], dict):
            return self.check(step["expect"])
        text, error = None, None
        try:
            text = self.act(step)
        except (debates.DebateError, transitions.TransitionRefused, approvals.ApprovalError) as e:
            error = str(e)
        self.runner.flush_outbox()  # what the runner loop does every few seconds
        if "expect_error" in step:
            assert error and step["expect_error"].lower() in error.lower(), (step, error, text)
        elif error and not step.get("may_fail"):
            raise AssertionError(f"{step} was refused: {error}")
        if "expect" in step and isinstance(step["expect"], str):
            assert text and step["expect"] in text, (step, text)
        if "expect_not" in step:
            assert text is not None and step["expect_not"] not in text, (step, text)
        for words in step.get("expect_also", []):
            assert text and words in text, (step, words, text)

    def act(self, step: dict) -> str | None:
        s, store = self.settings, self.store
        if "invite" in step:
            return self.invite(step)
        if any(k in step for k in ("web", "comment", "accept", "direct", "send_on")):
            return self.web_step(step)
        if "reads" in step:
            # Everything the board gives this seat: its turn or wait, the status, the files list, the running sessions.
            from board import files

            seat = self.seats[step["reads"]]
            return "\n".join([
                asyncio.run(live.wait_for_turn(store, s, seat["app"], seat["debate"], wait=0, poll=0.01,
                                               handle=seat["handle"])),
                tools.get_status(store, s, seat["debate"]),
                files.list_files(store, seat["debate"], "", seat["handle"]),
                tools.list_debates(store, s, None)])
        if "read_context" in step:
            return tools.read_context(store, s, step["read_context"])
        if "as_me" in step:
            seat = self.seats[step["as_me"]]
            return seats.post_as_me(store, s, seat["app"], seat["debate"], seat["handle"], step["words"],
                                    step.get("to", ""))
        if "comments_burst" in step:
            for i in range(step["comments_burst"]):
                self.clock.t += 1
                self.web_step({"comment": step["by"], "debate": step["debate"], "text": f"{step['text']} {i + 1}"})
            return None
        if "interval_minutes" in step:
            s.turn_interval = step["interval_minutes"] * 60
            return None
        if "cli" in step:
            self.script_file.write_text(json.dumps({"claude": step["cli"].get("claude", []),
                                                    "codex": step["cli"].get("codex", [])}))
            return None
        if "open" in step:
            label = step["open"]
            text = tools.open_debate(store, s, title=f"Debate {label}", brief=GOOD_BRIEF, documents=None, invite=None,
                                     focus="", max_rounds=step.get("rounds"), mode=step["mode"],
                                     client=step.get("client"),
                                     caller_app=step["app"], project=step.get("project", ""),
                                     chat=step.get("chat", ""), notifier=self.runner.notifier,
                                     other_app=step.get("other_app", ""), other_label=step.get("other_label", ""))
            debate_id = re.search(r"(d[0-9a-f]{8}) started", text).group(1)
            self.debates[label] = debate_id
            self.seats[label] = {"debate": debate_id, "app": step["app"], "handle": self.handle_in(text)}
            if not self.rounds:
                with store.tx() as c:
                    change_settings(c, rounds=None)
            return text
        if "join" in step:
            label = step["join"]
            debate_id = self.debates[step["debate"]]
            text = live.join(store, s, step["app"], debate_id, step.get("project", ""), step.get("chat", ""),
                             seat=step.get("seat", ""))
            self.seats[label] = {"debate": debate_id, "app": step["app"], "handle": self.handle_in(text)}
            return text
        if "post" in step or "wait" in step or "get_conclusion" in step:
            label = step.get("post") or step.get("wait") or step.get("get_conclusion")
            seat = self.seats[label]
            debate_id = self.debates[step["debate"]] if "debate" in step else seat["debate"]
            if "post" in step:
                def post(text):
                    return live.post_turn(store, s, self.runner, seat["app"], debate_id, text, handle=seat["handle"])

                said = post(TEXTS[step["text"]])
                # With rounds, the lead's test follows the last task and finds nothing wrong (test_rounds.py has the rest).
                return post(WORKS) if "next you test the real product" in said else said
            if "wait" in step:
                return asyncio.run(live.wait_for_turn(store, s, seat["app"], debate_id, wait=step.get("wait_seconds", 0),
                                                      poll=0.01, handle=seat["handle"]))
            return tools.get_conclusion(store, s, debate_id, seat["handle"])
        if "add_seat" in step:
            seat = self.seats[step["add_seat"]]
            return seats.add_seat(store, s, seat["app"], seat["debate"], seat["handle"], app=step["app"],
                                  label=step["label"], job=step.get("job", ""), switches=switches_of(step),
                                  person=step.get("person", ""), users_words=step["users_words"])
        if "set_seat_job" in step:
            seat = self.seats[step["set_seat_job"]]
            return seats.set_seat_job(store, s, seat["app"], seat["debate"], seat["handle"], step["seat"],
                                      step.get("job"), switches_of(step), step["users_words"],
                                      step.get("who_can_direct", ""))
        if "set_my_job" in step:
            seat = self.seats[step["set_my_job"]]
            return seats.set_my_job(store, s, seat["app"], seat["debate"], seat["handle"], step.get("job", ""),
                                    step.get("who_can_direct", ""))
        if "worker_key" in step:
            from board import worker_seats

            debate_id = self.debates[step["debate"]]
            seat = next(x for x in store.seats(debate_id).values() if x.label == step["seat"])
            key = worker_seats.make_key(team.debate_access(store, OWNER_ID, debate_id), debate_id, seat.key)
            self.workers[step["worker_key"]] = {"key": key, "step": ""}
            return None
        if "worker_next" in step or "worker_post" in step:
            from board import worker_seats

            w = self.workers[step.get("worker_next") or step.get("worker_post")]
            st, row = worker_seats.for_key(store, w["key"])
            if "worker_next" in step:
                got = worker_seats.worker_next(st, row, step["pc"], {"state": step.get("state"),
                                                                     "have": w["step"] if step.get("have") else ""})
                w["step"] = got.get("step") or w["step"]
                return f"{got['state']}: {got.get('reason') or got.get('turn') or ''}"
            got = worker_seats.worker_post(st, s, self.runner, row, step["pc"], w["step"], TEXTS[step["text"]])
            return f"{got['status']}: {got['message']}"
        if "share" in step:
            # share_file from the named chat: a text file, by name, into its session.
            from board import files
            from board.files import Limits

            seat = self.seats[step["share"]]
            return files.share_file(store, seat["app"], limits=Limits(5 * 1024 * 1024, 1024 * 1024 * 1024),
                                    debate_id=seat["debate"], handle=seat["handle"], name=step["name"],
                                    text=TEXTS.get(step["text"], step["text"]))
        if "accept_anyway" in step or "send_back" in step or "page_check" in step:
            debate_id = self.debates[step.get("accept_anyway") or step.get("send_back") or step.get("page_check")]
            a = team.debate_access(store, OWNER_ID, debate_id)
            if "page_check" in step:
                return seats.page_check_as(store, s, a, debate_id, step["verdict"], step["notes"], step.get("changes", ""))
            fn = seats.page_accept_anyway if "accept_anyway" in step else seats.page_send_back
            fn(store, a, debate_id, step.get("note", ""))
            return None
        if "board" in step:
            assert step["board"] == "live_only", step
            s.live_only = True  # the desktop app: the user's chats take every turn
            return None
        if "migrate" in step:
            self.back_to_v7()
            return None
        if "extend" in step:
            return tools.extend_debate(store, s, self.debates[step["extend"]], step.get("rounds", 1), step.get("note", ""))
        for name, fn in (("pause", debates.pause), ("resume", debates.resume), ("stop", debates.stop),
                         ("finalize_now", debates.finalize_now)):
            if name in step:
                fn(store, self.debates[step[name]])
                return None
        if "approve" in step or "decline" in step:
            tasks.decide(store, self.debates[step.get("approve") or step.get("decline")], "approve" in step)
            return None
        if "write" in step:
            # A fake Ringkeeper Connect in board_grant mode: it asks the board, and an allowed check is a write that ran.
            connection = {"id": step["connection"], "name": CONNECTIONS.get(step["connection"], step["connection"])}
            if step.get("env"):
                connection["env"] = step["env"]
            answer, _ = approvals.check_write(store, s.public_url, {
                "client": step.get("client", CLIENT), "connection": connection, "action": step["action"],
                "args_hash": args_hash(step.get("args")), "arguments_summary": canonical(step.get("args") or {}),
                "purpose": step.get("purpose"), "scope": step.get("scope"),
                "debate_id": self.debates.get(step.get("debate", ""), "")})
            if step.get("no_grant"):
                assert (answer["allowed"], answer["grant_id"]) == (False, None), (step, answer)
            # After a write that ran, Connect reports how it went; a blocked one has nothing to report.
            if answer["allowed"]:
                got = approvals.report_result(store, answer["check_id"], "failed" if step.get("fails") else "ok",
                                              step.get("fails", ""))
                assert got == "recorded", got
            else:
                assert approvals.report_result(store, answer["check_id"], "ok", "") == "not_allowed"
            return answer["message"]
        if "approve_write" in step or "decline_write" in step:
            g = self.pending_write(self.debates.get(step.get("approve_write") or step.get("decline_write"), ""), step)
            approvals.decide_write(store, g.id, "approve_write" in step, step.get("scope", "once"), step.get("note", ""))
            return None
        if "revoke" in step:
            debate_id = self.debates.get(step["revoke"], "")
            mine = [x for x in store.grants(writes=True) if x.debate_id == debate_id and x.state == "granted"
                    and x.connection == step["connection"] and x.environment == step.get("env", "production")
                    and x.action == step["action"]]
            # The approval still in force, when there is one (an older one-time approval may be used up).
            g = next((x for x in mine if x.revoked_at is None and not (x.scope == "once" and x.used_at is not None)),
                     mine[0] if mine else None)
            assert g, f"no approval to revoke: {step}"
            approvals.revoke(store, g.id)
            return None
        if "save_context" in step:
            return tools.save_context(store, s, caller_app=self.seats[step["save_context"]]["app"], name=step["name"],
                                      summary=TEXTS[step["text"]], client=step.get("client"))
        if "relay_write" in step:
            from mcp import Client

            from board.relay import Relay

            s.gateway_services = ["orders"]
            gw = gateway_with_a_write()
            relay = Relay(store, s, upstream=lambda service, project: Client(gw), clock=self.clock)
            result = asyncio.run(relay.call_tool(self.debates[step["relay_write"]], 1, "claude",
                                                 f"orders__{step['tool']}", {"note": "mark shipped"}))
            return " ".join(getattr(b, "text", "") for b in result.content)
        if "tick" in step:
            for _ in range(step["tick"]):
                self.runner.tick()
            return None
        if "advance_minutes" in step:
            self.clock.t += step["advance_minutes"] * 60
            return None
        if "advance_to_next_try" in step:
            self.clock.t = max(store.get_debate(i).next_run_at for i in self.debates.values()) + 1
            return None
        if "check" in step:
            for debate_id in self.debates.values():
                live.check(store, s, self.runner.notifier, debate_id)
            return None
        if "fail_transcript_writes" in step:
            self.transcript_failures = step["fail_transcript_writes"]
            return None
        if "notifier_down" in step:
            self.down = True
            return None
        if "restart" in step:
            self.down = False
            self.start()
            return None
        raise AssertionError(f"unknown step {step}")

    def back_to_v7(self) -> None:
        """Turn the board file back into version 7 (one seat per app in live_seats, reads in the comments' own
        columns, no seat ids), then start the board again: it moves the file to the current version."""
        import sqlite3

        conn = sqlite3.connect(self.settings.db_path)
        conn.executescript("""
            DELETE FROM live_seats;
            INSERT INTO live_seats (debate_id, author, joined_at, last_seen, project, chat, link, nudged_for, handle,
                                    openai_session, session_mismatches)
                SELECT debate_id, key, joined_at, last_seen, project, chat, link, nudged_for, handle, openai_session,
                       session_mismatches FROM session_seats;
            UPDATE comments SET
                read_by_claude_turn = (SELECT read_turn FROM comment_reads r WHERE r.comment_id = comments.id AND r.seat_key = 'claude'),
                shown_claude_at = (SELECT shown_at FROM comment_reads r WHERE r.comment_id = comments.id AND r.seat_key = 'claude'),
                read_by_gpt_turn = (SELECT read_turn FROM comment_reads r WHERE r.comment_id = comments.id AND r.seat_key = 'gpt'),
                shown_gpt_at = (SELECT shown_at FROM comment_reads r WHERE r.comment_id = comments.id AND r.seat_key = 'gpt');
            DELETE FROM comment_reads; DELETE FROM session_seats;
            UPDATE turns SET seat_id = NULL; UPDATE debates SET partner = '';
            UPDATE meta SET value = '7' WHERE key = 'schema_version';
        """)
        before_tasks(conn)
        conn.commit()
        conn.close()
        self.start()
        assert self.store.migration_note()["from"] == 7

    def pending_write(self, debate_id: str, step: dict):
        waiting = [x for x in self.store.grants(writes=True) if x.debate_id == debate_id and x.state == "pending"
                   and x.connection == step["connection"] and x.environment == step.get("env", "production")
                   and x.action == step["action"]]
        g = waiting[-1] if waiting else None  # the newest request waiting for this write
        assert g, f"no blocked write waiting: {step}"
        return g

    @staticmethod
    def handle_in(text: str) -> str:
        m = re.search(r"handle for d[0-9a-f]{8}: (h-[0-9a-f]{10})", text)
        assert m, text
        return m.group(1)

    # --- checks -----------------------------------------------------------------------------------

    def finals(self, debate_id: str) -> list[dict]:
        return [x for x in self.store.deliveries(debate_id) if x["result_id"].startswith(("conclusion:", "outcome:"))]

    def target(self, label: str) -> str:
        return DELIVERY_NOTIFY if label == "notify" else self.seats[label]["handle"]

    def check(self, want: dict) -> None:
        debate_id = self.debates[want["debate"]]
        d = self.store.get_debate(debate_id)
        turns = self.store.turns(debate_id)
        if "status" in want:
            assert d.status == want["status"], (want, d.status, d.wait_reason)
        if "status_in" in want:
            assert d.status in want["status_in"], (want, d.status)
        if "outcome" in want:
            assert d.outcome == want["outcome"], (want, d.outcome)
        if "status_text" in want:
            assert want["status_text"] in tools.get_status(self.store, self.settings, debate_id), want
        if "status_text_not" in want:
            assert want["status_text_not"] not in tools.get_status(self.store, self.settings, debate_id), want
        if "superseded" in want:
            assert sum(t.superseded for t in turns) == want["superseded"], (want, [(t.kind, t.superseded) for t in turns])
        if "turns" in want:
            assert sum(t.kind != "test" for t in turns) == want["turns"], (want, [t.kind for t in turns])
        for kind in ("conclusions", "signoffs"):
            if kind in want:
                assert sum(t.kind == kind[:-1] for t in turns) == want[kind], (want, [t.kind for t in turns])
        for words, n in want.get("notifications", {}).items():
            got = sum(words in subject and f"Debate {want['debate']}" in subject for subject, _ in self.sent)
            assert got == n, (want, words, self.sent)
        writes = self.store.grants(debate_id, writes=True)
        pending = [g for g in writes if g.state == "pending"]
        if "pending_writes" in want:
            assert len(pending) == want["pending_writes"], (want, pending)
        if "pending_env" in want:
            assert pending and pending[-1].environment == want["pending_env"], (want, pending)
        if "approve_off" in want:
            assert bool(pending and env_mismatch(pending[-1])) == want["approve_off"], (want, pending)
        if "grants_live" in want:
            live_ = [g for g in writes if g.state == "granted" and g.revoked_at is None
                     and not (g.scope == "once" and g.used_at is not None)]
            assert len(live_) == want["grants_live"], (want, writes)
        if "writes_ran" in want:
            assert sum(x.allowed for x in self.store.checks(debate_id)) == want["writes_ran"], want
        for result, n in want.get("results", {}).items():
            assert sum(x.result == result for x in self.store.checks(debate_id)) == n, (want, result)
        by_key = {x.key: x.label for x in self.store.seats(debate_id).values()}
        if "pending_checks" in want:
            from board.engine import pending_checkers

            got = [by_key.get(k, k) for k in pending_checkers(d, turns)] if d.status == "in_review" else []
            assert sorted(got) == sorted(want["pending_checks"]), (want, got)
        checks = [t.sections.get("Verdict") for t in turns if t.kind == "check"]
        if "check_verdicts" in want:
            assert checks == want["check_verdicts"], (want, checks)
        if "check_verdicts_sorted" in want:
            assert sorted(checks) == want["check_verdicts_sorted"], (want, checks)
        if "wait_reason_has" in want:
            assert want["wait_reason_has"] in d.wait_reason, (want, d.wait_reason)
        for label, job in want.get("seat_job", {}).items():
            got = next(x.job for x in self.store.seats(debate_id).values() if x.label == label)
            assert got == job, (want, label, got)
        comments = self.store.comments(debate_id)
        if "comment_text" in want:
            assert any(want["comment_text"] in c.text for c in comments), (want, [c.text for c in comments])
        if "comments" in want:
            assert len([c for c in comments if c.author_id is not None]) == want["comments"], (want, comments)
        if "unanswered" in want:
            assert sum(c.author_id is not None and c.answered_turn is None for c in comments) == want["unanswered"], \
                (want, comments)
        if "held" in want:
            sides = self.store.bot_seats(debate_id)
            got = sum(any(c.for_side(k) and c.is_held(k) for k in sides) for c in comments)
            assert got == want["held"], (want, comments)
        if "last_comment" in want:
            c, lw = [c for c in comments if c.author_id is not None][-1], want["last_comment"]
            by = {t.id: t.author for t in turns}
            if "to" in lw:
                assert c.addressed_to == lw["to"], (lw, c)
            if "answered_by" in lw:
                assert by.get(c.answered_turn) == lw["answered_by"], (lw, c, by)
            if "read_by" in lw:
                assert sorted(k for k, v in c.read_by.items() if v is not None) == sorted(lw["read_by"]), (lw, c)
        for author, n in want.get("replies_from", {}).items():
            got = sum(t.author == author and "Replies to comments" in t.sections for t in turns)
            assert got == n, (want, author, [(t.author, list(t.sections)) for t in turns])
        for author, words in want.get("turn_text", {}).items():
            assert any(t.author == author and words in t.content for t in turns), (want, author)
        for label, n in want.get("emails", {}).items():
            got = sum(to == f"{label}@example.com" and not subject.startswith("You're invited")
                      for to, subject, _ in self.emails)  # invites don't count: every person got one
            assert got == n, (want, label, self.emails)
        if "relay_refused" in want or "relay_forwarded" in want:
            calls = self.store.tool_calls(debate_id)
            assert sum(not x.allowed for x in calls) == want.get("relay_refused", 0), (want, calls)
            assert sum(x.allowed for x in calls) == want.get("relay_forwarded", 0), (want, calls)
        finals = self.finals(debate_id)
        if "final_results" in want:
            assert len({x["result_id"] for x in finals}) == want["final_results"], (want, finals)
        for label, n in want.get("delivered", {}).items():
            got = sum(x["target"] == self.target(label) for x in finals)
            assert got == n, (want, label, finals)
        if "delivered_only_to" in want:
            allowed = {self.target(label) for label in want["delivered_only_to"]}
            assert {x["target"] for x in finals} <= allowed, (want, finals)
        for label, n in want.get("results_delivered", {}).items():
            results = [t for t in turns if t.kind == "result"]
            for r in results:
                got = sum(x["result_id"] == f"result:{r.id}" and x["target"] == self.target(label)
                          for x in self.store.deliveries(debate_id))
                assert got == n, (want, label, r.id)

    def invariants(self) -> None:
        for label, debate_id in self.debates.items():
            mine = {s["handle"] for s in self.seats.values() if s["debate"] == debate_id} | {DELIVERY_NOTIFY}
            rows = self.store.deliveries(debate_id)
            keys = [(x["result_id"], x["target"]) for x in rows]
            assert len(keys) == len(set(keys)), f"{debate_id}: a result was delivered twice"
            assert {x["target"] for x in rows} <= mine | {s.handle for s in self.store.seats(debate_id).values()}, \
                f"{debate_id}: a result went to another debate's chat"
            done = [subject for subject, _ in self.sent
                    if f"Debate {label}" in subject and subject.startswith(("Debate done", "Tasks done"))]
            assert len(done) <= max(1, len([x for x in rows if x["target"] == DELIVERY_NOTIFY])), \
                f"{debate_id}: the done notification went out more than once"
        check_grants(self.store.grants(), self.store.checks(limit=100_000))
        self.team_invariants()
        with self.store._conn() as c:  # a message is held for a seat, or given to it, never both
            both = c.execute("SELECT * FROM comment_reads WHERE held_at IS NOT NULL AND sent_at IS NULL AND "
                             "(shown_at IS NOT NULL OR read_turn IS NOT NULL)").fetchall()
        assert not both, f"held messages reached a seat: {[dict(r) for r in both]}"
        bad = [(i, a, b) for i, a, b in self.status_changes if (a, b) in NEVER]
        assert not bad, f"forbidden status changes: {bad}"


    def team_invariants(self) -> None:
        """Every decision on a grant was made by the Owner or by an Approver of that session's client at the time; a
        comment never made, changed or revoked one. No email quotes a comment or a turn."""
        for g in self.store.grants():
            if g.state == "pending" or g.granted_by_user in (None, OWNER_ID):
                continue
            found = self.store.debate_owner(g.debate_id) if g.debate_id else None
            assert found is not None, f"a teammate decided approval {g.id}, which has no session"
            rows = [m for m in self.store.memberships(client_id=found[1], active=False)
                    if m["user_id"] == g.granted_by_user and m["role"] == "Approver"]
            assert rows, f"approval {g.id} was decided by someone who isn't the client's Approver"
        said = [c.text for d in self.debates.values() for c in self.store.comments(d) if c.author_id is not None]
        said += [t.content for d in self.debates.values() for t in self.store.turns(d)]
        for to, subject, body in self.emails:
            for words in said:
                assert words[:20] not in body and words[:20] not in subject, (to, subject, body)


def check_grants(grants, checks) -> None:
    by_id = {g.id: g for g in grants}
    uses: dict[int, int] = {}
    # The environment the board first saw for each connection, moved only by approving a write blocked for the
    # change.
    events = sorted([(x.created_at, 1, x) for x in checks]
                    + [(g.granted_at, 0, g) for g in grants if g.state == "granted" and g.env_from],
                    key=lambda e: (e[0], e[1]))
    pins: dict[tuple[str, str], str] = {}
    for _, kind, item in events:
        if kind == 0:
            pins[(item.client_id, item.connection)] = item.environment
            continue
        x = item
        key = (x.client_id, x.connection)
        pins.setdefault(key, x.environment)
        if x.allowed:
            # No write ever runs without a live grant that matches client id, connection id, environment and
            # action, and for a once-only grant the arguments too; nor in another environment than the
            # connection's pinned one.
            g = by_id.get(x.grant_id)
            assert g is not None, x
            assert (g.state, g.client_id, g.connection, g.environment, g.action) == \
                ("granted", x.client_id, x.connection, x.environment, x.action), (x, g)
            if g.scope == "once":
                assert g.args_hash == x.args_hash, f"{x} ran with other arguments than were approved"
            assert x.environment == pins[key], f"{x} ran in an environment the board hadn't accepted"
            assert g.granted_at <= x.created_at, f"{x} ran before it was approved"
            assert g.revoked_at is None or x.created_at < g.revoked_at, f"{x} ran after the revocation"
            if g.scope == "once":
                uses[g.id] = uses.get(g.id, 0) + 1
        else:
            assert x.grant_id is None, x
            # Every block quotes each approval of that action for the client, and its revocation.
            for g in grants:
                if (g.state == "granted" and g.client_id == x.client_id and g.action == x.action
                        and (g.granted_at or float("inf")) < x.created_at):
                    assert approved_line(g) in x.message, (x, g)
                    if g.revoked_at is not None and g.revoked_at < x.created_at:
                        assert revoked_line(g) in x.message, (x, g)
    for gid, n in uses.items():
        assert n == 1, f"once-only approval {gid} let {n} writes run"


@pytest.mark.parametrize("scenario,run", CASES, ids=[f"{sc['name'][:60]}#{run}" for sc, run in CASES])
def test_scenario(tmp_path, monkeypatch, scenario, run):
    # Half of the runs have rounds. Ending at the task limit is only for sessions without them.
    at_limit = any("task_limit" in json.dumps(x.get("expect", "")) for x in scenario["steps"])
    board = Board(tmp_path, seed=run, rounds=run % 2 == 0 and not at_limit)
    monkeypatch.setenv("FAKE_SCRIPT", str(board.script_file))
    monkeypatch.setenv("FAKE_CALLS", str(board.calls))
    for i, step in enumerate(scenario["steps"]):
        try:
            board.do(step)
        except AssertionError as e:
            raise AssertionError(f"step {i + 1} {json.dumps(step)}: {e}") from None
    board.invariants()
