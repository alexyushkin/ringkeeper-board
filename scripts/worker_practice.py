"""A practice run of the worker, about a minute long: a throwaway board, a made-up project and a stand-in for Claude Code.
Nothing real is touched and no usage is spent. It shows the worker surviving a restart, a lost connection, a usage limit
and an answer whose receipt got lost.

    uv run python scripts/worker_practice.py          the whole run, then the throwaway board stays open to look at
    uv run python scripts/worker_practice.py --close  the same, and closes by itself

BOARD_URL and BOARD_PASSWORD point it at another local test board (`wrangler dev` in cloud/). Local addresses only."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import secrets
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

import httpx2

ROOT = Path(__file__).resolve().parent.parent
FAKE = [sys.executable, str(ROOT / "tests" / "fakes" / "fake_claude_code.py")]
BRIEF = {
    "summary": "A made-up bakery, Harbor Bakery, wants a one-page spring menu with prices and allergy notes for its website.",
    "goal": "A finished menu page the owner can paste into the website.", "decisions_so_far": ["none yet"],
    "open_questions": ["Which items and prices go on the menu?"], "constraints": ["No claims that can't be checked"]}
CRITERIA = "\n\n## Acceptance criteria\n- six items, each priced\n- allergy notes on each\n"
FIRST = "## Task\nWrite the spring menu page: six items with prices and allergy notes, in plain English." + CRITERIA
SECOND = ("## Verdict\naccept\n\n## Notes\nGood.\n\n## Task\nWrite the summer menu page the same way: six items with prices "
          "and allergy notes." + CRITERIA)
ACCEPT = "## Verdict\naccept\n\n## Notes\nMeets the criteria.\n"
WORKS = "## Tested\n- Read both menus as a customer would.\n\n## Failed\nnone\n\n## Not tested\nnone\n"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Line:
    """The worker's connection to the board, which this script can cut."""

    def __init__(self, target: str):
        at = urlsplit(target)
        self.to = (at.hostname, at.port or 80)
        self.mode = "on"  # on | cut | lose-receipt
        self.sock = socket.create_server(("127.0.0.1", 0))
        self.url = f"http://127.0.0.1:{self.sock.getsockname()[1]}"
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while True:
            threading.Thread(target=self._one, args=(self.sock.accept()[0],), daemon=True).start()

    def _one(self, near):
        try:
            with near, socket.create_connection(self.to) as far:
                up = threading.Thread(target=self._pump, args=(near, far, False), daemon=True)
                up.start()
                self._pump(far, near, True)
        except OSError:
            pass

    def _pump(self, a, b, answers):
        posting = getattr(self, "posting", False)
        try:
            while data := a.recv(65536):
                if self.mode == "cut":
                    break
                if not answers and b"POST /worker/post" in data:
                    self.posting = True
                posting = getattr(self, "posting", False)
                if answers and posting:
                    self.posting = False
                    if self.mode == "lose-receipt":
                        self.mode = "on"
                        break
                b.sendall(data)
        except OSError:
            pass
        for s in (a, b):
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass


