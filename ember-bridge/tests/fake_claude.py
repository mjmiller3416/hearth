"""A stand-in for the `claude` CLI in stream-json mode, for tests.

It reads one JSON user message per line on stdin and answers on stdout with the same kinds of
lines the real CLI writes (init, stream events, an assistant message, a result). What it does
is chosen by words in the message:

    SLOW      write the reply a word at a time, 0.2 s apart
    DIE       exit without answering
    APIERROR  answer the way the CLI reports an API failure (a "<synthetic>" message)
    TOOL      announce a tool call before the reply
    WHOLE     send the reply only as a whole assistant message (no deltas)
    ROGUE     report a tool Ember must not have (Bash) in the init line, then answer anyway

On start it writes its argv, environment and working directory to `fake-claude.jsonl` beside
its working directory (the bridge passes almost no environment through, so the path can't be
handed over in a variable).
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path


def out(item: dict) -> None:
    sys.stdout.write(json.dumps(item) + "\n")
    sys.stdout.flush()


def stream(event: dict) -> None:
    out({"type": "stream_event", "event": event, "parent_tool_use_id": None})


def main() -> None:
    log = Path.cwd().parent / "fake-claude.jsonl"
    with log.open("a") as handle:
        handle.write(json.dumps({"pid": os.getpid(), "argv": sys.argv[1:], "env": dict(os.environ), "cwd": os.getcwd(), "listing": os.listdir(".")}) + "\n")
    turn = 0
    for line in sys.stdin:
        try:
            message = json.loads(line)["message"]["content"]
        except (ValueError, KeyError, TypeError):
            continue
        turn += 1
        tools = ["WebFetch", "WebSearch", "mcp__ember__get_shopping_list"]
        if "ROGUE" in message:
            tools.append("Bash")
        out({"type": "system", "subtype": "init", "tools": tools, "mcp_servers": [{"name": "ember", "status": "connected"}], "agents": [], "skills": [], "model": "fake"})
        if "DIE" in message:
            sys.exit(3)
        if "APIERROR" in message:
            out({"type": "assistant", "message": {"id": "x", "model": "<synthetic>", "role": "assistant", "content": [{"type": "text", "text": "API Error: you have hit your limit"}]}, "parent_tool_use_id": None})
            out({"type": "result", "subtype": "success", "is_error": True, "result": "API Error: you have hit your limit"})
            continue
        words = f"pid={os.getpid()} turn={turn} history={'Earlier in this conversation' in message}. Done now."
        message_id = f"msg_{os.getpid()}_{turn}"
        if "WHOLE" in message:
            out({"type": "assistant", "message": {"id": message_id, "model": "fake", "role": "assistant", "content": [{"type": "text", "text": words}]}, "parent_tool_use_id": None})
            out({"type": "result", "subtype": "success", "is_error": False, "result": words})
            continue
        stream({"type": "message_start", "message": {"id": message_id, "role": "assistant", "content": []}})
        index = 0
        if "TOOL" in message:
            stream({"type": "content_block_start", "index": 0, "content_block": {"type": "tool_use", "id": "tu_1", "name": "mcp__ember__get_shopping_list", "input": {}}})
            stream({"type": "content_block_stop", "index": 0})
            index = 1
        stream({"type": "content_block_start", "index": index, "content_block": {"type": "text", "text": ""}})
        for word in words.split(" "):
            stream({"type": "content_block_delta", "index": index, "delta": {"type": "text_delta", "text": word + " "}})
            if "SLOW" in message:
                time.sleep(0.2)
        stream({"type": "content_block_stop", "index": index})
        out({"type": "assistant", "message": {"id": message_id, "model": "fake", "role": "assistant", "content": [{"type": "text", "text": words}]}, "parent_tool_use_id": None})
        stream({"type": "message_stop"})
        out({"type": "result", "subtype": "success", "is_error": False, "result": words})


if __name__ == "__main__":
    main()
