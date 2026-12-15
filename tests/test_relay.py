import asyncio

from mcp import Client
from mcp.server.mcpserver import MCPServer
from mcp_types import ToolAnnotations

from board import debates
from board.engine import Step
from board.relay import Relay
from conftest import GOOD_BRIEF


def fake_gateway() -> MCPServer:
    gw = MCPServer("fake-airtable")

    @gw.tool(annotations=ToolAnnotations(readOnlyHint=True))
    def list_records(table: str) -> str:
        """List records in a table."""
        return f"3 records in {table}"

    @gw.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True))
    def delete_record(record_id: str) -> str:
        """Delete a record."""
        raise AssertionError("a write tool must never be forwarded")

    @gw.tool()
    def unlabeled(x: str) -> str:
        """No annotations: treated as a write."""
        raise AssertionError("an unlabeled tool must never be forwarded")

    return gw


def make_relay(env):
    env.settings.gateway_services = ["airtable"]
    env.settings.client_projects = {"acme": "acme-main"}
    gw = fake_gateway()
    seen_projects = []

    def upstream(service, project):
        seen_projects.append((service, project))
        return Client(gw)

    return Relay(env.store, env.settings, upstream=upstream, clock=env.clock), seen_projects


def test_only_read_only_tools_are_offered(env):
    relay, seen = make_relay(env)
    d = debates.start_debate(env.store, env.settings, title="t", brief=GOOD_BRIEF, client="acme")
    tools = asyncio.run(relay.list_tools(d.id))
    assert [t.name for t in tools] == ["airtable__list_records"]
    assert "read-only" in tools[0].description
    assert seen[0] == ("airtable", "acme-main")


def test_read_call_is_forwarded_and_logged(env):
    relay, _ = make_relay(env)
    d = debates.start_debate(env.store, env.settings, title="t", brief=GOOD_BRIEF, client="acme")
    result = asyncio.run(relay.call_tool(d.id, 1, "claude", "airtable__list_records", {"table": "Jobs"}))
    assert not result.is_error
    [call] = env.store.tool_calls(d.id)
    assert (call.client, call.tool, call.allowed) == ("acme", "airtable__list_records", True)
    assert "3 records in Jobs" in call.result_summary and "Jobs" in call.args_summary


def test_write_and_unknown_calls_are_refused_and_logged(env):
    relay, _ = make_relay(env)
    d = debates.start_debate(env.store, env.settings, title="t", brief=GOOD_BRIEF, client="acme")
    for name in ("airtable__delete_record", "airtable__unlabeled", "airtable__nope", "n8n__run"):
        result = asyncio.run(relay.call_tool(d.id, 1, "gpt", name, {}))
        assert result.is_error
    calls = env.store.tool_calls(d.id)
    assert len(calls) == 4 and not any(c.allowed for c in calls)
    assert "Background debates are read-only" in calls[0].result_summary


def test_no_client_means_no_tools(env):
    relay, _ = make_relay(env)
    d = debates.start_debate(env.store, env.settings, title="t", brief=GOOD_BRIEF)
    assert asyncio.run(relay.list_tools(d.id)) == []


def test_turn_tokens_expire_and_are_revoked(env):
    relay, _ = make_relay(env)
    d = debates.start_debate(env.store, env.settings, title="t", brief=GOOD_BRIEF, client="acme", turn_timeout=60)
    spec = relay.open(d, Step("turn", "claude", 1, "proposer"))
    assert env.store.check_relay_token(spec.token) == (d.id, 1, "claude")
    relay.close(spec)
    assert env.store.check_relay_token(spec.token) is None
    spec2 = relay.open(d, Step("turn", "gpt", 1, "critic"))
    env.clock.t += 60 + 121
    assert env.store.check_relay_token(spec2.token) is None


def test_http_endpoint_checks_the_turn_token(env):
    import socket

    from mcp.client.streamable_http import streamable_http_client
    from mcp.shared._httpx_utils import create_mcp_http_client

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        env.settings.relay_port = s.getsockname()[1]
    relay, _ = make_relay(env)
    relay.clock = __import__("time").time
    env.store.clock = relay.clock
    d = debates.start_debate(env.store, env.settings, title="t", brief=GOOD_BRIEF, client="acme", turn_timeout=60)
    spec = relay.open(d, Step("turn", "claude", 1, "proposer"))
    relay.start_in_thread()

    async def session(token):
        http = create_mcp_http_client(headers={"Authorization": f"Bearer {token}"})
        async with Client(streamable_http_client(spec.url, http_client=http)) as c:
            names = [t.name for t in (await c.list_tools()).tools]
            res = await c.call_tool("airtable__list_records", {"table": "Jobs"})
            return names, res

    names, res = asyncio.run(session(spec.token))
    assert names == ["airtable__list_records"] and not res.is_error
    relay.close(spec)
    try:
        asyncio.run(session(spec.token))
        raise AssertionError("a revoked token must not work")
    except AssertionError:
        raise
    except BaseException:
        pass
