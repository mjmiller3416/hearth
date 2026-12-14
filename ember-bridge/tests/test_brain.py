"""The brain: how `claude` is started (the lock-down), and how conversations are kept.

These run against `tests/fake_claude.py`, which writes the same kinds of lines as the real
CLI. The real CLI's side of the lock-down (which tools the process really has) is proved in
`test_e2e_real.py`.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import stat
import sys
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from ember_bridge import brain as brain_module
from ember_bridge.brain import BUILTIN_TOOLS, Brain, BrainEvent, claude_argv, claude_env, outside_the_closed_set
from ember_bridge.config import Config
from ember_bridge.govee import GoveeClient
from ember_bridge.log import EmberLogger
from ember_bridge.mcp_server import McpServer
from ember_bridge.prompt import SYSTEM_PROMPT, build_message
from ember_bridge.tools import ToolRegistry, TurnContext

LOG = EmberLogger("ember-test", "error")
TURN = {
    "id": "t_1",
    "conversation": "c_1",
    "device": "wall",
    "speaker": {"key": "lincoln", "name": "Lincoln", "role": "kid"},
    "household": {
        "timezone": "America/New_York",
        "now": "2026-12-08T18:42:10-05:00",
        "members": [{"key": "mitchell", "name": "Mitchell", "role": "adult"}, {"key": "lincoln", "name": "Lincoln", "role": "kid"}],
    },
}


# ---------------------------------------------------------------- the command line (the lock-down)


def flag_value(argv: list[str], flag: str) -> str:
    return argv[argv.index(flag) + 1]


def test_the_command_line_closes_the_tool_set() -> None:
    argv = claude_argv(Config(model="haiku"), "/run/mcp.json")
    assert argv[0].endswith("/.local/bin/claude")
    # Built-in tools: the two web tools and nothing else.
    assert BUILTIN_TOOLS == ("WebSearch", "WebFetch")
    assert flag_value(argv, "--tools") == "WebSearch,WebFetch"
    # MCP: only the bridge's own config file.
    assert "--strict-mcp-config" in argv
    assert flag_value(argv, "--mcp-config") == "/run/mcp.json"
    assert argv.count("--mcp-config") == 1
    # No user, project or local settings (so no hooks, plugins or permissions from them).
    assert flag_value(argv, "--setting-sources") == ""
    # Only these may run, and anything else is refused rather than asked about.
    assert flag_value(argv, "--allowedTools") == "WebSearch,WebFetch,mcp__ember"
    assert flag_value(argv, "--permission-mode") == "dontAsk"
    # Ember's own system prompt replaces Claude Code's; no skills; nothing kept on disk.
    assert flag_value(argv, "--system-prompt") == SYSTEM_PROMPT
    assert "--disable-slash-commands" in argv and "--no-session-persistence" in argv
    # Streaming in and out.
    assert flag_value(argv, "--input-format") == "stream-json"
    assert flag_value(argv, "--output-format") == "stream-json"
    assert "--include-partial-messages" in argv and "--verbose" in argv and "--print" in argv
    assert flag_value(argv, "--model") == "haiku"
    # Restricted mode on top, and the page reader is kept off this machine, the home network
    # and the tailnet.
    assert "--restricted" in argv
    denied = flag_value(argv, "--disallowedTools").split(",")
    assert all(re.fullmatch(r"WebFetch\(domain:[a-z0-9.*-]+\)", rule) for rule in denied), denied
    for host in ("localhost", "*.local", "*.ts.net", "127.*.*.*", "10.*.*.*", "192.168.*.*", "169.254.*.*", "172.16.*.*", "172.31.*.*", "100.64.*.*", "100.127.*.*"):
        assert f"WebFetch(domain:{host})" in denied, host
    assert "WebFetch(domain:172.32.*.*)" not in denied and "WebFetch(domain:100.128.*.*)" not in denied  # public ranges stay open
    assert "WebFetch" not in denied and "WebFetch(domain:*)" not in denied  # the web itself stays open
    # Nothing that would open things up.
    for forbidden in ("--dangerously-skip-permissions", "--allow-dangerously-skip-permissions", "--add-dir", "--settings", "--plugin-dir", "--continue", "--resume", "--append-system-prompt"):
        assert forbidden not in argv
    assert "bypassPermissions" not in argv and "--effort" not in argv
    assert flag_value(claude_argv(Config(effort="low"), "x"), "--effort") == "low"


def test_the_environment_is_an_allowlist() -> None:
    env = claude_env(
        {
            "HOME": "/home/someone",
            "PATH": "/usr/bin",
            "ANTHROPIC_API_KEY": "sk-should-never-pass",
            "ANTHROPIC_BASE_URL": "https://elsewhere.example",
            "CLAUDE_CODE_ENTRYPOINT": "cli",
            "CLAUDECODE": "1",
            "CLAUDE_CONFIG_DIR": "/somewhere/else",
            "ENABLE_CLAUDEAI_MCP_SERVERS": "true",
            "GITHUB_TOKEN": "nope",
        }
    )
    assert env["HOME"] == "/home/someone" and env["PATH"] == "/usr/bin"
    assert not [name for name in env if name.startswith("ANTHROPIC")]
    assert "GITHUB_TOKEN" not in env and "CLAUDECODE" not in env and "CLAUDE_CODE_ENTRYPOINT" not in env
    assert "CLAUDE_CONFIG_DIR" not in env
    # The account's claude.ai connectors are switched off, and no CLAUDE.md or memory is loaded.
    assert env["ENABLE_CLAUDEAI_MCP_SERVERS"] == "false"
    assert env["CLAUDE_CODE_DISABLE_CLAUDE_MDS"] == "1" and env["CLAUDE_CODE_DISABLE_AUTO_MEMORY"] == "1"
    assert env["ENABLE_TOOL_SEARCH"] == "false"


def test_anything_outside_the_closed_set_is_named() -> None:
    fine = {
        "tools": ["WebFetch", "WebSearch", "mcp__ember__list_events", "mcp__ember__lights_power"],
        "mcp_servers": [{"name": "ember", "status": "connected"}],
        "agents": [],
        "skills": [],
        "slash_commands": [],
    }
    assert outside_the_closed_set(fine) == []
    assert outside_the_closed_set({}) == []
    for tool in ("Bash", "Read", "Write", "Edit", "Glob", "Grep", "Task", "Agent", "Skill", "ToolSearch", "NotebookEdit", "mcp__claude_ai_Gmail__send_message", "mcp__emberx__x"):
        assert outside_the_closed_set({**fine, "tools": [*fine["tools"], tool]}) == [f"tool {tool}"]
    assert outside_the_closed_set({**fine, "mcp_servers": [*fine["mcp_servers"], {"name": "claude.ai Gmail", "status": "connected"}]}) == ["MCP server claude.ai Gmail"]


def test_the_system_prompt_says_what_a_spoken_family_assistant_needs() -> None:
    prompt = SYSTEM_PROMPT
    assert prompt.startswith("You are Penelope")
    for needed in ("read aloud", "No markdown", "one sentence is usually right", "Don't repeat the question back", "kid is speaking", "ask one short question", "Never say you did something a tool refused"):
        assert needed in prompt, needed
    assert "—" not in prompt


def test_each_message_carries_the_time_the_speaker_and_the_household() -> None:
    message = build_message(TURN, "what's for dinner")
    note, words = message.split("\n", 1)
    assert words == "what's for dinner"
    assert note.startswith("[") and note.endswith("]")
    assert "Tuesday, December 8, 2026, 6:42 PM (America/New_York)" in note
    assert "Speaking: Lincoln, a kid (key: lincoln)." in note
    assert "Household: Mitchell (adult), Lincoln (kid)." in note
    assert "Screen: wall." in note
    family = build_message({**TURN, "speaker": None}, "hi")
    assert "Speaking: not known (the family screen)." in family


def test_earlier_exchanges_are_handed_to_a_replacement_process() -> None:
    message = build_message(TURN, "make it 20 minutes", [("set a timer for 10 minutes", "Okay, ten minutes.")])
    assert "Earlier in this conversation" in message
    assert "Person: set a timer for 10 minutes" in message and "Penelope: Okay, ten minutes." in message
    assert message.endswith("\nmake it 20 minutes")


# ---------------------------------------------------------------- processes and conversations


class NoHub:
    async def list_tools(self) -> list[dict[str, Any]]:
        return []


class Rig:
    """A Brain wired to the fake CLI."""

    def __init__(self, tmp_path: Path) -> None:
        script = tmp_path / "claude"
        script.write_text(f"#!/bin/sh\nexec {sys.executable} {Path(__file__).with_name('fake_claude.py')} \"$@\"\n")
        script.chmod(0o755)
        self.state = tmp_path / "state"
        self.config = Config(claude_command=str(script))
        self.registry = ToolRegistry(NoHub(), GoveeClient("", LOG), LOG)  # type: ignore[arg-type]
        self.mcp = McpServer(self.registry.call, LOG)
        self.brain: Brain | None = None

    async def __aenter__(self) -> "Rig":
        self.mcp.start(asyncio.get_running_loop())
        self.brain = Brain(self.config, self.mcp, self.registry, LOG)
        return self

    async def __aexit__(self, *_exc: Any) -> None:
        assert self.brain is not None
        self.brain.close()
        self.mcp.stop()

    async def ask(self, words: str, conversation: str = "c_1", turn_id: str = "t_1") -> tuple[str, list[BrainEvent]]:
        assert self.brain is not None
        events = [e async for e in self.brain.ask({**TURN, "id": turn_id, "conversation": conversation}, words, TurnContext(turn_id))]
        return "".join(e.text for e in events if e.kind == "text"), events

    def launches(self) -> list[dict[str, Any]]:
        log = self.state / "fake-claude.jsonl"
        return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []


@pytest.fixture
def rig(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Rig:
    monkeypatch.setenv("HEARTH_EMBER_STATE", str(tmp_path / "state"))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-must-not-reach-the-cli")
    return Rig(tmp_path)


def pid_of(text: str) -> int:
    return int(re.search(r"pid=(\d+)", text).group(1))  # type: ignore[union-attr]


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    # A killed child that hasn't been reaped yet still answers kill(0): look at its state.
    try:
        return "Z" not in Path(f"/proc/{pid}/stat").read_text().split(")")[-1].split()[0]
    except OSError:
        return False


def test_a_reply_streams_as_text_then_a_break_then_done(rig: Rig) -> None:
    async def main() -> None:
        async with rig:
            text, events = await rig.ask("hello TOOL")
            kinds = [e.kind for e in events]
            assert kinds[0] == "tool" and events[0].tool == "mcp__ember__get_shopping_list"
            assert kinds[-2:] == ["break", "done"] and events[-1].ok
            assert kinds.count("text") > 3  # word by word, not one lump
            assert re.fullmatch(r"pid=\d+ turn=1 history=False\. Done now\. ", text)

    asyncio.run(main())


def test_the_process_is_started_locked_down_in_an_empty_folder(rig: Rig) -> None:
    async def main() -> None:
        async with rig:
            await rig.ask("hello")
            launch = rig.launches()[0]
            assert launch["cwd"] == str(rig.state / "work") and launch["listing"] == []
            assert "ANTHROPIC_API_KEY" not in launch["env"]
            assert launch["env"]["ENABLE_CLAUDEAI_MCP_SERVERS"] == "false"
            argv = launch["argv"]
            assert "--strict-mcp-config" in argv and flag_value(argv, "--tools") == "WebSearch,WebFetch"
            # The MCP config names only the bridge's own server, and only its owner can read it.
            mcp_file = Path(flag_value(argv, "--mcp-config"))
            config = json.loads(mcp_file.read_text())
            assert list(config["mcpServers"]) == ["ember"]
            assert config["mcpServers"]["ember"]["url"].startswith(f"http://127.0.0.1:{rig.mcp.port}/mcp/")
            assert stat.S_IMODE(mcp_file.stat().st_mode) == 0o600
            assert rig.brain is not None
            rig.brain.close()
            assert not mcp_file.exists()  # removed with the process

    asyncio.run(main())


def test_a_conversation_keeps_its_process_and_another_gets_its_own(rig: Rig) -> None:
    async def main() -> None:
        async with rig:
            first, _ = await rig.ask("one", "c_wall")
            second, _ = await rig.ask("two", "c_wall")
            other, _ = await rig.ask("three", "c_phone")
            assert pid_of(first) == pid_of(second)
            assert "turn=1" in first and "turn=2" in second  # the same process remembers
            assert pid_of(other) != pid_of(first) and "turn=1" in other

    asyncio.run(main())


def test_a_process_started_on_arrival_is_the_one_that_answers(rig: Rig) -> None:
    async def main() -> None:
        async with rig:
            assert rig.brain is not None
            rig.brain.prepare("c_1")
            rig.brain.prepare("c_1")  # asking twice starts only one
            await asyncio.sleep(0.3)
            assert rig.brain.live_processes == 1
            text, _ = await rig.ask("hello")
            assert rig.brain.live_processes == 1
            assert len(rig.launches()) == 1 and pid_of(text) == rig.launches()[0]["pid"]

    asyncio.run(main())


def test_stopping_kills_the_process_at_once_and_the_next_turn_gets_the_history(rig: Rig) -> None:
    async def main() -> None:
        async with rig:
            assert rig.brain is not None
            first, _ = await rig.ask("set a timer")
            pid = pid_of(first)

            async def slow() -> str:
                text, _ = await rig.ask("SLOW please")
                return text

            task = asyncio.create_task(slow())
            await asyncio.sleep(0.5)  # part-way through the slow reply
            started = time.monotonic()
            rig.brain.stop("c_1")
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await asyncio.sleep(0.1)
            assert not alive(pid), "the model process survived the stop"
            assert time.monotonic() - started < 1.0

            after, _ = await rig.ask("make it 20 minutes")
            assert pid_of(after) != pid
            assert "history=True" in after  # the new process was told what came before

    asyncio.run(main())


def test_a_process_that_died_while_idle_is_replaced_without_the_person_noticing(rig: Rig) -> None:
    async def main() -> None:
        async with rig:
            first, _ = await rig.ask("hello")
            os.kill(pid_of(first), 9)
            await asyncio.sleep(0.2)
            second, events = await rig.ask("hello again")
            assert events[-1].ok and pid_of(second) != pid_of(first) and "history=True" in second

    asyncio.run(main())


def test_a_process_that_dies_on_the_question_is_retried_once_then_reported(rig: Rig) -> None:
    async def main() -> None:
        async with rig:
            text, events = await rig.ask("DIE")
            assert text == "" and events[-1].kind == "done" and not events[-1].ok
            assert len(rig.launches()) == 2  # the first try, and one more

    asyncio.run(main())


#: A stand-in CLI that calls one of the bridge's tools, the way the real one does (over the
#: address in its --mcp-config), and then dies before it has said a word.
CALLS_A_TOOL_THEN_DIES = """
import json, sys, urllib.request
from pathlib import Path

