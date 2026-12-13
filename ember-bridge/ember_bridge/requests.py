"""The request box: a problem or an idea someone tells Penelope, written down to be worked on.

The bridge's whole part is one small file per request, in a folder on this machine
(`requests_dir` in the settings). A separate job on the home server (`request-box/box.py`,
started by systemd when the folder isn't empty) picks the file up, starts a Claude Code
session that fixes or builds it and ships it, and emails the parents what happened.

Nothing here starts a process or talks to the network, and with `requests_dir` unset the
tool isn't offered at all.
"""

from __future__ import annotations

import json
import os
import secrets
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any

from .log import EmberLogger
from .mcp_server import ToolResult

#: The kinds of request, as Claude names them.
KINDS = ("problem", "idea")
#: The longest summary and details kept (characters); more is cut, never refused.
MAX_SUMMARY = 200
MAX_DETAILS = 4000
#: Requests may wait in the folder; one more than this is refused (a runaway or a game of
#: "say it again" must not queue hours of work).
MAX_WAITING = 5

REQUEST_TOOLS: list[dict[str, Any]] = [
    {
        "name": "send_request",
        "title": "Passing it on",
        "description": "Pass on a problem or an idea about Hearth or about you, to be fixed or built. Use it when "
        "someone reports that something is broken, wrong or annoying, or asks for something new that you and "
        'Hearth can\'t do yet ("report a bug", "feature request", "can you make it so", "it would be nice if"). '
        "A helper on the home server then works on it by itself, and the parents get an email when it is done. "
        "Make sure you know what the person wants first: if it is too vague to act on, ask one short question "
        "instead of calling this. Not for things you can already do with your other tools.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "kind": {"type": "string", "enum": list(KINDS), "description": "problem: something is broken or wrong. idea: something new or different."},
                "summary": {"type": "string", "description": "One short plain sentence saying what is wanted."},
                "details": {
                    "type": "string",
                    "description": "Everything the person said about it, as close to their own words as you can: what "
                    "they did, what happened, what they wanted instead, which screen or list. Add nothing they didn't say.",
                },
            },
            "required": ["kind", "summary", "details"],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": False},
    },
]  # fmt: skip

REQUEST_TOOL_NAMES = frozenset(tool["name"] for tool in REQUEST_TOOLS)


def _who(turn: dict[str, Any] | None) -> dict[str, Any] | None:
    """Who asked, as far as the turn knows: a name, kid or adult, and whether that came from the voice."""
    speaker = turn.get("speaker") if isinstance(turn, dict) else None
    if not isinstance(speaker, dict) or not isinstance(speaker.get("name"), str) or not speaker["name"].strip():
        return None
    who: dict[str, Any] = {"name": speaker["name"].strip()}
    if speaker.get("role") in ("kid", "adult"):
        who["role"] = speaker["role"]
    if speaker.get("by_voice") is True:
        who["by_voice"] = True
    return who


class RequestBox:
    """Writes requests into the folder the home server's job watches."""

    def __init__(self, folder: str, log: EmberLogger) -> None:
        self.folder = Path(folder).expanduser() if folder else None
        self.log = log

    @property
    def configured(self) -> bool:
        return self.folder is not None

    def tools(self) -> list[dict[str, Any]]:
        """The tool, when the box is set up; nothing otherwise."""
        return [dict(tool) for tool in REQUEST_TOOLS] if self.configured else []

    def waiting(self) -> int:
        """How many requests nobody has started on: in the inbox, or held beside it while
        the box is paused (`box pause` moves them to `held`, next to the inbox)."""
        if self.folder is None:
            return 0
        count = 0
        for folder in (self.folder, self.folder.parent / "held"):
            try:
                count += sum(1 for item in folder.iterdir() if item.suffix == ".json")
            except OSError:
                pass
        return count

    def add(self, arguments: dict[str, Any], turn: dict[str, Any] | None, device: str | None) -> ToolResult:
        """Write one request down. The answer is for Claude: what to tell the person."""
        if self.folder is None:
            return ToolResult("Requests aren't set up on the home server, so this was NOT passed on. Say so plainly.", True)
        kind = arguments.get("kind")
        summary = " ".join(str(arguments.get("summary") or "").split())
        details = str(arguments.get("details") or "").strip()
        if kind not in KINDS:
            return ToolResult('Say whether it is a "problem" or an "idea".', True)
        if len(summary) < 4 or len(details) < 4:
            return ToolResult("Both a short summary and the details are needed. Ask the person what they want, then try again.", True)
        if self.waiting() >= MAX_WAITING:
            return ToolResult(
                f"There are already {MAX_WAITING} requests waiting to be worked on, so this one was NOT added. "
                "Tell the person to try again later.",
                True,
            )
        now = datetime.now().astimezone()
        request_id = f"r{now:%Y%m%d-%H%M%S}-{secrets.token_hex(2)}"
        record: dict[str, Any] = {
            "id": request_id,
            "at": now.isoformat(timespec="seconds"),
            "kind": kind,
            "summary": summary[:MAX_SUMMARY],
            "details": details[:MAX_DETAILS],
            "from": _who(turn),
            "where": device or (turn.get("device") if isinstance(turn, dict) else None) or None,
        }
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            # Written whole, then renamed: the job never reads half a file.
            handle, temp = tempfile.mkstemp(dir=self.folder, prefix=".", suffix=".tmp")
            with os.fdopen(handle, "w", encoding="utf-8") as out:
                json.dump(record, out, ensure_ascii=False, indent=2)
            os.replace(temp, self.folder / f"{request_id}.json")
        except OSError as exc:
            self.log.error("request.write_failed", why=type(exc).__name__)
            return ToolResult("The request couldn't be saved, so it was NOT passed on. Tell the person it didn't work.", True)
        self.log.info("request.added", request=request_id, kind=kind, asker=bool(record["from"]))
        return ToolResult(
            "Passed on. Tell the person, in a sentence, that it has been sent in, that it gets worked on "
            "automatically, and that the parents get an email when it is done. Don't promise when."
        )
