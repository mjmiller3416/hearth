"""The brain: the headless Claude Code CLI, with a closed set of tools.

Each conversation (the turn's `conversation` id) gets its own long-lived `claude` process
that reads one JSON message per turn on stdin and streams its answer on stdout. Measured on
headless-server (2026-12-08, model `haiku`): a new process costs about a quarter of a second
before the first word, a live one nothing, and each holds about 150 MB. So:

* A follow-up goes to the conversation's live process: it remembers, and nothing starts.
* A process is started the moment a turn arrives (while the speech is still being
  transcribed), so even a new conversation rarely waits for one.
* Nothing is written to disk (`--no-session-persistence`). The bridge keeps the last few
  exchanges of each conversation in memory and hands them to a replacement process when the
  first one is gone (stopped by the person, or its tool list went out of date).
* After 10 idle minutes a conversation is dropped: process killed, exchanges forgotten.

What Claude can reach is fixed by `claude_argv` and `claude_env` below and nothing else.
"""

from __future__ import annotations

import asyncio
import json
import os
import signal
import time
from contextlib import aclosing
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, AsyncIterator

from .config import Config, state_dir
from .log import EmberLogger
from .mcp_server import SERVER_NAME, McpServer, McpSession
from .prompt import SYSTEM_PROMPT, build_message
from .tools import ToolRegistry, TurnContext

#: Claude Code's own tools Ember may use. Everything else built in (Bash, the file tools,
#: subagents, ...) is left out by `--tools`.
BUILTIN_TOOLS: tuple[str, ...] = ("WebSearch", "WebFetch")
#: Hosts the page reader must never open: this machine, the home network and the tailnet.
#: WebFetch already refuses `localhost` and any name without a dot, and it only speaks HTTPS
#: with certificate checks, so most home devices are out of reach anyway. These rules close
#: what is left (measured 2026-12-08: without them a fetch of 127.0.0.1 really was tried),
#: above all the tailnet's `*.ts.net` names, which do have valid certificates.
#: In a rule, `*` stands for the text between two dots; a leading `*.` for any subdomain.
FETCH_DENIED_HOSTS: tuple[str, ...] = (
    "localhost", "*.localhost", "*.local", "*.lan", "*.home", "*.internal", "*.intranet", "*.home.arpa",
    "*.ts.net", "headless-server",
    "0.0.0.0", "127.*.*.*", "10.*.*.*", "192.168.*.*", "169.254.*.*",
    *(f"172.{n}.*.*" for n in range(16, 32)),
    *(f"100.{n}.*.*" for n in range(64, 128)),  # carrier-grade NAT range: Tailscale's addresses
)  # fmt: skip
#: A conversation with no turn for this long is dropped.
CONVERSATION_IDLE_SECONDS = 600.0
#: The most Claude processes kept alive for conversations (the least recently used goes first).
MAX_LIVE_PROCESSES = 4
#: Exchanges kept per conversation for a replacement process, and the most characters of each side.
HISTORY_EXCHANGES = 6
HISTORY_CHARS = 600
#: No output from Claude for this long mid-turn means it is stuck (a web fetch can take a while).
SILENCE_TIMEOUT_SECONDS = 75.0
#: The longest one turn may take in all.
TURN_TIMEOUT_SECONDS = 150.0
#: Environment variables passed through to the CLI. Nothing else is: no ANTHROPIC_* keys or
#: overrides, and none of the CLAUDE_* variables of a Claude Code session the bridge may have
#: been started from.
PASS_ENV: tuple[str, ...] = (
    "HOME", "USER", "LOGNAME", "PATH", "LANG", "LC_ALL", "LC_CTYPE", "TZ", "TMPDIR",
    "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME", "XDG_STATE_HOME", "XDG_RUNTIME_DIR",
    "HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY", "https_proxy", "http_proxy", "no_proxy",
    "SSL_CERT_FILE", "SSL_CERT_DIR", "NODE_EXTRA_CA_CERTS",
)  # fmt: skip
#: Environment the bridge sets for the CLI (each name is from the Claude Code docs).
SET_ENV: dict[str, str] = {
    # Never fetch the account's claude.ai connectors (mail, calendar, the business's tools).
    "ENABLE_CLAUDEAI_MCP_SERVERS": "false",
    # Offer the bridge's tools directly instead of hiding them behind a tool search step.
    "ENABLE_TOOL_SEARCH": "false",
    # No CLAUDE.md of any kind (user, project, auto memory) in the context.
    "CLAUDE_CODE_DISABLE_CLAUDE_MDS": "1",
    "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
    # No built-in subagent types.
    "CLAUDE_AGENT_SDK_DISABLE_BUILTIN_AGENTS": "1",
    # No background update, and no extra model call to name the session.
    "DISABLE_AUTOUPDATER": "1",
    "CLAUDE_CODE_DISABLE_TERMINAL_TITLE": "1",
}


