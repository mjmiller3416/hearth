"""A record of real use, kept on the home server: what was heard, said and done, and the sound.

Off unless `usage_dir` is set. Every question (a turn) and every time a puck started
listening (a run) becomes one line in `<usage_dir>/<day>/log.jsonl`; the recording it was
made from is kept beside it as a WAV. That is what makes it possible to say afterwards why
something went wrong ("what time is it" answered with nonsense), and to try a change against
what the family really said (`python -m ember_bridge usage replay`).

It holds the family's voices and words, so: this user only (0700 / 0600), never sent
anywhere, and days older than `usage_days` are deleted. Nothing is recorded while nobody has
said her name: only the few seconds of a run.
"""

from __future__ import annotations

import json
import os
import shutil
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Iterator

from .log import EmberLogger

#: How often old days are looked for (seconds).
PRUNE_EVERY_SECONDS = 6 * 3600.0


class UsageLog:
    """Writes the record. Every method is safe to call when it is off, and never raises:
    keeping a record must not cost anyone their answer."""

    def __init__(self, folder: str, days: int, log: EmberLogger) -> None:
        self.folder = Path(folder).expanduser() if folder else None
        self.days = max(1, int(days))
        self.log = log
        self._lock = threading.Lock()
        self._pruned = 0.0

    @property
    def on(self) -> bool:
        return self.folder is not None

    def _day(self, now: datetime) -> Path:
        assert self.folder is not None
        day = self.folder / now.strftime("%Y-%m-%d")
        if not day.is_dir():
            day.mkdir(parents=True, exist_ok=True)
            os.chmod(self.folder, 0o700)
            os.chmod(day, 0o700)
        return day

    def record(self, kind: str, ident: str, fields: dict[str, Any], audio: bytes | None = None) -> None:
        """Keep one line (`kind`: "turn" or "run") and, when given, its recording (a WAV)."""
        if self.folder is None:
            return
        try:
            now = datetime.now().astimezone()
            with self._lock:
                day = self._day(now)
                entry: dict[str, Any] = {"at": now.isoformat(timespec="milliseconds"), "kind": kind, "id": ident}
                if audio:
                    name = f"{now:%H%M%S}-{kind}-{ident[-8:]}.wav"
                    clip = day / name
                    clip.write_bytes(audio)
                    os.chmod(clip, 0o600)
                    entry["audio"] = name
                entry.update(fields)
                path = day / "log.jsonl"
                new = not path.exists()
                with path.open("a", encoding="utf-8") as out:
                    out.write(json.dumps(entry, ensure_ascii=False, separators=(",", ":")) + "\n")
                if new:
                    os.chmod(path, 0o600)
            if time.monotonic() - self._pruned > PRUNE_EVERY_SECONDS:
                self._pruned = time.monotonic()
                self.prune()
        except Exception as exc:  # a full disk, a folder that went away
            self.log.warning("usage.not_kept", why=type(exc).__name__, detail=str(exc)[:120])

    def prune(self) -> int:
        """Delete days older than `days`. Returns how many went."""
        if self.folder is None or not self.folder.is_dir():
            return 0
        cutoff = (datetime.now() - timedelta(days=self.days)).strftime("%Y-%m-%d")
        gone = 0
        for day in sorted(self.folder.iterdir()):
            if day.is_dir() and len(day.name) == 10 and day.name < cutoff:
                shutil.rmtree(day, ignore_errors=True)
                gone += 1
        if gone:
            self.log.info("usage.pruned", days=gone)
        return gone


def read_days(folder: Path, days: list[str] | None = None) -> Iterator[tuple[Path, dict[str, Any]]]:
    """Every kept line, oldest first, as (its day's folder, the line)."""
    if not folder.is_dir():
        return
    for day in sorted(folder.iterdir()):
        if not day.is_dir() or (days and day.name not in days):
            continue
        path = day / "log.jsonl"
        if not path.is_file():
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if isinstance(entry, dict):
                yield day, entry


def _clock(entry: dict[str, Any]) -> str:
    return str(entry.get("at") or "")[11:19]


def describe(entry: dict[str, Any]) -> str:
    """One kept line as a person reads it."""
    marks = entry.get("marks") if isinstance(entry.get("marks"), dict) else {}
    if entry.get("kind") == "run":
        how = entry.get("cause") or "?"
        score = f" (name {entry['name_score']})" if entry.get("name_score") else ""
        return f"{_clock(entry)}  puck  began by {how}{score}: {entry.get('outcome') or '?'}" + (
            f"  [{entry['audio']}]" if entry.get("audio") else ""
        )
    who = entry.get("speaker") or "?"
    heard = entry.get("words") if entry.get("words") is not None else entry.get("text")
    tools = ", ".join(str(t.get("name")) + ("" if t.get("ok") else " (failed)") for t in entry.get("tools") or [])
    timing = " ".join(f"{name}={marks[name]}" for name in ("transcript", "first_text", "first_audio") if name in marks)
    lines = [f"{_clock(entry)}  {entry.get('heard_as') or entry.get('via') or 'turn'}  {who}: “{heard or ''}”"]
    if entry.get("transcript") and entry.get("transcript") != heard:
        lines.append(f"            whole recording: “{entry['transcript']}”")
    lines.append(f"            → {entry.get('outcome') or '?'}" + (f": “{entry['reply']}”" if entry.get("reply") else ""))
    if tools or timing or entry.get("audio"):
        lines.append("            " + "  ".join(x for x in (tools, timing, f"[{entry['audio']}]" if entry.get("audio") else "") if x))
    return "\n".join(lines)


def show(folder: Path, days: list[str] | None, last: int) -> int:
    """Print the kept lines of `days` (default: the latest day). Returns how many."""
    if not days:
        known = sorted(d.name for d in folder.iterdir() if d.is_dir()) if folder.is_dir() else []
        days = known[-1:]
    entries = [entry for _day, entry in read_days(folder, days)]
    if last > 0:
        entries = entries[-last:]
    for entry in entries:
        print(describe(entry))
    if not entries:
        print("Nothing kept yet." if not days else f"Nothing kept for {', '.join(days)}.")
    return len(entries)


def replay(folder: Path, days: list[str] | None, transcribe: Any, strip: Any) -> tuple[int, int]:
    """Transcribe every kept recording again and print the ones that come out differently now.

    `transcribe(wav_bytes, hint) -> str` (`hint`: the names speech to text was told to expect
    at the time, "" when none), `strip(transcript, heard_as) -> str`. Returns (how many were
    tried, how many changed).
    """
    tried = changed = 0
    for day, entry in read_days(folder, days):
        if entry.get("kind") != "turn" or not entry.get("audio"):
            continue
        clip = day / str(entry["audio"])
        if not clip.is_file():
            continue
        tried += 1
        now = strip(transcribe(clip.read_bytes(), str(entry.get("hint") or "")), str(entry.get("heard_as") or ""))
        then = str(entry.get("words") or "")
        if now != then:
            changed += 1
            print(f"{day.name} {_clock(entry)}  [{entry['audio']}]\n    then: “{then}”\n    now:  “{now}”")
    print(f"{tried} recordings transcribed again, {changed} came out differently.")
    return tried, changed
