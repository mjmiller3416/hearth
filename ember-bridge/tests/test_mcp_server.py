"""The bridge's MCP endpoint, spoken to over real HTTP the way the Claude CLI does."""

from __future__ import annotations

import asyncio
import json
import threading
import urllib.error
import urllib.request
from typing import Any, Iterator

import pytest

from ember_bridge.govee import GoveeClient
from ember_bridge.hub import HubUnavailable
from ember_bridge.log import EmberLogger
from ember_bridge.mcp_server import McpServer, McpSession, ToolResult
from ember_bridge.tools import ToolRegistry, TurnContext

LOG = EmberLogger("ember-test", "error")
TOOLS = [{"name": "echo", "description": "Says it back.", "inputSchema": {"type": "object", "properties": {"text": {"type": "string"}}}}]


class Served:
    """An MCP server with its event loop on a thread."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict[str, Any]]] = []
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        self.thread.start()
        self.server = McpServer(self._call, LOG)
        self.server.start(self.loop)

    async def _call(self, session: McpSession, name: str, arguments: dict[str, Any]) -> ToolResult:
        self.calls.append((session.key, name, arguments))
        if name == "boom":
            raise RuntimeError("bug")
        if name == "refuse":
            return ToolResult("Refused: the list is locked.", True)
        return ToolResult(f"turn={session.turn} said={arguments.get('text')}")

    def stop(self) -> None:
        self.server.stop()
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(5)


@pytest.fixture
def served() -> Iterator[Served]:
    it = Served()
    yield it
    it.stop()


def post(session: McpSession, message: Any, secret: str | None = None, url: str | None = None) -> tuple[int, Any]:
    request = urllib.request.Request(
        url or session.url,
        data=json.dumps(message).encode(),
        headers={"Content-Type": "application/json", "Accept": "application/json, text/event-stream", "Authorization": f"Bearer {secret or session.secret}"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            raw = response.read()
            return response.status, json.loads(raw) if raw else None
    except urllib.error.HTTPError as exc:
        return exc.code, None


def rpc(method: str, params: dict[str, Any] | None = None, request_id: int | None = 1) -> dict[str, Any]:
    message: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
    if request_id is not None:
        message["id"] = request_id
    if params is not None:
        message["params"] = params
    return message


def test_handshake_list_and_call(served: Served) -> None:
    session = served.server.open_session(TOOLS)
    session.turn = "t_7"

    status, answer = post(session, rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "claude-code", "version": "2"}}))
    assert status == 200
    assert answer["result"]["protocolVersion"] == "2025-06-18"
    assert answer["result"]["capabilities"] == {"tools": {"listChanged": False}}
    assert answer["result"]["serverInfo"]["name"] == "ember"

    assert post(session, rpc("notifications/initialized", request_id=None)) == (202, None)
    assert post(session, rpc("ping"))[1]["result"] == {}
    assert post(session, rpc("tools/list"))[1]["result"] == {"tools": TOOLS}

    status, answer = post(session, rpc("tools/call", {"name": "echo", "arguments": {"text": "hi"}}, request_id=9))
    assert status == 200 and answer["id"] == 9
    assert answer["result"] == {"content": [{"type": "text", "text": "turn=t_7 said=hi"}], "isError": False}
    assert served.calls == [(session.key, "echo", {"text": "hi"})]


def test_an_unknown_protocol_version_gets_one_the_server_speaks(served: Served) -> None:
    session = served.server.open_session(TOOLS)
    _, answer = post(session, rpc("initialize", {"protocolVersion": "1999-01-01"}))
    assert answer["result"]["protocolVersion"] == "2025-06-18"


def test_a_refusal_and_a_crash_are_answers_not_transport_errors(served: Served) -> None:
    session = served.server.open_session(TOOLS)
    _, refused = post(session, rpc("tools/call", {"name": "refuse", "arguments": {}}))
    assert refused["result"] == {"content": [{"type": "text", "text": "Refused: the list is locked."}], "isError": True}
    status, crashed = post(session, rpc("tools/call", {"name": "boom", "arguments": {}}))
    assert status == 200 and crashed["result"]["isError"] is True
    _, unknown = post(session, rpc("resources/list"))
    assert unknown["error"]["code"] == -32601


def test_each_process_has_its_own_address_and_secret(served: Served) -> None:
    first = served.server.open_session(TOOLS)
    second = served.server.open_session([])
    assert first.url != second.url and first.secret != second.secret
    assert first.url.startswith("http://127.0.0.1:")

    # The wrong secret, another session's secret, no such session: all the same 404, no tool run.
    assert post(first, rpc("tools/list"), secret="wrong")[0] == 404
    assert post(first, rpc("tools/list"), secret=second.secret)[0] == 404
    assert post(first, rpc("tools/list"), url=first.url + "x")[0] == 404
    assert post(second, rpc("tools/list"))[1]["result"] == {"tools": []}
    assert served.calls == []

    served.server.close_session(first)
    assert post(first, rpc("tools/list"))[0] == 404


def test_the_config_names_only_this_server(served: Served) -> None:
    session = served.server.open_session(TOOLS)
    config = session.config()
    assert list(config) == ["mcpServers"] and list(config["mcpServers"]) == ["ember"]
    entry = config["mcpServers"]["ember"]
    assert entry == {"type": "http", "url": session.url, "headers": {"Authorization": f"Bearer {session.secret}"}}


def test_claude_hanging_up_mid_connection_prints_no_traceback(served: Served, capsys: pytest.CaptureFixture[str]) -> None:
    # A Claude process that is stopped resets the connection it held open.
    import socket
    import struct
    import time

    sock = socket.create_connection(("127.0.0.1", served.server.port))
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))  # close with a reset
    sock.sendall(b"POST /mc")  # half a request line: the server is left waiting for the rest
    time.sleep(0.1)
    sock.close()
    time.sleep(0.4)
    assert capsys.readouterr().err == "", "a hang-up is normal and must not look like a fault in the journal"


def test_get_is_refused(served: Served) -> None:
    session = served.server.open_session(TOOLS)
    request = urllib.request.Request(session.url, headers={"Authorization": f"Bearer {session.secret}"}, method="GET")
    with pytest.raises(urllib.error.HTTPError) as caught:
        urllib.request.urlopen(request, timeout=10)
    assert caught.value.code == 405


# ---------------------------------------------------------------- what Claude is told when Hearth doesn't answer


class LostHub:
    """A hub that lists two tools and whose every tool call ends in `error`."""

    def __init__(self, error: HubUnavailable) -> None:
        self.error = error

    async def list_tools(self) -> list[dict[str, Any]]:
        return [
            {"name": "set_timer", "title": "Set a timer", "description": "Start a timer.", "input_schema": {"type": "object", "properties": {}}, "read_only": False},
            {"name": "list_timers", "title": "List timers", "description": "What is running.", "input_schema": {"type": "object", "properties": {}}, "read_only": True},
        ]  # fmt: skip

    async def call_tool(
        self, turn_id: str | None, name: str, arguments: dict[str, Any], device: str | None = None, speaker: str | None = None
    ) -> dict[str, Any]:
        raise self.error


def told_after(error: HubUnavailable, tool: str) -> ToolResult:
    async def scenario() -> ToolResult:
        registry = ToolRegistry(LostHub(error), GoveeClient("", LOG), LOG)  # type: ignore[arg-type]
        await registry.refresh()
        return await registry.run(TurnContext("t_1"), tool, {})

    return asyncio.run(scenario())


def test_a_call_that_may_have_reached_hearth_is_not_called_not_done() -> None:
    # The request went out and no answer came back: Hearth may have set the timer all the same.
    lost = told_after(HubUnavailable("ReadTimeout"), "set_timer")
    assert lost.is_error and "NOT done" not in lost.text
    assert "It may not have happened, or it may" in lost.text and "don't try it again" in lost.text
    # It certainly never got there (nothing listening, Hearth restarting): not done, as before.
    refused = told_after(HubUnavailable("ConnectError", reached=False), "set_timer")
    assert refused.is_error and "this was NOT done" in refused.text
    # A read changes nothing either way: it just couldn't be reached.
    read = told_after(HubUnavailable("ReadTimeout"), "list_timers")
    assert read.is_error and "couldn't be reached" in read.text and "may" not in read.text
