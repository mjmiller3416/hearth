"""Every log line in the bridge can actually be written.

`EmberLogger.info(event, **fields)` takes the line's name as `event`, so a field that is also
called `event` is a TypeError at the moment of logging. One sat in `Satellite.send`'s error
path (found 2026-12-13): a puck whose connection dropped raised that TypeError, instead of the
`False` every caller expects. Error paths are the ones tests rarely reach, so this reads the
code instead.
"""

from __future__ import annotations

import ast
from pathlib import Path

from ember_bridge.log import EmberLogger
from ember_bridge.satellite import Event, Satellite

ROOT = Path(__file__).resolve().parent.parent
SOURCES = [*sorted((ROOT / "ember_bridge").glob("*.py")), ROOT / "request-box" / "box.py"]
LEVELS = {"debug", "info", "warning", "error"}


def test_no_log_line_has_a_field_called_event() -> None:
    wrong: list[str] = []
    for path in SOURCES:
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in LEVELS):
                continue
            if node.args and any(keyword.arg == "event" for keyword in node.keywords):
                wrong.append(f"{path.name}:{node.lineno}")
    assert not wrong, f"`event=` is the logger's own first argument; name the field something else: {wrong}"


def test_a_send_to_a_puck_that_is_gone_is_false_not_an_exception() -> None:
    class Gone:
        def send_event(self, event: Event, data: dict[str, str] | None = None) -> None:
            raise ConnectionError("the puck went away")

    satellite = Satellite.__new__(Satellite)
    satellite.link = Gone()  # type: ignore[assignment]
    satellite.log = EmberLogger("ember-test", "error")
    assert satellite.send(Event.RUN_END) is False
