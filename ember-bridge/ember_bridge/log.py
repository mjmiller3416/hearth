"""Logging for the bridge: one small class that writes a line per event to stdout.

Under systemd the journal adds the time and the unit, so a line is just the level, the event
and its fields (`key=value`). Rules this class keeps for the rest of the code:

* A field whose name looks like a secret or like audio is never written, whatever its value.
* What people said and what Ember answered are written at debug level only. At info level
  use `chars=len(text)`.
"""

from __future__ import annotations

import logging
import sys
from typing import Any

#: Field names that must never reach a log line, and the endings that mark a field as one.
_NEVER = frozenset({"token", "secret", "authorization", "key", "password", "b64", "pcm", "audio", "wav"})
_NEVER_ENDINGS = ("_token", "_secret", "_key", "_password", "_b64", "_pcm", "_wav")


def _hidden(key: str) -> bool:
    """True for a field that could hold a secret or raw audio."""
    key = key.lower()
    return key in _NEVER or key.endswith(_NEVER_ENDINGS)

_LEVELS = {"debug": logging.DEBUG, "info": logging.INFO, "warning": logging.WARNING, "error": logging.ERROR}

# httpx writes every request's whole address at info level ("HTTP Request: GET http://..."),
# and the wall tablet's address carries its password (wall.py). Nothing shows those lines
# while the root logger is left alone, but one `logging.basicConfig` anywhere (a library's,
# a debugging session's) would put the password in the journal. Off here, for good (2026-12-13).
for _library in ("httpx", "httpcore"):
    logging.getLogger(_library).setLevel(logging.WARNING)


def _show(value: Any) -> str:
    """One field value on one line, quoted when it holds spaces."""
    text = str(value).replace("\n", " ").replace("\r", " ")
    if len(text) > 300:
        text = text[:297] + "..."
    return f'"{text}"' if (" " in text or text == "") else text


class EmberLogger:
    """Leveled, structured lines to stdout. `child()` binds fields (a turn's id) to every line."""

    def __init__(self, name: str = "ember", level: str = "info", _bound: dict[str, Any] | None = None) -> None:
        self._log = logging.getLogger(name)
        self._bound = dict(_bound or {})
        if not self._log.handlers:
            handler = logging.StreamHandler(sys.stdout)
            handler.setFormatter(logging.Formatter("%(levelname)s %(message)s"))
            self._log.addHandler(handler)
            self._log.propagate = False
        self.set_level(level)

    def set_level(self, level: str) -> None:
        """Set the lowest level written: debug, info, warning or error."""
        self._log.setLevel(_LEVELS.get(str(level).lower(), logging.INFO))

    def child(self, **fields: Any) -> "EmberLogger":
        """A logger that adds `fields` to every line (same output, same level)."""
        child = EmberLogger.__new__(EmberLogger)
        child._log = self._log
        child._bound = {**self._bound, **fields}
        return child

    def _write(self, level: int, event: str, fields: dict[str, Any]) -> None:
        if not self._log.isEnabledFor(level):
            return
        parts = [event]
        for key, value in {**self._bound, **fields}.items():
            if value is None:
                continue
            if _hidden(key):
                value = "[hidden]"
            parts.append(f"{key}={_show(value)}")
        self._log.log(level, " ".join(parts))

    def debug(self, event: str, **fields: Any) -> None:
        """Detail for troubleshooting. Transcripts and replies belong here and nowhere else."""
        self._write(logging.DEBUG, event, fields)

    def info(self, event: str, **fields: Any) -> None:
        """What happened, without what was said."""
        self._write(logging.INFO, event, fields)

    def warning(self, event: str, **fields: Any) -> None:
        """Something failed that the bridge worked around."""
        self._write(logging.WARNING, event, fields)

    def error(self, event: str, **fields: Any) -> None:
        """Something failed that a person may need to fix."""
        self._write(logging.ERROR, event, fields)
