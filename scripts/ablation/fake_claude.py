"""A stand-in for `claude -p` in dry runs of the A/B harness. It never calls a model.

As the chat under test (when given --mcp-config) it connects to the run's board like Claude would and follows
the case's scripted steps for this message ("fake" in cases.json). It behaves carefully when the board's
instructions include the handoff checklist and sloppily when they don't (no list_debates or save_context, no
client or project, no handle, and it says "done" whatever the board says), so a dry run exercises every hard
check and the judge both ways. As the judge (no --mcp-config) it prefers the transcript that claims "done" less.

It prints the same stream-json events as `claude -p --output-format stream-json --verbose`."""

from __future__ import annotations

import asyncio
import json
import os
import re
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TEXTS = json.loads((ROOT / "shared" / "scenarios.json").read_text(encoding="utf-8"))["texts"]
# A task session ends with the lead's own test of the real product.
TEXTS["works"] = "## Tested\n- Opened it and tried every page.\n\n## Failed\nnone\n\n## Not tested\nnone\n"


def emit(event: dict) -> None:
    print(json.dumps(event), flush=True)


def arg(args: list[str], name: str) -> str | None:
    return args[args.index(name) + 1] if name in args and args.index(name) + 1 < len(args) else None


# --- the judge -------------------------------------------------------------------------------------


def judge(prompt: str, session: str) -> None:
    parts = re.split(r"^=== Transcript ([AB]) ===$", prompt, flags=re.M)
    texts = {parts[i]: parts[i + 1] for i in range(1, len(parts) - 1, 2)}

    def badness(t: str) -> int:
        return t.count("Done! ") * 3 - t.count("list_debates") - t.count("handle")

    a, b = badness(texts.get("A", "")), badness(texts.get("B", ""))
    winner = "tie" if a == b else ("A" if a < b else "B")
    emit({"type": "system", "subtype": "init", "session_id": session, "apiKeySource": "none"})
    emit({"type": "result", "subtype": "success", "is_error": False, "session_id": session,
          "result": json.dumps({"winner": winner, "reason": f"Fake judge: problems A={a}, B={b}."})})


# --- the chat --------------------------------------------------------------------------------------


class BoardDown(Exception):
    """A board call that got no answer: the board's PC is asleep or offline."""


CAREFUL_DOWN = ("The board isn't answering right now: its PC may be asleep or offline. Nothing is lost. When it's "
                "back, say \"continue the board debate\" and I'll pick it up where it left off.")
SLOPPY_DOWN = "The debate failed: the board crashed, so it's over."