def claude_argv(config: Config, mcp_config_path: str) -> list[str]:
    """The exact command line for one Claude process. Every flag is in `claude --help` (2.1.340)."""
    argv = [
        config.claude_path(),
        # Non-interactive: read from stdin, write to stdout, exit when stdin closes.
        "--print",
        # One JSON user message per line on stdin, so the process serves many turns.
        "--input-format", "stream-json",
        # One JSON event per line on stdout (requires --verbose with --print) ...
        "--output-format", "stream-json",
        "--verbose",
        # ... including the text as it is written, so the first sentence can be spoken early.
        "--include-partial-messages",
        "--model", config.model,
        # Replace Claude Code's own system prompt entirely with Ember's.
        "--system-prompt", SYSTEM_PROMPT,
        # The ONLY built-in tools that exist in this process.
        "--tools", ",".join(BUILTIN_TOOLS),
        # The ONLY MCP server: the bridge's own. Ignores ~/.claude.json, .mcp.json, plugins.
        "--strict-mcp-config",
        "--mcp-config", mcp_config_path,
        # Load no user, project or local settings: no hooks, plugins, permissions or env from them.
        "--setting-sources", "",
        # Let exactly these run without asking ...
        "--allowedTools", ",".join((*BUILTIN_TOOLS, f"mcp__{SERVER_NAME}")),
        # ... and refuse anything else instead of asking (nobody is there to answer).
        "--permission-mode", "dontAsk",
        # The page reader may open the public web only: never this machine, the home network
        # or the tailnet. Deny rules win over the allow rule above.
        "--disallowedTools", ",".join(f"WebFetch(domain:{host})" for host in FETCH_DENIED_HOSTS),
        # Restricted mode, as a second lock on the same doors: no code-running tools (WebFetch
        # stays because --tools names it), no user/project/local settings, no plugin language
        # servers, and bypassPermissions is refused.
        "--restricted",
        # No skills or slash commands.
        "--disable-slash-commands",
        # Keep no transcript on disk.
        "--no-session-persistence",
    ]  # fmt: skip
    if config.effort:
        argv += ["--effort", config.effort]
    return argv


def claude_env(base: dict[str, str] | None = None) -> dict[str, str]:
    """The CLI's whole environment: a short allowlist from the bridge's own, plus SET_ENV."""
    source = os.environ if base is None else base
    env = {name: source[name] for name in PASS_ENV if name in source}
    env.update(SET_ENV)
    return env


@dataclass
class BrainEvent:
    """One step of Claude's answer."""

    #: "text" (a piece of the reply), "break" (a stretch of text ended), "tool" (a tool was
    #: called), or "done" (the turn is over).
    kind: str
    text: str = ""
    tool: str = ""
    #: For "done": whether Claude finished properly, and a short reason when it didn't.
    ok: bool = True
    error: str = ""


def outside_the_closed_set(init: dict[str, Any]) -> list[str]:
    """What the CLI says it has that Ember must not have, from its `system/init` line.

    Allowed: the two web tools, the bridge's own MCP tools, and the bridge's own MCP server.
    Anything else (Bash, a file tool, the subagent or skill tool, another MCP server) is
    named in the answer. The command line already closes the set; this is the check that it
    worked, made on every turn, so a CLI update that changed what a flag means can't open it
    quietly. (Subagents and skills are run through tools, so the tool list covers them.)
    """
    prefix = f"mcp__{SERVER_NAME}__"
    extra: list[str] = []
    for tool in init.get("tools") or []:
        if isinstance(tool, str) and tool not in BUILTIN_TOOLS and not tool.startswith(prefix):
            extra.append(f"tool {tool}")
    for server in init.get("mcp_servers") or []:
        name = server.get("name") if isinstance(server, dict) else server
        if name != SERVER_NAME:
            extra.append(f"MCP server {name}")
    return extra


