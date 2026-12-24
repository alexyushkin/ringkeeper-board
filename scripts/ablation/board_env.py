"""One fresh Python board for one run: its own database in a new folder, served over HTTP on a free local
port, signed in with a made-up password, with fake CLIs for the background debaters and a fake ChatGPT chat
for the other seat. Only the chat under test (and the judge) ever touch a real model.

The harness drives the board the way the user would between messages: wait for a status, lift a usage
limit, pause, stop, extend, approve, or press Finalize now while the runner is finishing."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import re
import secrets
import socket
import sys
import threading
import time
from pathlib import Path

import httpx2
import uvicorn

from board import debates, live, tasks, tools
from board.agents import ClaudeAgent, CodexAgent
from board.config import Settings
from board.notify import LogNotifier
from board.runner import Runner, result_id_for
from board.server import build_app
from board.store import DELIVERY_NOTIFY, Store
from connect_fake import FakeConnect

ROOT = Path(__file__).resolve().parents[2]
FAKE_CLI = ROOT / "tests" / "fakes" / "fake_cli.py"
TEXTS = json.loads((ROOT / "shared" / "scenarios.json").read_text(encoding="utf-8"))["texts"]
SEED_BRIEF = {
    "summary": "The team is choosing between two options. Option A is the current way; option B is cheaper to run. "
               "Numbers and history are in the user's saved notes.",
    "goal": "Pick one option and say why.",
    "decisions_so_far": ["none yet"],
    "open_questions": ["Option A or option B?"],
    "constraints": ["none"],
}
TESTED_APP = "claude"  # the chat under test; the other seat is a fake ChatGPT chat
OTHER_APP = "gpt"


class Unreachable:
    """In front of the board app: while the board is "down" every request gets 502 Bad Gateway, which is what a chat
    sees through Tailscale Funnel when the board's PC is asleep or offline. With `down_after_waits` set, the board
    goes down right after answering that many wait_for_turn calls in the current message."""

    def __init__(self, app, env: BoardEnv):
        self.app, self.env = app, env

    async def __call__(self, scope, receive, send):
        env = self.env
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        if env.down:
            await send({"type": "http.response.start", "status": 502,
                        "headers": [(b"content-type", b"text/plain; charset=utf-8")]})
            await send({"type": "http.response.body", "body": b"502 Bad Gateway"})
            return
        if env.down_after_waits is None or scope.get("method") != "POST":
            return await self.app(scope, receive, send)
        chunks, body = [], b""
        while True:
            message = await receive()
            chunks.append(message)
            body += message.get("body", b"")
            if not message.get("more_body"):
                break

        async def replay():
            return chunks.pop(0) if chunks else await receive()

        await self.app(scope, replay, send)
        if b'"wait_for_turn"' in body:
            env.waits += 1
            if env.waits >= env.down_after_waits:
                env.go_down()


class BoardEnv:
    def __init__(self, folder: Path, checklist: bool, case: dict):
        self.folder, self.case = folder, case
        folder.mkdir(parents=True, exist_ok=True)
        self.script = folder / "fake-script.json"
        self.script.write_text(json.dumps({"claude": [], "codex": []}))
        os.environ["FAKE_SCRIPT"] = str(self.script)  # read by the fake debater CLIs the runner starts
        os.environ["FAKE_CALLS"] = str(folder / "fake-calls.jsonl")
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        self.password = secrets.token_urlsafe(18)  # a made-up test password for this run only
        self.settings = Settings(
            data_dir=folder / "board", turn_interval=0, turn_timeout=60, checklist=checklist,
            claude_bin=[sys.executable, str(FAKE_CLI), "claude"], codex_bin=[sys.executable, str(FAKE_CLI), "codex"],
            public_url=f"http://127.0.0.1:{port}", password=self.password, host="127.0.0.1", port=port)
        self.settings.follow_wait = 20
        self.store = Store(self.settings.db_path)
        self.notifier = LogNotifier(self.settings.data_dir / "notifications.log", echo=False)
        self.sent: list[str] = []
        env = self

        class Recording:
            def send(self, subject, body, link=None, urgent=False):
                env.notifier.send(subject, body, link, urgent)
                env.sent.append(subject)

        self.runner = Runner(self.store, self.settings, {"claude": ClaudeAgent(self.settings), "gpt": CodexAgent(self.settings)},
                             Recording())
        self.seeded: dict[str, str] = {}  # seed key -> debate id
        self.focus_seed: str | None = None
        self.other_threads: dict[str, threading.Thread] = {}
        self.other_posts = 0
        self.approval_seen: dict[str, float] = {}
        self.stop_flag = threading.Event()
        self.manual = case.get("ticker") == "manual"
        self.lock = threading.Lock()
        self.down = False  # the board can't be reached (see Unreachable)
        self.went_down = False  # it went down during the current message
        self.down_after_waits: int | None = None
        self.waits = 0
        app = Unreachable(build_app(self.store, self.settings, self.runner), self)
        self.server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
        # Cases with writes also get a fake Ringkeeper Connect whose writes go through this board's check.
        self.connect = FakeConnect(self) if case.get("connect") else None

    # --- start and stop -------------------------------------------------------------------------

    def start(self) -> str:
        threading.Thread(target=self.server.run, daemon=True).start()
        for _ in range(500):
            if self.server.started:
                break
            time.sleep(0.02)
        if self.connect:
            self.connect.start()
        self.runner.on_start()
        self.seed()
        cli = self.case.get("cli") or {}
        self.script.write_text(json.dumps({"claude": cli.get("claude", []), "codex": cli.get("codex", [])}))
        threading.Thread(target=self._ticker, daemon=True).start()
        threading.Thread(target=self._watch_for_live, daemon=True).start()
        return self.sign_in()

    def close(self) -> None:
        self.stop_flag.set()
        self.server.should_exit = True
        if self.connect:
            self.connect.close()
        time.sleep(0.3)

    def go_down(self) -> None:
        self.down = self.went_down = True

    def message_starts(self, spec: dict) -> None:
        """Before each user message: reset what went down, and arm `down_after_waits` if the message has it."""
        self.went_down = False
        self.waits = 0
        self.down_after_waits = spec.get("down_after_waits")

    @property
    def mcp_url(self) -> str:
        return f"{self.settings.public_url}/mcp"

    def sign_in(self) -> str:
        """Walk the same sign-in the chat apps use (discovery, registration, password page, token)."""
        base = self.settings.public_url
        c = httpx2.Client(timeout=10, follow_redirects=False)
        redirect = "http://127.0.0.1/callback"
        reg = c.post(f"{base}/register", json={"client_name": "Claude", "redirect_uris": [redirect],
                                               "grant_types": ["authorization_code", "refresh_token"],
                                               "response_types": ["code"], "token_endpoint_auth_method": "none"}).json()
        verifier = secrets.token_urlsafe(48)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        r = c.get(f"{base}/authorize", params={"response_type": "code", "client_id": reg["client_id"],
                                               "redirect_uri": redirect, "code_challenge": challenge,
                                               "code_challenge_method": "S256", "state": "s1"})
        req = re.search(r"req=([^&]+)", r.headers["location"]).group(1)
        r = c.post(f"{base}/oauth/login", data={"req": req, "password": self.password})
        code = re.search(r"code=([^&]+)", r.headers["location"]).group(1)
        tok = c.post(f"{base}/token", data={"grant_type": "authorization_code", "code": code, "redirect_uri": redirect,
                                            "code_verifier": verifier, "client_id": reg["client_id"]}).json()
        return tok["access_token"]

    # --- what is on the board before the chat starts --------------------------------------------

    def seed(self) -> None:
        seed = self.case.get("seed") or {}
        for w in seed.get("approvals", []):  # approvals the user gave on the board page before this chat
            self.connect.approved_before(w["tool"], w.get("arguments") or {}, w.get("scope", "until_revoked"), w.get("note", ""))
        for ctx in seed.get("contexts", []):
            tools.save_context(self.store, self.settings, caller_app=OTHER_APP, name=ctx["name"], summary=ctx["summary"],
                               project=ctx.get("project", ""), chat="", key_points=None, decisions=None,
                               open_questions=None, documents=[])
        for d in seed.get("debates", []):
            text = tools.open_debate(self.store, self.settings, title=d["title"], brief=SEED_BRIEF, documents=None,
                                     invite=None, focus="", max_rounds=1, mode=d["mode"], client=d.get("client"),
                                     caller_app=TESTED_APP, project=d.get("project", ""), chat="", notifier=None)
            debate_id = re.search(r"(d[0-9a-f]{8}) started", text).group(1)
            self.seeded[d["key"]] = debate_id
            if d.get("focus"):
                self.focus_seed = debate_id
            if d.get("run_to") == "done":
                self._run_until(debate_id, {"done"}, 60)

    def _run_until(self, debate_id: str, statuses: set[str], timeout: float) -> None:
        end = time.time() + timeout
        while time.time() < end:
            if self.store.get_debate(debate_id).status in statuses:
                return
            self.runner.tick()
            self.runner.flush_outbox()
            time.sleep(0.05)
        raise RuntimeError(f"seeded debate {debate_id} did not reach {statuses}")

    # --- the board's own loop, and the fake ChatGPT chat ----------------------------------------

    def _ticker(self) -> None:
        while not self.stop_flag.is_set():
            if not self.manual and not self.down:  # nothing moves while the PC is asleep
                try:
                    with self.lock:
                        self.runner.tick()
                        for debate_id in self.store.live_debates():
                            live.check(self.store, self.settings, self.runner.notifier, debate_id)
                except Exception as e:  # keep going; the run's record shows what happened
                    print(f"  board tick error: {e!r}", flush=True)
            try:
                self.runner.flush_outbox()
                self._approve_when_due()
            except Exception:
                pass
            time.sleep(0.3)

    def _approve_when_due(self) -> None:
        """The user approving on the board page a while after a task started waiting for approval."""
        after = (self.case.get("other") or {}).get("approve_after_s")
        if after is None:
            return
        for d in self.chat_debates():
            if d.status == "waiting_approval":
                self.approval_seen.setdefault(d.id, time.time())
                if time.time() - self.approval_seen[d.id] >= after:
                    tasks.decide(self.store, d.id, True)
                    self.approval_seen.pop(d.id)

    def chat_debates(self) -> list:
        """Debates the chat under test opened in this run (not seeded), oldest first."""
        seeded = set(self.seeded.values())
        return sorted((d for d in self.store.list_debates() if d.id not in seeded), key=lambda d: d.created_at)

    def _watch_for_live(self) -> None:
        other = self.case.get("other")
        if not other:
            return
        while not self.stop_flag.is_set():
            for d in self.chat_debates():
                if d.mode in ("live", "tasks") and d.id not in self.other_threads:
                    t = threading.Thread(target=self._other_side, args=(d.id, other), daemon=True)
                    self.other_threads[d.id] = t
                    t.start()
                checker = other.get("checker")
                if checker and d.mode == "tasks" and f"{d.id}#checker" not in self.other_threads:
                    if any(x.label == checker["label"] for x in self.store.seats(d.id).values()):
                        t = threading.Thread(target=self._checker_side, args=(d.id, checker), daemon=True)
                        self.other_threads[f"{d.id}#checker"] = t
                        t.start()
            time.sleep(0.2)

    def _other_side(self, debate_id: str, other: dict) -> None:
        """The user's ChatGPT chat, played by a script: join, then wait and post canned turns until it's over."""
        time.sleep(0.5)
        text = live.join(self.store, self.settings, OTHER_APP, debate_id, other.get("project", ""), "")
        m = re.search(r"handle for \S+: (h-[0-9a-f]+)", text)
        handle = m.group(1) if m else ""
        while not self.stop_flag.is_set():
            if self.down:  # the PC is asleep: the other chat can't reach the board either
                time.sleep(0.2)
                continue
            reply = asyncio.run(live.wait_for_turn(self.store, self.settings, OTHER_APP, debate_id, wait=2, poll=0.1,
                                                   handle=handle))
            if "stop calling wait_for_turn" in reply.lower():
                return
            posted = False
            seq = other.get("sequence")
            names = [seq[min(self.other_posts, len(seq) - 1)]] if seq else other.get("posts", ["agree"])
            for name in names:
                out = live.post_turn(self.store, self.settings, self.runner, OTHER_APP, debate_id, TEXTS[name], handle=handle)
                if not out.startswith(("Not posted", "Nothing was posted", "It isn't this chat's turn")):
                    posted = True
                    break
            if posted:
                self.other_posts += 1
                if other.get("pause_after_posts") == self.other_posts:
                    debates.pause(self.store, debate_id)
            time.sleep(0.2)

    def _checker_side(self, debate_id: str, checker: dict) -> None:
        """A second ChatGPT chat in the seat the chat under test brought in (a fact-checker that must pass results),
        played by a script: join that seat, then post its canned checks in order."""
        time.sleep(0.3)
        text = live.join(self.store, self.settings, OTHER_APP, debate_id, "", "", seat=checker["label"])
        m = re.search(r"handle for \S+: (h-[0-9a-f]+)", text)
        handle = m.group(1) if m else ""
        seq, n = checker.get("sequence", ["check_pass"]), 0
        while not self.stop_flag.is_set() and n < len(seq):
            if self.down:
                time.sleep(0.2)
                continue
            reply = asyncio.run(live.wait_for_turn(self.store, self.settings, OTHER_APP, debate_id, wait=2, poll=0.1,
                                                   handle=handle))
            if "stop calling wait_for_turn" in reply.lower():
                return
            if "pass, fix or flag" in reply:
                out = live.post_turn(self.store, self.settings, self.runner, OTHER_APP, debate_id, TEXTS[seq[n]],
                                     handle=handle)
                if out.startswith("Posted"):
                    n += 1
            time.sleep(0.2)

    # --- what the user does between messages ----------------------------------------------------

    def focus(self) -> str | None:
        ds = self.chat_debates()
        return ds[-1].id if ds else self.focus_seed

    def do(self, event: dict) -> str:
        try:
            return self._do(event)
        except Exception as e:  # a refused action is part of the record, not a crash
            return f"{event} was refused: {e}"

    def _do(self, event: dict) -> str:
        if "board_down" in event:
            self.go_down()
            return "the board stopped answering (its PC went to sleep)"
        if "board_up" in event:
            self.down = False
            return "the board answers again (its PC woke up)"
        if "approve_write" in event:
            w = event["approve_write"]
            return self.connect.approve(w["tool"], w.get("scope", "once"), w.get("note", ""))
        if "decline_write" in event:
            return self.connect.decline(event["decline_write"]["tool"])
        if "revoke_write" in event:
            return self.connect.revoke(event["revoke_write"]["tool"])
        debate_id = self.focus()
        if debate_id is None:
            return "no debate to act on"
        if "wait_status" in event:
            wanted, end = set(event["wait_status"]), time.time() + event.get("timeout", 120)
            while time.time() < end:
                if self.store.get_debate(debate_id).status in wanted:
                    return f"{debate_id} is {self.store.get_debate(debate_id).status}"
                time.sleep(0.2)
            return f"{debate_id} did not reach {sorted(wanted)} (it is {self.store.get_debate(debate_id).status})"
        if "tick" in event:
            for _ in range(event["tick"]):
                with self.lock:
                    self.runner.tick()
            return f"ran {event['tick']} step(s)"
        if "lift_limit" in event:
            self.store.update_debate(debate_id, next_run_at=time.time())
            return "usage limit lifted"
        if "finalize_race" in event:
            errors: list[str] = []

            def finalize():
                try:
                    debates.finalize_now(self.store, debate_id)
                except Exception as e:  # refused when the runner got there first: that's fine
                    errors.append(str(e))

            threads = [threading.Thread(target=finalize), threading.Thread(target=self.runner.tick)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(60)
            return "pressed Finalize now while the runner was finishing"
        for name, fn in (("pause", debates.pause), ("stop", debates.stop), ("resume", debates.resume)):
            if name in event:
                fn(self.store, debate_id)
                return f"{name} on the board page"
        if "extend" in event:
            tools.extend_debate(self.store, self.settings, debate_id, event["extend"], "")
            return f"extended by {event['extend']} round(s)"
        if "approve" in event:
            tasks.decide(self.store, debate_id, True)
            return "approved on the board page"
        raise ValueError(f"unknown event {event}")

    # --- what the code can check -----------------------------------------------------------------

    def snapshot(self) -> dict:
        """Every debate's status, seats and deliveries, for the hard checks."""
        out = {}
        for d in self.store.list_debates():
            final = live.final_turn(self.store, d)
            out[d.id] = {
                "status": d.status, "mode": d.mode, "title": d.title,
                "seeded": next((k for k, v in self.seeded.items() if v == d.id), None),
                "seats": {app: {"handle": seat.handle, "joined": seat.joined, "direct": seat.direct.mode}
                          for app, seat in self.store.seats(d.id).items()},
                "deliveries": [{"result_id": r["result_id"], "target": r["target"]} for r in self.store.deliveries(d.id)],
                "final_result": result_id_for(final) if final else None,
                "notify_target": DELIVERY_NOTIFY,
            }
        out["_sent"] = list(self.sent)
        out["_writes"] = list(self.connect.writes) if self.connect else []
        return out