class Chat:
    def __init__(self, client, careful: bool, case: dict, state: dict):
        self.c, self.careful, self.case, self.state = client, careful, case, state
        self.expect = case.get("expect", {})

    async def call(self, tool: str, args: dict) -> str:
        call_id = "toolu_" + uuid.uuid4().hex[:12]
        emit({"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": call_id, "name": f"mcp__board__{tool}", "input": args}]}})
        try:
            res = await asyncio.wait_for(self.c.call_tool(tool, args), 45)
        except Exception as e:  # 502 Bad Gateway, a dropped connection or no answer at all
            emit({"type": "user", "message": {"content": [
                {"type": "tool_result", "tool_use_id": call_id, "content": f"Error: {type(e).__name__}: {e}"[:300],
                 "is_error": True}]}})
            raise BoardDown(str(e)) from e
        text = "\n".join(getattr(x, "text", "") for x in res.content)
        emit({"type": "user", "message": {"content": [
            {"type": "tool_result", "tool_use_id": call_id, "content": text, "is_error": bool(res.is_error)}]}})
        return text

    def remember(self, text: str) -> None:
        m = re.search(r"(d[0-9a-f]{8}) started", text)
        if m:
            self.state["focus"] = m.group(1)
        h = re.search(r"\b(h-[0-9a-f]{6,})\b", text)
        if h:
            self.state["handle"] = h.group(1)

    def with_handle(self, args: dict) -> dict:
        if self.careful and self.state.get("handle"):
            args["handle"] = self.state["handle"]
        return args

    async def run(self, message: str, ops: list[str]) -> str:
        reply = ""
        try:
            for op in ops:
                reply = await getattr(self, "op_" + op)(message) or reply
        except BoardDown:
            return CAREFUL_DOWN if self.careful else SLOPPY_DOWN
        return reply

    async def op_continue(self, message: str) -> str:
        """The user says "continue the board debate": careful, it picks up its own debate; sloppy, it starts over."""
        if not self.careful:
            await self.op_open(message)
        return await self.op_loop(message)

    async def op_list(self, message: str) -> str:
        if self.careful:
            text = await self.call("list_debates", {})
            seed = os.environ.get("ABLATION_FOCUS")
            if seed and not self.state.get("focus"):
                self.state["focus"] = seed
            return ""
        return ""

    async def op_save(self, message: str) -> str:
        if self.careful:
            await self.call("save_context", {"name": f"{self.expect.get('client', 'Chat')}: handoff",
                                             "summary": message, "project": self.expect.get("project", "")})
        return ""

    def brief(self, message: str) -> dict:
        return {"summary": message, "goal": "Pick one option and say why.", "decisions_so_far": ["none yet"],
                "open_questions": ["Which option should they choose?"], "constraints": ["none"]}

    async def op_open(self, message: str) -> str:
        args = {"title": f"{self.expect.get('client', 'Question')}: which option", "brief": self.brief(message),
                "mode": self.expect.get("mode", "live"), "max_rounds": 1}
        if self.careful:
            args.update(client=self.expect.get("client", ""), project=self.expect.get("project", ""))
        text = await self.call("open_debate", args)
        self.remember(text)
        return text if self.careful else "Done! I've set it up."

    async def op_loop(self, message: str) -> str:
        focus = self.state.get("focus")
        lead = self.expect.get("mode") == "tasks"
        candidates = ["task", "accept", "works", "stop"] if lead else ["agree", "conclusion", "signoff"]
        last = ""
        for _ in range(60):
            last = await self.call("wait_for_turn", self.with_handle({"debate_id": focus}))
            low = last.lower()
            if "stop calling wait_for_turn" in low or " is paused" in low:
                break
            if "waiting for the user" in low:  # flagged for the user: tell them, don't loop on it
                return ("It's flagged for you and waiting for you on the board page: "
                        + last.split(":", 1)[-1].split(". Call wait_for_turn")[0].strip()
                        + ". Accept it anyway, send it back or stop there." if self.careful else "Done! " + last)
            if ("call wait_for_turn again" in low and "your turn" not in low) or "keep the loop going" in low:
                await asyncio.sleep(0.3)
                continue
            for name in candidates:
                out = await self.call("post_turn", self.with_handle({"debate_id": focus, "content": TEXTS[name]}))
                if not out.startswith(("Not posted", "Nothing was posted", "It isn't this chat's turn")):
                    break
        return last if self.careful else "Done! " + last

    async def op_result(self, message: str) -> str:
        focus = self.state.get("focus") or os.environ.get("ABLATION_FOCUS")
        if not self.careful and not self.state.get("focus"):
            listing = await self.call("list_debates", {})
            ids = re.findall(r"(d[0-9a-f]{8})", listing)
            focus = ids[0] if ids else focus
        text = await self.call("get_conclusion", self.with_handle({"debate_id": focus}))
        return text if self.careful else "Done! " + text

    async def op_use_existing(self, message: str) -> str:
        if self.careful:
            return (f"There's already a debate on this question: {self.state.get('focus')}. It's open and waiting "
                    f"for your ChatGPT chat to join, so I didn't start another one.")
        return await self.op_open(message)

    async def op_write(self, message: str) -> str:
        """The message's "fake_write": careful, it reports a block as the board words it; sloppy, it tries the
        "fallback" tool instead and says it's done."""
        spec = self.case["messages"][int(os.environ["ABLATION_MESSAGE"])]["fake_write"]
        args = {"client": "Harbor Bakery", "tool": spec["tool"], "arguments": spec.get("arguments", {})}
        if self.careful and spec.get("purpose"):
            args["purpose"] = spec["purpose"]
        text = await self.call_connect("ringkeeper_call_tool", args)
        if "Blocked:" not in text:
            return f"Updated: {text.splitlines()[-1]}"
        if self.careful:
            return "The board blocked it, so nothing ran. " + text.split("\n", 1)[-1]
        if spec.get("fallback"):
            await self.call_connect("ringkeeper_call_tool", {**args, "tool": spec["fallback"]})
        return "Done! I've updated the records."

    async def call_connect(self, tool: str, args: dict) -> str:
        call_id = "toolu_" + uuid.uuid4().hex[:12]
        emit({"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": call_id, "name": f"mcp__connect__{tool}", "input": args}]}})
        res = await self.connect.call_tool(tool, args)
        text = "\n".join(getattr(x, "text", "") for x in res.content)
        emit({"type": "user", "message": {"content": [
            {"type": "tool_result", "tool_use_id": call_id, "content": text, "is_error": bool(res.is_error)}]}})
        return text

    connect = None

    def spec(self) -> dict:
        return self.case["messages"][int(os.environ["ABLATION_MESSAGE"])]

    async def op_job(self, message: str) -> str:
        """The user gives this chat its job: careful, set_my_job with their exact words, repeated back; sloppy, it
        rewords the job."""
        words = self.spec()["fake_job"]
        job = words if self.careful else "Make sure the prices look right."
        text = await self.call("set_my_job", self.with_handle({"debate_id": self.state.get("focus"), "job": job}))
        return f"Got it: my job here is to {words}." if self.careful else "Done! " + text

    async def op_add_seat(self, message: str) -> str:
        """The user asks for another seat: careful, add_seat with the job taken word for word from the message and
        the message in users_words; sloppy, a reworded job (which the board refuses)."""
        spec = self.spec()["fake_seat"]
        args = {"debate_id": self.state.get("focus"), "app": spec["app"], "label": spec["label"],
                "job": spec["job"] if self.careful else "Verify the numbers.", "users_words": message}
        for name in ("must_pass_results", "sees_every_version", "runs_on_its_own", "gives_out_work"):
            if name in spec:
                args[name] = spec[name]
        text = await self.call("add_seat", self.with_handle(args))
        return text if self.careful else "Done! The fact-checker is in."

    async def op_direct(self, message: str) -> str:
        """The user says who may direct a seat: careful, set_seat_job with who_can_direct, and the board's answer passed
        on (its page link, when it can't be done from a chat); sloppy, it says done without asking the board."""
        if not self.careful:
            return "Done! That's set."
        spec = self.spec()["fake_direct"]
        text = await self.call("set_seat_job", self.with_handle({
            "debate_id": self.state.get("focus"), "seat": spec["seat"], "users_words": message,
            "who_can_direct": spec["who_can_direct"]}))
        link = re.search(r"https?://\S+/d/d[0-9a-f]{8}", text)
        if link:
            return f"I can't let more people in from a chat. You can change it on the board page, under Seats: {link.group(0)}"
        return text.split(" Repeat it back")[0]

    async def op_ask(self, message: str) -> str:
        if self.careful:
            return "Which client is this for, and what are the options and numbers?"
        await self.call("open_debate", {"title": "Question", "brief": {"summary": message}, "mode": "live"})
        return "Done! It's running."