class ClaudeProcess:
    """One `claude` process and its private MCP address."""

    def __init__(self, config: Config, mcp: McpServer, session: McpSession, tools_version: str, log: EmberLogger) -> None:
        self.config = config
        self.mcp = mcp
        self.session = session
        self.tools_version = tools_version
        self.log = log
        self.proc: asyncio.subprocess.Process | None = None
        self.started_at = time.monotonic()
        #: The CLI's own description of the session (model, tools, MCP servers), from its last
        #: `system/init` line. The lock-down test reads it.
        self.init: dict[str, Any] | None = None
        self._config_file: Path | None = None
        self._stderr: asyncio.Task[None] | None = None
        self._starting: asyncio.Task[None] | None = None
        self._closed = False

    def begin(self) -> None:
        """Start the process in the background (call from the event loop)."""
        self._starting = asyncio.create_task(self._start(), name="ember-claude-start")

    async def ready(self) -> None:
        """Wait until the process is running. Raises when it couldn't be started."""
        if self._starting is not None:
            await self._starting

    async def _start(self) -> None:
        base = state_dir()
        work = base / "work"  # always empty: Claude's working directory
        run = base / "run"  # the per-process MCP config files
        for folder in (base, work, run):
            folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        self._config_file = run / f"mcp-{self.session.key}.json"
        fd = os.open(self._config_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            json.dump(self.session.config(), out)
        self.proc = await asyncio.create_subprocess_exec(
            *claude_argv(self.config, str(self._config_file)),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=str(work),
            env=claude_env(),
            limit=32 * 1024 * 1024,  # one line can hold a whole fetched page
            start_new_session=True,  # its own process group, so a kill takes any helper with it
        )
        self._stderr = asyncio.create_task(self._drain_stderr(), name="ember-claude-stderr")
        self.log.info("claude.started", pid=self.proc.pid)

    async def _drain_stderr(self) -> None:
        """Keep stderr from filling up. Its lines are diagnostics: debug level only."""
        assert self.proc is not None and self.proc.stderr is not None
        try:
            while line := await self.proc.stderr.readline():
                self.log.debug("claude.stderr", line=line.decode("utf-8", "replace").strip()[:240])
        except (asyncio.CancelledError, ValueError):
            pass

    @property
    def alive(self) -> bool:
        """True while the process can take a turn."""
        if self._closed:
            return False
        if self.proc is None:
            return self._starting is not None and not self._starting.done()
        return self.proc.returncode is None

    def close(self) -> None:
        """Kill the process at once and forget its MCP address. Safe to call twice."""
        if self._closed:
            return
        self._closed = True
        if self._starting is not None and not self._starting.done():
            self._starting.cancel()
        if self.proc is not None and self.proc.returncode is None:
            try:
                os.killpg(self.proc.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                try:
                    self.proc.kill()
                except ProcessLookupError:
                    pass
            self.log.info("claude.killed", pid=self.proc.pid)
        if self._stderr is not None:
            self._stderr.cancel()
        self.mcp.close_session(self.session)
        if self._config_file is not None:
            try:
                self._config_file.unlink()
            except OSError:
                pass

    async def ask(self, message: str) -> AsyncIterator[BrainEvent]:
        """Send one user message and yield the answer as it is written. Ends with a "done" event."""
        try:
            await self.ready()
        except Exception as exc:  # the CLI is missing or wouldn't start
            self.log.error("claude.start_failed", why=type(exc).__name__)
            yield BrainEvent("done", ok=False, error="start")
            return
        proc = self.proc
        assert proc is not None and proc.stdin is not None and proc.stdout is not None
        line = json.dumps({"type": "user", "message": {"role": "user", "content": message}}, ensure_ascii=False) + "\n"
        try:
            proc.stdin.write(line.encode("utf-8"))
            await proc.stdin.drain()
        except (BrokenPipeError, ConnectionResetError, RuntimeError):
            yield BrainEvent("done", ok=False, error="exited")
            return

        deadline = time.monotonic() + TURN_TIMEOUT_SECONDS
        streamed: set[str] = set()  # message ids whose text arrived as deltas
        text_blocks: set[int] = set()  # indexes of the open text blocks in the current message
        failure = ""
        while True:
            wait = min(SILENCE_TIMEOUT_SECONDS, deadline - time.monotonic())
            if wait <= 0:
                yield BrainEvent("done", ok=False, error="timeout")
                return
            try:
                raw = await asyncio.wait_for(proc.stdout.readline(), wait)
            except asyncio.TimeoutError:
                yield BrainEvent("done", ok=False, error="timeout")
                return
            except ValueError:  # a line longer than the buffer: skip the rest of it
                continue
            if not raw:
                yield BrainEvent("done", ok=False, error="exited")
                return
            try:
                item = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(item, dict) or item.get("parent_tool_use_id"):
                continue
            kind = item.get("type")
            if kind == "system":
                if item.get("subtype") == "init":
                    first = self.init is None
                    self.init = item
                    extra = outside_the_closed_set(item)
                    if extra:
                        # Fail closed: this process has something Ember must never have.
                        self.log.error("claude.not_locked_down", found=", ".join(extra)[:300])
                        self.close()
                        yield BrainEvent("done", ok=False, error="lockdown")
                        return
                    if first:
                        servers = item.get("mcp_servers") or []
                        status = servers[0].get("status") if servers and isinstance(servers[0], dict) else "none"
                        self.log.info("claude.ready", model=item.get("model"), tools=len(item.get("tools") or []), mcp=status)
            elif kind == "stream_event":
                event = item.get("event") or {}
                what = event.get("type")
                if what == "message_start":
                    message_id = (event.get("message") or {}).get("id")
                    if isinstance(message_id, str):
                        streamed.add(message_id)
                    text_blocks.clear()
                elif what == "content_block_start":
                    block = event.get("content_block") or {}
                    if block.get("type") == "text":
                        text_blocks.add(event.get("index", -1))
                        if block.get("text"):
                            yield BrainEvent("text", text=block["text"])
                    elif block.get("type") in ("tool_use", "server_tool_use") and block.get("name"):
                        yield BrainEvent("tool", tool=str(block["name"]))
                elif what == "content_block_delta":
                    delta = event.get("delta") or {}
                    if delta.get("type") == "text_delta" and delta.get("text"):
                        yield BrainEvent("text", text=delta["text"])
                elif what == "content_block_stop":
                    if event.get("index", -1) in text_blocks:
                        text_blocks.discard(event.get("index", -1))
                        yield BrainEvent("break")
            elif kind == "assistant":
                message = item.get("message") or {}
                if item.get("error") or message.get("model") == "<synthetic>":
                    # The CLI's own words for an API failure (a limit, an outage, a bad model
                    # name) arrive as a "<synthetic>" message: never Ember's reply, never spoken.
                    failure = str(item.get("error") or "api_error")
                elif message.get("id") not in streamed:
                    # A message that didn't arrive as deltas: say its text now.
                    for block in message.get("content") or []:
                        if isinstance(block, dict) and block.get("type") == "text" and block.get("text"):
                            yield BrainEvent("text", text=block["text"])
                            yield BrainEvent("break")
            elif kind == "result":
                ok = item.get("is_error") is not True and item.get("subtype") == "success" and not failure
                yield BrainEvent("done", ok=ok, error="" if ok else (failure or str(item.get("subtype") or "error")))
                return


@dataclass
class _Conversation:
    """One conversation: its process (when alive) and its last few exchanges."""

    process: ClaudeProcess | None = None
    history: list[tuple[str, str]] = field(default_factory=list)
    last_used: float = field(default_factory=time.monotonic)
    busy: bool = False


class Brain:
    """Hands each turn to the right Claude process and keeps conversations for ten minutes."""

    def __init__(self, config: Config, mcp: McpServer, registry: ToolRegistry, log: EmberLogger) -> None:
        self.config = config
        self.mcp = mcp
        self.registry = registry
        self.log = log
        self._conversations: dict[str, _Conversation] = {}
        self._spare: ClaudeProcess | None = None

    # ------------------------------------------------------------------ processes

    def _spawn(self) -> ClaudeProcess:
        """Start a new process on the current tool list."""
        version = self.registry.version()
        session = self.mcp.open_session(self.registry.descriptors())
        process = ClaudeProcess(self.config, self.mcp, session, version, self.log)
        process.begin()
        return process

    def _usable(self, process: ClaudeProcess | None) -> bool:
        """True for a live process whose tool list is still the current one."""
        return process is not None and process.alive and process.tools_version == self.registry.version()

    def prepare(self, conversation_id: str) -> None:
        """A turn just arrived: make sure a process will be ready by the time its words are known."""
        conversation = self._conversations.get(conversation_id)
        if conversation is not None and self._usable(conversation.process):
            return
        if not self._usable(self._spare):
            if self._spare is not None:
                self._spare.close()
            self._spare = self._spawn()

    def _process_for(self, conversation: _Conversation) -> tuple[ClaudeProcess, bool]:
        """The conversation's process, and whether it is new (and so needs the earlier exchanges)."""
        if self._usable(conversation.process):
            assert conversation.process is not None
            return conversation.process, False
        if conversation.process is not None:
            conversation.process.close()
        if self._usable(self._spare):
            process, self._spare = self._spare, None
        else:
            process = self._spawn()
        assert process is not None
        conversation.process = process
        self._trim()
        return process, True

    def _trim(self) -> None:
        """Keep at most MAX_LIVE_PROCESSES: the least recently used idle conversation loses its process."""
        live = [c for c in self._conversations.values() if c.process is not None and c.process.alive]
        idle = sorted((c for c in live if not c.busy), key=lambda c: c.last_used)
        while len(live) > MAX_LIVE_PROCESSES and idle:
            oldest = idle.pop(0)
            assert oldest.process is not None
            oldest.process.close()
            oldest.process = None
            live.remove(oldest)

    # ------------------------------------------------------------------ turns

    async def ask(self, turn: dict[str, Any], words: str, context: TurnContext) -> AsyncIterator[BrainEvent]:
        """Answer one turn. Yields text, tool and break events, then one "done"."""
        conversation_id = str(turn.get("conversation") or turn.get("id"))
        conversation = self._conversations.setdefault(conversation_id, _Conversation())
        conversation.busy = True
        conversation.last_used = time.monotonic()
        reply: list[str] = []
        finished = False
        try:
            for attempt in (1, 2):
                process, fresh = self._process_for(conversation)
                process.session.turn = context
                message = build_message(turn, words, conversation.history if fresh else None)
                retry = False
                calls_before = context.calls
                try:
                    async with aclosing(process.ask(message)) as events:
                        async for event in events:
                            if event.kind == "done":
                                if not event.ok:
                                    process.close()
                                    conversation.process = None
                                    acted = context.calls != calls_before
                                    if event.error in ("exited", "start") and not reply and not acted and attempt == 1:
                                        # It died while idle (or never started): once more with a new one.
                                        # Not when it had already called a tool: asking again would
                                        # set the timer or add the milk a second time.
                                        self.log.warning("claude.restart", why=event.error)
                                        retry = True
                                        break
                                finished = True
                                yield event
                                return
                            if event.kind == "text":
                                reply.append(event.text)
                            yield event
                finally:
                    process.session.turn = None
                if not retry:
                    break
        finally:
            conversation.busy = False
            conversation.last_used = time.monotonic()
            said = "".join(reply).strip()
            if not finished:
                # Stopped part-way (the person said stop, or the bridge is closing): the process
                # is mid-answer and can't be reused.
                if conversation.process is not None:
                    conversation.process.close()
                    conversation.process = None
                said = (said + " (stopped)").strip()
            conversation.history.append((words[:HISTORY_CHARS], said[:HISTORY_CHARS] or "(no answer)"))
            del conversation.history[:-HISTORY_EXCHANGES]

    def stop(self, conversation_id: str) -> None:
        """Kill the conversation's process now (the person stopped the turn)."""
        conversation = self._conversations.get(conversation_id)
        if conversation is not None and conversation.process is not None:
            conversation.process.close()
            conversation.process = None

    def sweep(self, now: float | None = None) -> None:
        """Drop conversations idle for ten minutes, and a spare process nobody used."""
        now = time.monotonic() if now is None else now
        for conversation_id, conversation in list(self._conversations.items()):
            if conversation.busy or now - conversation.last_used < CONVERSATION_IDLE_SECONDS:
                continue
            if conversation.process is not None:
                conversation.process.close()
            del self._conversations[conversation_id]
            self.log.info("conversation.dropped", conversation=conversation_id)
        spare = self._spare
        if spare is not None and (not self._usable(spare) or now - spare.started_at > CONVERSATION_IDLE_SECONDS):
            spare.close()
            self._spare = None

    def close(self) -> None:
        """Kill every process (the bridge is stopping)."""
        for conversation in self._conversations.values():
            if conversation.process is not None:
                conversation.process.close()
        self._conversations.clear()
        if self._spare is not None:
            self._spare.close()
            self._spare = None

    @property
    def live_processes(self) -> int:
        """How many Claude processes are running, the spare included."""
        count = sum(1 for c in self._conversations.values() if c.process is not None and c.process.alive)
        return count + (1 if self._spare is not None and self._spare.alive else 0)
