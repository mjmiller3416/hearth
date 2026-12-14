"""The record of real use (ember_bridge/usage.py)."""

from __future__ import annotations

import json
import os
import stat
from datetime import datetime, timedelta
from pathlib import Path

from ember_bridge.log import EmberLogger
from ember_bridge.usage import UsageLog, describe, read_days, replay, show

LOG = EmberLogger("ember-test", "error")


def test_off_keeps_nothing(tmp_path: Path) -> None:
    usage = UsageLog("", 30, LOG)
    usage.record("turn", "t_1", {"words": "hello"}, b"RIFFxxxx")
    assert not usage.on and usage.prune() == 0 and list(tmp_path.iterdir()) == []


def test_a_turn_is_kept_with_its_recording_for_this_user_only(tmp_path: Path) -> None:
    usage = UsageLog(str(tmp_path / "usage"), 30, LOG)
    usage.record("turn", "t_abcdef123456", {"words": "what time is it", "reply": "It's nine.", "outcome": "answered"}, b"RIFFwave")
    usage.record("run", "s_0011223344", {"cause": "name", "outcome": "nothing said", "name_score": 4.2})
    (day,) = list((tmp_path / "usage").iterdir())
    lines = [json.loads(line) for line in (day / "log.jsonl").read_text().splitlines()]
    assert [line["kind"] for line in lines] == ["turn", "run"]
    assert lines[0]["words"] == "what time is it" and lines[0]["id"] == "t_abcdef123456"
    clip = day / lines[0]["audio"]
    assert clip.read_bytes() == b"RIFFwave" and "audio" not in lines[1]
    for path, mode in ((tmp_path / "usage", 0o700), (day, 0o700), (day / "log.jsonl", 0o600), (clip, 0o600)):
        assert stat.S_IMODE(os.stat(path).st_mode) == mode, path


def test_old_days_are_deleted(tmp_path: Path) -> None:
    folder = tmp_path / "usage"
    old = folder / (datetime.now() - timedelta(days=40)).strftime("%Y-%m-%d")
    recent = folder / (datetime.now() - timedelta(days=3)).strftime("%Y-%m-%d")
    for day in (old, recent):
        day.mkdir(parents=True)
        (day / "log.jsonl").write_text("{}\n")
    (folder / "notes").mkdir()  # not a day: left alone
    # Nor are these, though each is ten characters long and sorts before every day: only a
    # folder named like a date is ever deleted.
    for name in ("0000000000", "1999backup", "2020-1-1-x"):
        (folder / name).mkdir()
        (folder / name / "keep.txt").write_text("someone put this here")
    assert UsageLog(str(folder), 30, LOG).prune() == 1
    assert not old.exists() and recent.exists() and (folder / "notes").exists()
    assert all((folder / name / "keep.txt").exists() for name in ("0000000000", "1999backup", "2020-1-1-x"))


def test_a_record_that_cannot_be_written_costs_nothing(tmp_path: Path) -> None:
    blocked = tmp_path / "file"
    blocked.write_text("not a folder")
    UsageLog(str(blocked / "usage"), 30, LOG).record("turn", "t_1", {"words": "x"}, b"RIFF")  # must not raise


def test_showing_and_trying_again(tmp_path: Path, capsys: object) -> None:
    usage = UsageLog(str(tmp_path), 30, LOG)
    usage.record(
        "turn", "t_1",
        {"heard_as": "named", "speaker": "mitchell", "transcript": "Melody what time is it", "words": "Melody what time is it",
         "reply": "Sounds like something is coming.", "outcome": "answered", "tools": [{"name": "get_weather", "ok": True}],
         "marks": {"transcript": 1.1, "first_text": 2.0}},
        b"clip-one",
    )  # fmt: skip
    usage.record("run", "s_1", {"cause": "name", "outcome": "nothing said", "name_score": 4.5}, b"clip-two")
    assert show(tmp_path, None, 0) == 2
    entries = [entry for _day, entry in read_days(tmp_path)]
    text = describe(entries[0])
    assert "mitchell" in text and "Melody what time is it" in text and "get_weather" in text and "transcript=1.1" in text
    assert "began by name (name 4.5): nothing said" in describe(entries[1])

    # A better speech model: the same recording comes out differently now.
    heard: list[bytes] = []

    def transcribe(data: bytes, hint: str) -> str:
        heard.append(data)
        return "Penelope, what time is it?"

    assert replay(tmp_path, None, transcribe, lambda transcript, how: transcript.split(", ", 1)[1]) == (1, 1)
    assert heard == [b"clip-one"], "only questions are tried again, not runs that came to nothing"


def test_the_screens_record_is_kept_owner_only_and_summarized(tmp_path: Path) -> None:
    from ember_bridge.usage import keep_screens, summarize_screens

    events = [
        {"at": "2026-12-13T21:00:00Z", "kind": "page", "path": "/", "screen": "a1", "device": "wall"},
        {"at": "2026-12-13T21:02:00Z", "kind": "page", "path": "/kitchen", "from": "/", "ms": 120000, "screen": "a1", "device": "wall"},
        {"at": "2026-12-13T21:02:05Z", "kind": "tap", "path": "/kitchen", "label": "Recipe", "screen": "a1", "device": "wall"},
        {"at": "2026-12-13T21:02:09Z", "kind": "tap", "path": "/kitchen", "label": "Recipe", "screen": "a1", "device": "wall"},
        {"at": "2026-12-13T21:03:00Z", "kind": "error", "path": "/kitchen", "label": "boom", "screen": "a1", "device": "wall"},
        {"at": "2026-12-13T22:00:00Z", "kind": "schedule", "path": "/", "label": "lights relax everywhere", "screen": "server", "device": "server"},
    ]
    path = keep_screens(tmp_path, "2026-12-13", events)
    assert oct(path.stat().st_mode & 0o777) == "0o600" and len(path.read_text().splitlines()) == 6
    text = "\n".join(summarize_screens(events))
    assert "1 screen(s): wall a1 (5)" in text
    assert "/          " in text and "2.0" in text, "two minutes on Home"
    assert "   2  /kitchen  Recipe" in text and "boom" in text and "lights relax everywhere" in text