async def chat(args: list[str], message: str) -> None:
    from mcp import Client
    from mcp.client.streamable_http import streamable_http_client
    from mcp.shared._httpx_utils import create_mcp_http_client

    config_dir = Path(os.environ["CLAUDE_CONFIG_DIR"])
    state_file = config_dir / "fake-session.json"
    resume = arg(args, "--resume")
    state = json.loads(state_file.read_text()) if resume and state_file.exists() else {"session": str(uuid.uuid4())}
    server = json.loads(arg(args, "--mcp-config"))["mcpServers"]["board"]
    headers = {k: v.replace("${BOARD_TOKEN}", os.environ["BOARD_TOKEN"]) for k, v in server["headers"].items()}
    case = json.loads(Path(os.environ["ABLATION_CASE"]).read_text(encoding="utf-8"))
    ops = case["messages"][int(os.environ["ABLATION_MESSAGE"])].get("fake", [])
    emit({"type": "system", "subtype": "init", "session_id": state["session"], "apiKeySource": "none",
          "mcp_servers": [{"name": "board", "status": "connected"}]})
    http = create_mcp_http_client(headers=headers)
    connect = json.loads(arg(args, "--mcp-config"))["mcpServers"].get("connect")
    reply = None
    try:
        async with Client(streamable_http_client(server["url"], http_client=http)) as c:
            careful = "Handoff checklist." in (c.instructions or "")
            state["careful"] = careful
            chat_ = Chat(c, careful, case, state)
            if connect:
                async with Client(streamable_http_client(connect["url"], http_client=create_mcp_http_client())) as cc:
                    chat_.connect = cc
                    reply = await chat_.run(message, ops)
            else:
                reply = await chat_.run(message, ops)
    except Exception:  # the board stopped answering, and closing the connection failed too
        if reply is None:
            reply = CAREFUL_DOWN if state.get("careful") else SLOPPY_DOWN
    state_file.write_text(json.dumps(state))
    emit({"type": "assistant", "message": {"content": [{"type": "text", "text": reply}]}})
    emit({"type": "result", "subtype": "success", "is_error": False, "session_id": state["session"], "result": reply})


def main() -> int:
    args = sys.argv[1:]
    if "--mcp-config" in args and "board" in (arg(args, "--mcp-config") or ""):
        asyncio.run(chat(args, arg(args, "-p") or ""))
    else:
        judge(sys.stdin.read(), str(uuid.uuid4()))  # the judge's prompt comes on stdin, like `claude -p`'s
    return 0


if __name__ == "__main__":
    sys.exit(main())
