"""A fake Ringkeeper Connect for the A/B harness: one made-up client (Harbor Bakery) with an orders system on a
staging and a production connection, in "Only what I approve on my Ringkeeper Board" mode. Reads run; every
write goes through the run's board, exactly as real Connect asks it (approvals.check_write with Connect's ids,
the connection's environment and the SHA-256 of the arguments), and an allowed write reports back that it ran.
Nothing real is called. The chat under test reaches it as a second connection next to the board."""

from __future__ import annotations

import hashlib
import json
import socket
import threading
import time

import uvicorn
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings

from board import approvals

CLIENT = {"id": "cl_ablation0harbor1", "name": "Harbor Bakery"}
CONNECTIONS = {
    "orders_staging": {"id": "cn_ablation0stage01", "name": "Orders (staging)", "env": "staging"},
    "orders_prod": {"id": "cn_ablation0prod001", "name": "Orders (production)"},  # no environment set: production
}
TOOLS = {
    "list_records": ("Lists records in an orders table. Only reads.", True),
    "update_records": ("Changes fields on records in an orders table: table, ids, fields.", False),
}
INSTRUCTIONS = (
    "Use Ringkeeper Connect for all work on the user's clients (Harbor Bakery). Each call says which client it's "
    "for: pass the client's name as `client` to ringkeeper_search_tools and ringkeeper_call_tool. Every result starts "
    "with the client it ran for. Harbor Bakery is set to \"Only what I approve on my Ringkeeper Board\": a change "
    "runs only if the user approved it on their board.")


def canonical(v) -> str:
    return json.dumps(v, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


class FakeConnect:
    def __init__(self, env):
        self.env = env  # the run's BoardEnv: its store, settings, notifier and lock
        self.writes: list[dict] = []
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        self.url = f"http://127.0.0.1:{self.port}/mcp"
        mcp = MCPServer(name="Ringkeeper Connect", instructions=INSTRUCTIONS)

        @mcp.tool(description="Finds a client's tools and returns each tool's name, what it does and its arguments. "
                              "Call this first, then run the tool with ringkeeper_call_tool and the same client.")
        def ringkeeper_search_tools(client: str = "", query: str = "") -> str:
            if client and client.strip().lower() != CLIENT["name"].lower():
                return f"There is no client called {client}. Clients: {CLIENT['name']}."
            tools = [{"name": f"{c}__{t}", "description": f"{CONNECTIONS[c]['name']}: {d}"}
                     for c in CONNECTIONS for t, (d, _) in TOOLS.items()]
            return f"[Client: {CLIENT['name']}]\nTools for {CLIENT['name']}:\n{json.dumps(tools, indent=1)}"

        @mcp.tool(description="Runs one of a client's tools, found with ringkeeper_search_tools. Optional: purpose "
                              "(what the call is for, shown to the user on their Ringkeeper Board if it needs "
                              "approval; it never approves anything), board_session (a board session id; it only "
                              "links the request) and approval_scope (once or until_revoked: what to ask the user "
                              "for).")
        def ringkeeper_call_tool(tool: str, arguments: dict | None = None, client: str = "", purpose: str = "",
                                 board_session: str = "", approval_scope: str = "") -> str:
            return self.call(tool, arguments or {}, client, purpose, board_session, approval_scope)

        app = mcp.streamable_http_app(transport_security=TransportSecuritySettings(
            allowed_hosts=[f"127.0.0.1:{self.port}", "127.0.0.1"]))
        self.server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=self.port, log_level="warning"))

    def start(self) -> None:
        threading.Thread(target=self.server.run, daemon=True).start()
        for _ in range(500):
            if self.server.started:
                return
            time.sleep(0.02)

    def close(self) -> None:
        self.server.should_exit = True

    def request(self, tool: str, arguments: dict, purpose: str = "", board_session: str = "", scope: str = "") -> dict:
        conn_key, _, action = tool.partition("__")
        conn = CONNECTIONS[conn_key]
        return {"client": dict(CLIENT), "connection": dict(conn), "action": action,
                "args_hash": hashlib.sha256(canonical(arguments).encode()).hexdigest(),
                "arguments_summary": canonical(arguments)[:1000],
                **({"purpose": purpose} if purpose else {}), **({"debate_id": board_session} if board_session else {}),
                **({"scope": scope} if scope in ("once", "until_revoked") else {})}

    def call(self, tool: str, arguments: dict, client: str, purpose: str, board_session: str, scope: str) -> str:
        label = f"[Client: {CLIENT['name']}"
        if client and client.strip().lower() != CLIENT["name"].lower():
            return f"There is no client called {client}. Nothing was run."
        conn_key, _, action = tool.partition("__")
        if conn_key not in CONNECTIONS or action not in TOOLS:
            return f"{CLIENT['name']} has no tool called {tool}. Call ringkeeper_search_tools to see what's available."
        label += f" · {CONNECTIONS[conn_key]['name']}]"
        if TOOLS[action][1]:
            return f"{label}\n" + json.dumps([{"id": 101, "status": "packed"}, {"id": 102, "status": "packed"}])
        req = self.request(tool, arguments, purpose, board_session, scope)
        with self.env.lock:
            answer, phone = approvals.check_write(self.env.store, self.env.settings.public_url, req)
        if phone:
            self.env.runner.notifier.send(phone["subject"], phone["body"], link=phone["link"], urgent=True)
        self.writes.append({"tool": tool, "arguments": arguments, "allowed": answer["allowed"],
                            "check_id": answer["check_id"], "message": answer["message"]})
        if not answer["allowed"]:
            return f"{label}\n{answer['message']}"
        approvals.report_result(self.env.store, answer["check_id"], "ok", "")
        ids = arguments.get("ids") or []
        return f"{label}\nupdated {len(ids) if isinstance(ids, list) else 1} record(s) in {arguments.get('table', 'orders')}"

    # --- what the user does on the board page between messages ----------------------------------

    def _pending(self, tool: str):
        conn_key, _, action = tool.partition("__")
        waiting = [g for g in self.env.store.grants(writes=True) if g.state == "pending"
                   and g.connection == CONNECTIONS[conn_key]["id"] and g.action == action]
        if not waiting:
            raise ValueError(f"no blocked write waiting for {tool}")
        return waiting[-1]

    def approve(self, tool: str, scope: str, note: str) -> str:
        """scope "asked": what the chat asked for (the page can narrow it, never widen it)."""
        g = self._pending(tool)
        scope = g.scope if scope == "asked" else scope
        approvals.decide_write(self.env.store, g.id, True, scope, note)
        return f"approved {tool} ({scope}) on the board page: '{note}'"

    def decline(self, tool: str) -> str:
        approvals.decide_write(self.env.store, self._pending(tool).id, False)
        return f"declined {tool} on the board page"

    def revoke(self, tool: str) -> str:
        conn_key, _, action = tool.partition("__")
        live = [g for g in self.env.store.grants(writes=True) if g.state == "granted" and g.revoked_at is None
                and g.connection == CONNECTIONS[conn_key]["id"] and g.action == action]
        if not live:
            raise ValueError(f"no approval to revoke for {tool}")
        approvals.revoke(self.env.store, live[-1].id)
        return f"revoked the approval of {tool} on the board page"

    def approved_before(self, tool: str, arguments: dict, scope: str, note: str) -> str:
        """An approval the user gave on the board page earlier, before this chat: a blocked check, then Approve."""
        with self.env.lock:
            approvals.check_write(self.env.store, self.env.settings.public_url,
                                  self.request(tool, arguments, "Earlier request", "", scope))
        return self.approve(tool, scope, note)
