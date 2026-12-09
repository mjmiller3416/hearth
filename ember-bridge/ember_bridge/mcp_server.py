"""The bridge's own MCP server: the only tools Claude gets besides the web.

A small HTTP endpoint on 127.0.0.1 inside the bridge's process, speaking MCP's streamable
HTTP transport the plain way: each POST carries one JSON-RPC message and is answered with
JSON. That is all the Claude Code CLI needs for tools (initialize, tools/list, tools/call).

Why HTTP in-process rather than a stdio server the CLI starts: the tools need the bridge's
live state (which turn is asking, the hub connection, the Govee cache). A stdio child would
be a second program per Claude process that has to be handed the bridge token and call back
in. Here nothing leaves the process and no secret is passed along.

Every Claude process gets its own address (`/mcp/<key>`) and its own bearer secret, so a tool
call always belongs to exactly one process, and through it to the turn that process is
answering. Nothing else on the machine can call a tool without that secret.
"""

from __future__ import annotations

import asyncio
import hmac
import json
import secrets
import sys
import threading
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Awaitable, Callable

from .log import EmberLogger

#: The name Claude sees: tools appear as `mcp__ember__<tool>`.
SERVER_NAME = "ember"
#: MCP protocol versions this server can speak; the client's choice is echoed when it is one.
PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
#: The longest a tool call may take. The CLI gives an HTTP MCP request 60 seconds.
TOOL_TIMEOUT_SECONDS = 50.0
#: The largest request body read (a tool call's arguments are tiny).
MAX_BODY_BYTES = 1_000_000


@dataclass
class ToolResult:
    """What a tool hands back to Claude: text to read, and whether it is a refusal or failure."""

    text: str
    is_error: bool = False


@dataclass
class McpSession:
    """One Claude process's private address on the server."""

    key: str
    secret: str
    url: str
    #: The turn this process is answering right now (set by the brain), or None between turns.
    turn: Any = None
    #: Tool descriptors frozen when the process started, so its list never changes under it.
    tools: list[dict[str, Any]] = field(default_factory=list)

    def config(self) -> dict[str, Any]:
        """The `--mcp-config` document that points the CLI at this session, and nothing else."""
        return {
            "mcpServers": {
                SERVER_NAME: {
                    "type": "http",
                    "url": self.url,
                    "headers": {"Authorization": f"Bearer {self.secret}"},
                }
            }
        }


#: (session, tool name, arguments) -> the result. Runs on the bridge's event loop.
ToolCaller = Callable[[McpSession, str, dict[str, Any]], Awaitable[ToolResult]]


class _QuietServer(ThreadingHTTPServer):
    """The local tool server, without a traceback each time Claude hangs up.

    A Claude process is stopped when it is no longer needed, and the connection it held open
    is reset. The standard server prints a whole traceback for that, which reads like a fault
    in the journal and buries real ones. Any other error is still reported as before.
    """

    daemon_threads = True

    def handle_error(self, request: Any, client_address: Any) -> None:
        if isinstance(sys.exc_info()[1], (ConnectionError, TimeoutError)):
            return
        super().handle_error(request, client_address)