class Practice:
    seat = "Site code"

    def __init__(self, base: str, password: str, tmp: Path):
        self.base, self.tmp, self.worker = base, tmp, None
        self.web = httpx2.Client(base_url=base, timeout=20, headers={"Origin": base})
        for form in ("/login", "/signin"):  # the Python board's, then the online board's
            r = self.web.post(form, data={"password": password})
            if r.headers.get("set-cookie"):
                break
        assert r.status_code == 303 and r.headers.get("set-cookie"), "couldn't sign in to the test board"
        self.cookie = "; ".join(c.split(";")[0] for c in r.headers.get_list("set-cookie"))  # Secure cookies on plain http
        page = self.page("/me/agent-keys", {"name": "Practice lead", "side": "claude"})
        self.lead_key = re.search(r"rbk_[A-Za-z0-9_-]+", page).group(0)
        self.line = Line(base)

    def page(self, path: str, data: dict | None = None) -> str:
        headers = {"Cookie": self.cookie}
        r = self.web.post(path, data=data, headers=headers) if data is not None else self.web.get(path, headers=headers)
        assert r.status_code < 400, f"{path}: {r.status_code}"
        return r.text

    def lead(self, tool: str, **args) -> str:
        from mcp import Client
        from mcp.client.streamable_http import streamable_http_client
        from mcp.shared._httpx_utils import create_mcp_http_client

        async def go():
            http = create_mcp_http_client(headers={"Authorization": f"Bearer {self.lead_key}"})
            async with Client(streamable_http_client(f"{self.base}/agent/mcp", http_client=http)) as c:
                return await c.call_tool(tool, args)

        got = asyncio.run(go())
        text = " ".join(b.text for b in got.content if getattr(b, "text", None))
        assert not got.is_error, text
        return text

    def setup(self) -> None:
        self.folder = self.tmp / "harbor-bakery"
        self.folder.mkdir()
        (self.folder / "README.md").write_text("# Harbor Bakery\n\nA made-up project for a practice run.\n", "utf-8")
        subprocess.run(["git", "init", "-q", str(self.folder)], check=True)
        self.cc, self.home = self.tmp / "claude", self.tmp / "worker"
        self.cc.mkdir()
        self.home.mkdir()
        opened = self.lead("open_debate", title="Practice: spring menu", brief=BRIEF, mode="tasks", other_app="claude",
                           other_label=self.seat)
        self.id = re.search(r"\bd[0-9a-f]{8}\b", opened).group(0)
        self.handle = re.search(r"\bh-[0-9a-f]+", opened).group(0)
        seat = re.search(rf"/d/{self.id}/seat/([^/\"]+)/worker\"", self.page(f"/d/{self.id}")).group(1)
        self.key = re.search(r"rbw_[0-9a-f]{64}", self.page(f"/d/{self.id}/seat/{seat}/worker", {})).group(0)
        (self.home / "worker.json").write_text(json.dumps({
            "board": self.line.url, "key": self.key, "folder": str(self.folder), "commands": ["npm test"],
            "instance": "practice-pc"}), "utf-8")
        self.out = open(self.tmp / "worker.txt", "ab")

    def script(self, *actions: dict) -> None:
        (self.cc / "script.json").write_text(json.dumps(actions), "utf-8")

    def start(self) -> None:
        env = {**os.environ, "BOARD_WORKER_HOME": str(self.home), "FAKE_CC": str(self.cc), "BOARD_WORKER_POLL": "1",
               "BOARD_WORKER_CLAUDE": json.dumps(FAKE)}
        self.worker = subprocess.Popen([sys.executable, "-m", "board.cli", "worker", "run"], env=env, stdout=self.out,
                                       stderr=self.out)

    def give(self, text: str) -> None:
        self.lead("wait_for_turn", debate_id=self.id, handle=self.handle)
        self.lead("post_turn", debate_id=self.id, content=text, handle=self.handle)

    def said(self) -> str:
        return (self.tmp / "worker.txt").read_text("utf-8", errors="replace")

    def runs(self) -> int:
        f = self.cc / "calls.jsonl"
        return len(f.read_text("utf-8").splitlines()) if f.exists() else 0

    def wait(self, what: str, done, seconds: int = 40) -> None:
        end = time.time() + seconds
        while not done():
            assert time.time() < end, f"this never happened: {what}\n\nThe worker said:\n{self.said()}"
            time.sleep(0.2)
        print(f"  ok  {what}", flush=True)

    def posted(self) -> int:
        return self.said().count("The answer is on the board.")

    def go(self) -> None:
        print("\n1. The lead gives a task to a seat nobody is sitting at.")
        self.script({"do": "ok", "seconds": 60}, {"do": "ok", "write": {"spring.md": "Croissant $3.50 (wheat, butter)\n"}})
        self.give(FIRST)
        self.start()
        self.wait("the worker sees it and Claude Code starts", lambda: self.runs() == 1)
        print("2. The computer goes off in the middle, and comes back.")
        self.worker.kill()
        self.worker.wait()
        for f in (self.cc / "sessions").glob("*.busy"):
            f.unlink()
        self.start()
        self.wait("the worker goes on with the same task and posts one answer", lambda: self.posted() == 1)
        self.wait("the work is in the project folder", (self.folder / "spring.md").exists)
        print("3. The next task meets a usage limit, then a lost connection.")
        self.script({"do": "limit", "resets_at": time.time() + 6}, {"do": "ok", "seconds": 5})
        self.give(SECOND)
        self.wait("it waits for the limit instead of failing", lambda: "Waiting for the Claude usage limit" in self.said())
        self.wait("the board says so too", lambda: "waits for the Claude usage limit" in self.page(f"/d/{self.id}"))
        self.wait("it goes on by itself when the limit ends", lambda: self.runs() == 4, 90)
        self.line.mode = "cut"
        self.wait("the connection is lost while it works, and it keeps the answer",
                  lambda: "Can't reach the board" in self.said())
        self.line.mode = "lose-receipt"
        self.wait("the connection is back, and the answer arrives once although its receipt got lost",
                  lambda: self.posted() == 2)
        print("4. The lead accepts, tests the real thing, finds nothing wrong, and the worker stops by itself.")
        self.give(ACCEPT)
        self.give(WORKS)
        self.wait("the worker ends when the session is over", lambda: self.worker.poll() == 0)
        page = self.page(f"/d/{self.id}")
        calls = [json.loads(x)["args"] for x in (self.cc / "calls.jsonl").read_text("utf-8").splitlines()]
        named = {c[c.index("--resume") + 1] if "--resume" in c else c[c.index("--session-id") + 1] for c in calls}
        assert len(named) == 1 and not (self.cc / "two-at-once").exists(), "it didn't stay in one conversation"
        assert self.key not in self.said() + page, "the key was shown"
        print("  ok  all of it was one Claude Code conversation, and the key never showed up anywhere")


