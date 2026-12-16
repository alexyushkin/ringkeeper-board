"""Read-only tool relay. Each debate turn gets this as its only MCP server.

The relay runs inside the Board and is the only thing holding the Ringkeeper pass. For one turn it
issues a short-lived token tied to that debate, so a model (or a shell the model controls) can only
reach the read-only tools of that debate's client, and only until the turn ends. Every call is
logged for the transcript. Background debates are read-only, always: write tools are not offered, and a call
to one anyway is refused and logged, even when the user approved that write for a chat (grants are checked
by Ringkeeper Connect for the user's own chats, never here)."""

from __future__ import annotations

import asyncio
import json
import threading
import time
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from typing import Any

import mcp_types as types
from mcp import Client
from mcp.server.lowlevel.server import Server
from mcp.server.transport_security import TransportSecuritySettings

from board.agents import McpSpec
from board.config import Settings
from board.engine import Step
from board.models import Debate, ToolCall
from board.store import Store

SEP = "__"
TOOLS_CACHE_SECONDS = 300

UpstreamFactory = Callable[[str, str], AbstractAsyncContextManager[Client]]  # (service, project) -> Client


def is_read_only(tool: types.Tool) -> bool:
    ann = tool.annotations
    return bool(ann and ann.read_only_hint is True)


def summarize(value: Any, n: int = 200) -> str:
    if isinstance(value, types.CallToolResult):
        texts = [b.text for b in value.content if isinstance(b, types.TextContent)]
        value = " ".join(texts) if texts else (value.structured_content or "(no text)")
        if isinstance(value, str) is False:
            value = json.dumps(value, default=str)
    s = value if isinstance(value, str) else json.dumps(value, default=str, ensure_ascii=False)
    s = " ".join(s.split())
    return s if len(s) <= n else s[: n - 1] + "…"


def gateway_upstream(settings: Settings) -> UpstreamFactory:
    """Connect to one Ringkeeper gateway service endpoint, scoped to one project."""
    from mcp.client.streamable_http import streamable_http_client
    from mcp.shared._httpx_utils import create_mcp_http_client

    def factory(service: str, project: str) -> AbstractAsyncContextManager[Client]:
        headers = {"Authorization": f"Bearer {settings.gateway_pass}", "x-ringkeeper-project": project}
        url = f"{settings.gateway_url.rstrip('/')}/mcp/{service}"
        return Client(streamable_http_client(url, http_client=create_mcp_http_client(headers=headers)))

    return factory


