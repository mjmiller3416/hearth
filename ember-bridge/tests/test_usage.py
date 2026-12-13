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
    assert UsageLog(str(folder), 30, LOG).prune() == 1
    assert not old.exists() and recent.exists() and (folder / "notes").exists()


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