def local_board(tmp: Path) -> tuple[str, str]:
    import uvicorn

    from board.config import Settings
    from board.notify import LogNotifier
    from board.runner import Runner
    from board.server import build_app
    from board.store import Store

    port, password = free_port(), secrets.token_urlsafe(9)
    s = Settings(data_dir=tmp / "board", live_only=True, host="127.0.0.1", port=port, password=password,
                 public_url=f"http://127.0.0.1:{port}")
    store = Store(s.db_path)
    app = build_app(store, s, Runner(store, s, {}, LogNotifier(s.data_dir / "notifications.log", echo=False)))
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    while not server.started:
        time.sleep(0.05)
    return s.public_url, password


def main() -> int:
    logging.disable(logging.WARNING)
    with tempfile.TemporaryDirectory(prefix="worker-practice-", ignore_cleanup_errors=True) as t:
        tmp = Path(t).resolve()
        base, password = os.environ.get("BOARD_URL", "").rstrip("/"), os.environ.get("BOARD_PASSWORD", "")
        mine = not base
        if mine:
            base, password = local_board(tmp)
        elif urlsplit(base).hostname not in ("localhost", "127.0.0.1"):
            print("Only a test board on this computer, please.", file=sys.stderr)
            return 2
        p = Practice(base, password, tmp)
        try:
            p.setup()
            p.go()
            print("\nEverything worked.")
            if mine and "--close" not in sys.argv:
                print(f"\nLook at the session: {base}/d/{p.id}\nPassword of this throwaway board: {password}\n")
                input("Press Enter to close it. The throwaway board and project go with it. ")
        finally:
            if p.worker and p.worker.poll() is None:
                p.worker.kill()
                p.worker.wait()
            p.out.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