argv = sys.argv[1:]
with (Path.cwd().parent / "fake-claude.jsonl").open("a") as log:
    log.write(json.dumps({"argv": argv}) + "\\n")
server = json.loads(Path(argv[argv.index("--mcp-config") + 1]).read_text())["mcpServers"]["ember"]
for line in sys.stdin:
    init = {"type": "system", "subtype": "init", "tools": ["WebFetch", "WebSearch", "mcp__ember__get_shopping_list"],
            "mcp_servers": [{"name": "ember", "status": "connected"}], "agents": [], "skills": [], "model": "fake"}
    print(json.dumps(init), flush=True)
    call = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "add_shopping_item", "arguments": {"name": "milk"}}}
    request = urllib.request.Request(
        server["url"], data=json.dumps(call).encode(), method="POST",
        headers={"Content-Type": "application/json", "Accept": "application/json, text/event-stream", **server["headers"]},
    )
    urllib.request.urlopen(request, timeout=10).read()
    sys.exit(3)
"""


def test_a_process_that_dies_after_calling_a_tool_is_not_asked_again(rig: Rig, tmp_path: Path) -> None:
    """The retry is for a process that died before it did anything. One that had already
    called a tool would call it again on the second try: the milk on the list twice."""
    fake = tmp_path / "calls_then_dies.py"
    fake.write_text(CALLS_A_TOOL_THEN_DIES)
    script = tmp_path / "claude"
    script.write_text(f'#!/bin/sh\nexec {sys.executable} {fake} "$@"\n')
    script.chmod(0o755)

    async def main() -> None:
        async with rig:
            assert rig.brain is not None
            context = TurnContext("t_1")
            events = [e async for e in rig.brain.ask(TURN, "add milk to the list", context)]
            assert events[-1].kind == "done" and not events[-1].ok and not any(e.kind == "text" for e in events)
            assert context.calls == 1 and [call["name"] for call in context.tools] == ["add_shopping_item"]
            assert len(rig.launches()) == 1, "asked once: a second try would have added it again"

    asyncio.run(main())


def test_the_clis_own_api_error_text_is_never_spoken(rig: Rig) -> None:
    async def main() -> None:
        async with rig:
            text, events = await rig.ask("APIERROR")
            assert text == ""
            assert events[-1].kind == "done" and not events[-1].ok

    asyncio.run(main())


def test_a_process_that_reports_a_tool_it_must_not_have_is_killed_unanswered(rig: Rig) -> None:
    async def main() -> None:
        async with rig:
            fine, _ = await rig.ask("hello")
            text, events = await rig.ask("ROGUE please")
            assert text == ""  # not one word of its answer got out
            assert [e.kind for e in events] == ["done"] and events[-1].error == "lockdown"
            await asyncio.sleep(0.1)
            assert not alive(pid_of(fine))

    asyncio.run(main())


def test_a_reply_that_arrives_whole_is_still_said(rig: Rig) -> None:
    async def main() -> None:
        async with rig:
            text, events = await rig.ask("WHOLE")
            assert "Done now." in text and events[-1].ok

    asyncio.run(main())


def test_a_conversation_is_dropped_after_ten_idle_minutes(rig: Rig) -> None:
    async def main() -> None:
        async with rig:
            assert rig.brain is not None
            first, _ = await rig.ask("hello")
            pid = pid_of(first)
            now = time.monotonic()
            rig.brain.sweep(now + brain_module.CONVERSATION_IDLE_SECONDS - 5)
            assert alive(pid) and rig.brain.live_processes == 1
            rig.brain.sweep(now + brain_module.CONVERSATION_IDLE_SECONDS + 5)
            await asyncio.sleep(0.1)
            assert not alive(pid) and rig.brain.live_processes == 0
            again, _ = await rig.ask("hello")
            assert "history=False" in again  # forgotten: a fresh start

    asyncio.run(main())


def test_only_a_few_processes_are_kept_and_the_oldest_keeps_its_history(rig: Rig) -> None:
    async def main() -> None:
        async with rig:
            assert rig.brain is not None
            first, _ = await rig.ask("hello", "c_0")
            for n in range(1, brain_module.MAX_LIVE_PROCESSES + 1):
                await rig.ask("hello", f"c_{n}")
            await asyncio.sleep(0.1)
            assert rig.brain.live_processes == brain_module.MAX_LIVE_PROCESSES
            assert not alive(pid_of(first))
            back, _ = await rig.ask("still there?", "c_0")
            assert "history=True" in back

    asyncio.run(main())


def test_a_changed_tool_list_replaces_the_process(rig: Rig) -> None:
    async def main() -> None:
        async with rig:
            first, _ = await rig.ask("hello")
            rig.registry._hub_tools = [{"name": "new_tool", "description": "x", "input_schema": {"type": "object"}}]
            second, _ = await rig.ask("hello again")
            assert pid_of(second) != pid_of(first) and "history=True" in second

    asyncio.run(main())


def test_a_missing_cli_is_an_error_not_a_crash(rig: Rig) -> None:
    rig.config = replace(rig.config, claude_command="/nonexistent/claude")

    async def main() -> None:
        async with rig:
            text, events = await rig.ask("hello")
            assert text == "" and not events[-1].ok

    asyncio.run(main())
