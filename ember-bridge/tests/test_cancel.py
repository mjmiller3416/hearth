"""Stopping a turn: when the hub answers `cancelled: true` (or 404), the model process and the
speech request are killed at once and nothing more is posted."""

from __future__ import annotations

import json
import os
import sys
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

import ember_bridge.turn as turn_module
from ember_bridge.config import Config
from ember_bridge.events import EventSender
from conftest import BREAK, DONE, BridgeThread, FakeBrain, FakeStt, text
from fake_hub import FakeHub
from fake_voice import FakeVoice


def wait_for(condition: Any, seconds: float = 3.0) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.01)
    return bool(condition())


@pytest.fixture
def quick_poll(monkeypatch: pytest.MonkeyPatch) -> None:
    """Ask the hub about a stop every 0.1 s instead of every 2 s, to keep the tests short."""

    class Quick(EventSender):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **{**kwargs, "poll_seconds": 0.1})

    monkeypatch.setattr(turn_module, "EventSender", Quick)


def long_reply(words: str) -> list[Any]:
    """Twenty sentences, a tenth of a second apart: about two seconds of writing."""
    steps: list[Any] = []
    for n in range(20):
        steps += [text(f"This is sentence number {n} of the reply. "), 0.1]
    return [*steps, BREAK, DONE]


def test_a_stop_mid_reply_kills_the_model_and_the_speech_and_posts_nothing_more(hub: FakeHub, voice: FakeVoice, config: Config, quick_poll: None) -> None:
    voice.piece_delay = 0.05  # each sentence takes a while to arrive, like real speech
    brain = FakeBrain(long_reply)
    with BridgeThread(config, brain=brain, stt=FakeStt()):
        turn = hub.add_turn(text="tell me a long story", conversation="c_story")
        assert wait_for(lambda: "audio" in hub.kinds(turn)), "speech never started"
        events_at_stop = len(hub.events(turn))
        stopped_at = time.monotonic()
        hub.cancel(turn)

        assert wait_for(lambda: brain.stopped == ["c_story"]), "the model was not told to stop"
        assert wait_for(lambda: not brain.busy.is_set()), "the reply kept being written"
        assert wait_for(lambda: len(voice.abandoned) >= 1), "the speech request was left running"
        took = time.monotonic() - stopped_at
        assert took < 1.0, f"stopping took {took:.2f} s"

        time.sleep(0.5)
        posts = hub.turns[turn].posts
        time.sleep(0.5)
        assert hub.turns[turn].posts == posts, "the bridge kept posting after it was told to stop"

    assert len(hub.events(turn)) == events_at_stop  # nothing was added after the stop
    assert hub.kinds(turn)[-1] not in ("done", "error")  # and no ending was sent either
    assert len(voice.speaks) < 20  # most of the reply was never sent to the voice
    assert brain.contexts[turn].cancelled is True  # tool calls for this turn are refused from here on


def test_a_stop_while_thinking_is_noticed_without_any_event_to_send(hub: FakeHub, voice: FakeVoice, config: Config, quick_poll: None) -> None:
    brain = FakeBrain(lambda words: [5.0, text("Too late."), BREAK, DONE])
    with BridgeThread(config, brain=brain, stt=FakeStt()):
        turn = hub.add_turn(text="search the web for something slow", conversation="c_slow")
        assert wait_for(lambda: hub.kinds(turn) == ["heard"] and brain.busy.is_set())
        hub.cancel(turn)
        assert wait_for(lambda: brain.stopped == ["c_slow"], 1.5), "an idle turn never asked the hub whether it was stopped"
        assert wait_for(lambda: not brain.busy.is_set())

    assert hub.turns[turn].empty_posts >= 1  # the empty post is how it found out
    assert hub.kinds(turn) == ["heard"]
    assert voice.speaks == []


def test_a_turn_the_hub_no_longer_knows_is_treated_as_stopped(hub: FakeHub, voice: FakeVoice, config: Config, quick_poll: None) -> None:
    brain = FakeBrain(long_reply)
    with BridgeThread(config, brain=brain, stt=FakeStt()):
        turn = hub.add_turn(text="tell me a long story", conversation="c_gone")
        assert wait_for(lambda: "say" in hub.kinds(turn))
        forgotten = hub.turns.pop(turn)  # the hub answers 404 for it from now on
        assert wait_for(lambda: brain.stopped == ["c_gone"]), "a 404 was not treated as a stop"
        assert wait_for(lambda: not brain.busy.is_set())
        hub.turns[turn] = forgotten

    assert "done" not in hub.kinds(turn)


def test_the_bridge_keeps_working_after_a_stop(hub: FakeHub, voice: FakeVoice, config: Config, quick_poll: None) -> None:
    replies = {"long": long_reply("x"), "short": [text("Four."), BREAK, DONE]}
    brain = FakeBrain(lambda words: replies["long" if "story" in words else "short"])
    with BridgeThread(config, brain=brain, stt=FakeStt()):
        first = hub.add_turn(text="tell me a long story", conversation="c_same")
        assert wait_for(lambda: "say" in hub.kinds(first))
        hub.cancel(first)
        assert wait_for(lambda: brain.stopped == ["c_same"])
        second = hub.add_turn(text="what is two plus two", conversation="c_same")
        events = hub.wait_done(second)

    assert events[-1] == {"type": "done", "spoken": True, "expects_reply": False}
    assert hub.said(second) == "Four."


def process_alive(pid: int) -> bool:
    try:
        state = Path(f"/proc/{pid}/stat").read_text().split(")")[-1].split()[0]
    except OSError:
        return False
    return state != "Z"


def test_a_stop_kills_the_real_model_process(hub: FakeHub, voice: FakeVoice, config: Config, quick_poll: None, tmp_path: Path) -> None:
    """The same, with the real Brain driving a (fake) `claude` process: the process must die."""
    script = tmp_path / "claude"
    script.write_text(f"#!/bin/sh\nexec {sys.executable} {Path(__file__).with_name('fake_claude.py')} \"$@\"\n")
    script.chmod(0o755)
    launches = Path(os.environ["HEARTH_EMBER_STATE"]) / "fake-claude.jsonl"

    with BridgeThread(replace(config, claude_command=str(script)), stt=FakeStt()):
        turn = hub.add_turn(text="SLOW please tell me a story", conversation="c_real")
        assert wait_for(lambda: "say" in hub.kinds(turn), 10), "the fake CLI never answered"
        pid = json.loads(launches.read_text().splitlines()[0])["pid"]
        assert process_alive(pid)
        stopped_at = time.monotonic()
        hub.cancel(turn)
        assert wait_for(lambda: not process_alive(pid)), "the model process survived the stop"
        assert time.monotonic() - stopped_at < 1.0

        # The same conversation carries on in a new process that was told what came before.
        again = hub.add_turn(text="and then?", conversation="c_real")
        hub.wait_done(again)
        assert "history=True" in hub.said(again)

    assert "done" not in hub.kinds(turn)