class McpServer:
    """Serves tools to the bridge's Claude processes over local HTTP."""

    def __init__(self, call_tool: ToolCaller, log: EmberLogger) -> None:
        self.call_tool = call_tool
        self.log = log
        self._sessions: dict[str, McpSession] = {}
        self._lock = threading.Lock()
        self._httpd: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self.port = 0

    # ------------------------------------------------------------------ lifecycle

    def start(self, loop: asyncio.AbstractEventLoop) -> None:
        """Listen on a free port of 127.0.0.1. Tool calls run on `loop`."""
        self._loop = loop
        server = self

        class Handler(_Handler):
            mcp = server

        self._httpd = _QuietServer(("127.0.0.1", 0), Handler)
        self.port = self._httpd.server_address[1]
        self._thread = threading.Thread(target=self._httpd.serve_forever, name="ember-mcp", daemon=True)
        self._thread.start()
        self.log.info("mcp.listening", port=self.port)

    def stop(self) -> None:
        """Stop listening."""
        if self._httpd is not None:
            self._httpd.shutdown()
            self._httpd.server_close()
            self._httpd = None

    # ------------------------------------------------------------------ sessions

    def open_session(self, tools: list[dict[str, Any]]) -> McpSession:
        """A new private address for one Claude process, offering `tools`."""
        key = secrets.token_urlsafe(12)
        session = McpSession(
            key=key, secret=secrets.token_urlsafe(32), url=f"http://127.0.0.1:{self.port}/mcp/{key}", tools=list(tools)
        )
        with self._lock:
            self._sessions[key] = session
        return session

    def close_session(self, session: McpSession) -> None:
        """Forget a session: its address stops answering."""
        with self._lock:
            self._sessions.pop(session.key, None)

    def _session(self, key: str) -> McpSession | None:
        with self._lock:
            return self._sessions.get(key)

    # ------------------------------------------------------------------ JSON-RPC

    def handle(self, session: McpSession, message: Any) -> dict[str, Any] | None:
        """Answer one JSON-RPC message. None for a notification (nothing to send back)."""
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0" or not isinstance(message.get("method"), str):
            return _error(message.get("id") if isinstance(message, dict) else None, -32600, "Invalid Request")
        method = message["method"]
        request_id = message.get("id")
        params = message.get("params") if isinstance(message.get("params"), dict) else {}
        if "id" not in message:
            return None  # notifications/initialized and friends
        if method == "initialize":
            asked = params.get("protocolVersion")
            return _result(
                request_id,
                {
                    "protocolVersion": asked if asked in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0],
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": SERVER_NAME, "title": "Ember", "version": "1"},
                },
            )
        if method == "ping":
            return _result(request_id, {})
        if method == "tools/list":
            return _result(request_id, {"tools": session.tools})
        if method == "tools/call":
            name = params.get("name")
            arguments = params.get("arguments")
            if not isinstance(name, str):
                return _error(request_id, -32602, "Name the tool.")
            outcome = self._run_tool(session, name, arguments if isinstance(arguments, dict) else {})
            return _result(
                request_id, {"content": [{"type": "text", "text": outcome.text}], "isError": outcome.is_error}
            )
        return _error(request_id, -32601, f"Method not found: {method}")

    def _run_tool(self, session: McpSession, name: str, arguments: dict[str, Any]) -> ToolResult:
        """Run a tool on the bridge's event loop and wait for it (this is an HTTP worker thread)."""
        if self._loop is None:
            return ToolResult("The bridge is shutting down.", True)
        future = asyncio.run_coroutine_threadsafe(self.call_tool(session, name, arguments), self._loop)
        try:
            return future.result(TOOL_TIMEOUT_SECONDS)
        except TimeoutError:
            future.cancel()
            return ToolResult("That took too long and was stopped. It may not have happened.", True)
        except Exception as exc:  # a bug in a tool must not take the server down
            self.log.error("mcp.tool_crashed", tool=name, why=type(exc).__name__)
            return ToolResult("That didn't work: something went wrong inside Ember.", True)


def _result(request_id: Any, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": request_id, "result": result}


def _error(request_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}


class _Handler(BaseHTTPRequestHandler):
    """HTTP for the MCP endpoint: POST a JSON-RPC message, get JSON back."""

    mcp: McpServer
    protocol_version = "HTTP/1.1"
    server_version = "EmberMCP/1"

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 (the base class's name)
        """Silence the base class's access log: the bridge logs tool calls itself."""

    def _send(self, status: int, body: bytes = b"", content_type: str = "application/json", extra: dict[str, str] | None = None) -> None:
        self.send_response(status)
        if body:
            self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        for name, value in (extra or {}).items():
            self.send_header(name, value)
        self.end_headers()
        if body:
            self.wfile.write(body)

    def _authorized(self) -> McpSession | None:
        """The session this request belongs to, when its path and bearer secret both match."""
        parts = self.path.split("?", 1)[0].strip("/").split("/")
        if len(parts) != 2 or parts[0] != "mcp":
            return None
        session = self.mcp._session(parts[1])
        given = self.headers.get("Authorization", "")
        if session is None or not hmac.compare_digest(given.encode(), f"Bearer {session.secret}".encode()):
            return None
        return session

    def do_POST(self) -> None:  # noqa: N802 (the base class's name)
        session = self._authorized()
        if session is None:
            # 404, not 401: a 401 would send the CLI looking for an OAuth sign-in.
            self._send(404, b'{"error":"not found"}')
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = -1
        if length < 0 or length > MAX_BODY_BYTES:
            self._send(413, b'{"error":"too large"}')
            return
        try:
            message = json.loads(self.rfile.read(length) or b"null")
        except ValueError:
            self._send(200, json.dumps(_error(None, -32700, "Parse error")).encode())
            return
        if isinstance(message, list):
            answers = [a for a in (self.mcp.handle(session, m) for m in message) if a is not None]
            answer: Any = answers or None
        else:
            answer = self.mcp.handle(session, message)
        if answer is None:
            self._send(202)
            return
        self._send(200, json.dumps(answer, ensure_ascii=False).encode("utf-8"))

    def do_GET(self) -> None:  # noqa: N802
        """No server-to-client stream is offered."""
        self._send(405, b'{"error":"POST only"}', extra={"Allow": "POST"})

    def do_DELETE(self) -> None:  # noqa: N802
        """Sessions end when the bridge says so, not the client."""
        self._send(405, b'{"error":"POST only"}', extra={"Allow": "POST"})