class Relay:
    def __init__(self, store: Store, settings: Settings, upstream: UpstreamFactory | None = None,
                 clock=time.time):
        self.store = store
        self.s = settings
        self.upstream = upstream or gateway_upstream(settings)
        self.clock = clock
        self._cache: dict[str, tuple[float, list[tuple[str, types.Tool]]]] = {}
        self._thread: threading.Thread | None = None

    # --- per-turn access ---------------------------------------------------------------

    @property
    def url(self) -> str:
        return f"http://{self.s.relay_host}:{self.s.relay_port}/mcp"

    def open(self, debate: Debate, step: Step) -> McpSpec:
        token = self.store.issue_relay_token(debate.id, step.round, step.author,
                                             debate.settings.turn_timeout + 120)
        return McpSpec(url=self.url, token=token)

    def close(self, spec: McpSpec) -> None:
        self.store.revoke_relay_token(spec.token)

    def project_for(self, client: str) -> str:
        return self.s.client_projects.get(client, client)

    # --- tool listing and calls (transport-independent, so tests can call them) ---------

    async def upstream_tools(self, client: str) -> list[tuple[str, types.Tool]]:
        hit = self._cache.get(client)
        if hit and self.clock() - hit[0] < TOOLS_CACHE_SECONDS:
            return hit[1]
        found: list[tuple[str, types.Tool]] = []
        for service in self.s.gateway_services:
            async with self.upstream(service, self.project_for(client)) as up:
                result = await up.list_tools()
                found += [(service, t) for t in result.tools]
        self._cache[client] = (self.clock(), found)
        return found

    async def list_tools(self, debate_id: str) -> list[types.Tool]:
        debate = self.store.get_debate(debate_id)
        if not debate or not debate.client:
            return []
        out = []
        for service, tool in await self.upstream_tools(debate.client):
            if not is_read_only(tool):
                continue
            out.append(tool.model_copy(update={
                "name": f"{service}{SEP}{tool.name}",
                "description": f"[{service}, read-only, client {debate.client}] {tool.description or ''}".strip(),
            }))
        return out

    async def call_tool(self, debate_id: str, round_: int, author: str, name: str,
                        arguments: dict[str, Any] | None) -> types.CallToolResult:
        debate = self.store.get_debate(debate_id)
        client = debate.client if debate else ""
        service, _, tool_name = name.partition(SEP)
        args = arguments or {}

        def log(allowed: bool, result: str) -> None:
            self.store.add_tool_call(ToolCall(
                debate_id=debate_id, round=round_, author=author, client=client or "", tool=name,
                args_summary=summarize(args, 160), result_summary=result, allowed=allowed,
                created_at=self.clock()))

        def refuse(why: str) -> types.CallToolResult:
            log(False, why)
            return types.CallToolResult(content=[types.TextContent(text=why)], is_error=True)

        if not client:
            return refuse("This debate has no client, so no client tools are available.")
        if service not in self.s.gateway_services:
            return refuse(f"There is no tool called '{name}'.")
        tools = {(s, t.name): t for s, t in await self.upstream_tools(client)}
        tool = tools.get((service, tool_name))
        if tool is None:
            return refuse(f"There is no tool called '{name}'.")
        if not is_read_only(tool):
            return refuse(f"Background debates are read-only, even when the user approved this write for a chat, "
                          f"so '{name}' was not run. Describe the change you would make instead.")
        try:
            async with self.upstream(service, self.project_for(client)) as up:
                result = await up.call_tool(tool_name, args)
        except Exception as e:  # the model should see a plain error, not a crash
            return refuse(f"The {service} connection did not answer: {e}")
        log(True, summarize(result))
        return result

    # --- the HTTP endpoint the CLIs connect to ------------------------------------------

    def _auth(self, ctx) -> tuple[str, int, str]:
        req = getattr(ctx, "request", None)
        header = req.headers.get("authorization", "") if req is not None else ""
        token = header.removeprefix("Bearer ").strip()
        found = self.store.check_relay_token(token) if token else None
        if not found:
            raise PermissionError("This turn's access has ended or the token is wrong.")
        return found

    def server(self) -> Server:
        async def on_list_tools(ctx, params):
            debate_id, _, _ = self._auth(ctx)
            return types.ListToolsResult(tools=await self.list_tools(debate_id))

        async def on_call_tool(ctx, params: types.CallToolRequestParams):
            debate_id, round_, author = self._auth(ctx)
            return await self.call_tool(debate_id, round_, author, params.name, params.arguments)

        return Server("ringkeeper-board-relay", on_list_tools=on_list_tools, on_call_tool=on_call_tool,
                      instructions="Read-only access to one client's data for this debate turn.")

    def asgi_app(self):
        inner = self.server().streamable_http_app(
            json_response=True, stateless_http=True, host=self.s.relay_host,
            transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False))
        store = self.store

        async def app(scope, receive, send):
            if scope["type"] == "http":
                headers = {k.decode().lower(): v.decode() for k, v in scope.get("headers", [])}
                token = headers.get("authorization", "").removeprefix("Bearer ").strip()
                if not token or not store.check_relay_token(token):
                    await send({"type": "http.response.start", "status": 401,
                                "headers": [(b"content-type", b"text/plain")]})
                    await send({"type": "http.response.body", "body": b"turn access ended or token wrong"})
                    return
            await inner(scope, receive, send)

        return app

    def start_in_thread(self) -> None:
        """Serve the relay on relay_host:relay_port in a daemon thread (used by the CLI and runner)."""
        import uvicorn

        if self._thread:
            return
        config = uvicorn.Config(self.asgi_app(), host=self.s.relay_host, port=self.s.relay_port,
                                log_level="warning", lifespan="on")
        server = uvicorn.Server(config)
        self._thread = threading.Thread(target=lambda: asyncio.run(server.serve()), daemon=True)
        self._thread.start()
        for _ in range(100):
            if server.started:
                return
            time.sleep(0.05)
        raise RuntimeError(f"The tool relay could not start on port {self.s.relay_port}.")
