"""Voice PE pucks, against a fake puck (tests/fake_puck.py). Nothing here has run on hardware.

Each test plays a device's side of the ESPHome connection and checks what the bridge sends
back, in order, and what the puck would fetch and play.
"""

from __future__ import annotations

import asyncio
import inspect
import io
import json
import subprocess
import sys
import time
import wave
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any, AsyncIterator

import httpx
import pytest

import ember_bridge.satellite as satellite_module
from ember_bridge.brain import BrainEvent
from ember_bridge.config import Config, SatelliteConfig
from ember_bridge.govee import GoveeClient
from ember_bridge.hub import HubClient
from ember_bridge.log import EmberLogger
from ember_bridge.mcp_server import McpSession
from ember_bridge.prompt import turn_note
from ember_bridge.satellite import EsphomeLink, Event, LinkError, SatelliteManager
from ember_bridge.stt import SttError
from ember_bridge.tools import ToolRegistry
from ember_bridge.voices import VoiceMatch
from ember_bridge.tts import VoiceClient
from ember_bridge.turn import SORRY_HEARING, SORRY_THINKING, Parts
from conftest import BREAK, DONE, BridgeThread, FakeBrain, FakeStt, KeepingShelf, kept_recording, reply, text
from fake_hub import FakeHub
from fake_puck import FakePuck, quiet, talking
from fake_voice import FakeVoice, tone

#: What a whole, ordinary run sends the puck.
WHOLE_RUN = [
    "RUN_START", "STT_START", "STT_VAD_START", "STT_VAD_END", "STT_END", "INTENT_START",
    "INTENT_PROGRESS", "INTENT_END", "TTS_START", "TTS_END", "RUN_END",
]  # fmt: skip
#: The WAV header the test format is served with.
WAV_HEADER_BYTES = 44
#: Someone says a sentence and stops.
A_QUESTION = quiet(0.3) + talking(1.2) + quiet(1.0)


class ScriptedStt:
    """Stands in for the speech model: answers from a list, and keeps what it was handed."""

    def __init__(self, *answers: str | Exception) -> None:
        self.answers = list(answers)
        self.heard: list[bytes] = []

    async def transcribe(self, data: bytes) -> str:
        self.heard.append(data)
        answer = self.answers.pop(0) if self.answers else ""
        if isinstance(answer, Exception):
            raise answer
        return answer


def with_puck(config: Config, **changes: Any) -> Config:
    """The test settings plus one puck, served WAV on any free port."""
    puck = SatelliteConfig(name="kitchen", host="192.0.2.10", room="kitchen speaker")
    return replace(config, satellites=(puck,), satellite_audio_port=0, satellite_audio_format="wav", **changes)


@asynccontextmanager
async def serving(
    config: Config, puck: FakePuck, brain: Any, stt: Any, voices: Any = None, speech: Any = None
) -> AsyncIterator[SimpleNamespace]:
    """The pucks' side of the bridge, running, with the fake puck connected."""
    log = EmberLogger("ember-test", "error")
    hub = HubClient(config.hub_url, config.bridge_token, log)
    voice = VoiceClient(config.voice_url, config.voice_token_file, config.voice, log)
    govee = GoveeClient("", log)
    registry = ToolRegistry(hub, govee, log)
    await registry.refresh()
    parts = Parts(config, hub, stt, brain, voice, registry, log, voices, recordings=KeepingShelf())
    manager = SatelliteManager(parts, link_factory=puck.link, speech=speech)
    task = asyncio.create_task(manager.run())
    try:
        await asyncio.wait_for(puck.connected.wait(), 5)
        yield SimpleNamespace(manager=manager, satellite=manager.satellites[0], parts=parts, registry=registry)
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await voice.aclose()
        await govee.aclose()
        await hub.aclose()


async def settled(satellite: Any, timeout: float = 5.0) -> None:
    """Wait until the puck's run is completely over (the reply fetched, the address forgotten)."""
    deadline = time.monotonic() + timeout
    while satellite.current is not None:
        assert time.monotonic() < deadline, "the run never finished"
        await asyncio.sleep(0.01)


# ---------------------------------------------------------------------------- a normal run


def test_a_question_is_heard_answered_and_played(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    puck = FakePuck()
    brain = FakeBrain(lambda words: reply("It is ", "four o'clock."))
    stt = ScriptedStt("Penelope, what time is it")

    async def scenario() -> SimpleNamespace:
        async with serving(with_puck(config), puck, brain, stt) as rig:
            assert await puck.wake() == 0, "0 asks the puck for its microphone over the API connection"
            await puck.say(A_QUESTION)
            await puck.wait_for(Event.RUN_END)
            fetched = await puck.wait_fetched()
            await settled(rig.satellite)
            return SimpleNamespace(fetched=fetched, base=rig.manager.audio.public_url, streams=dict(rig.manager.audio._streams))

    seen = asyncio.run(scenario())
    assert puck.names() == WHOLE_RUN

    # The reply's address goes out at the start and again at the end, and streaming is asked for.
    url = puck.data(Event.RUN_START)["url"]
    assert url.startswith(seen.base + "/ember/") and url.endswith(".wav")
    assert puck.data(Event.TTS_END) == {"url": url}
    assert puck.data(Event.INTENT_PROGRESS) == {"tts_start_streaming": "1"}

    # The speech model got a 16 kHz mono WAV of what was said, and its words lost the name.
    with wave.open(io.BytesIO(stt.heard[0]), "rb") as heard:
        assert (heard.getframerate(), heard.getnchannels(), heard.getsampwidth()) == (16000, 1, 2)
        assert 1.4 <= heard.getnframes() / 16000 <= 2.6
    assert puck.data(Event.STT_END) == {"text": "what time is it"}
    conversation, words = brain.asked[0]
    assert words == "what time is it" and conversation.startswith("sat_kitchen_")
    assert puck.data(Event.INTENT_END) == {"conversation_id": conversation, "continue_conversation": "0"}
    assert puck.data(Event.TTS_START) == {"text": "It is four o'clock."}

    # A puck turn has no hub turn id, and says where it came from.
    (context,) = brain.contexts.values()
    assert context.turn_id is None and context.device == "kitchen speaker"
    assert hub.turns == {}, "a puck's run is never posted to the hub as a turn"

    # What the puck fetched: one whole WAV holding the sentence as the voice made it.
    fetched = seen.fetched
    assert (fetched.status, fetched.content_type, fetched.complete) == (200, "audio/wav", True)
    spoken = tone("It is four o'clock.")
    assert bytes(fetched.body[:4]) == b"RIFF"
    assert bytes(fetched.body[WAV_HEADER_BYTES : WAV_HEADER_BYTES + len(spoken)]) == spoken
    assert [request["text"] for request in voice.speaks] == ["It is four o'clock."]
    assert seen.streams == {}, "the reply's address is forgotten once it was fetched"


def test_the_camera_looks_while_someone_talks_to_a_puck(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    """The camera takes no stills until then (faces.py, GLANCE_SECONDS)."""
    puck = FakePuck()
    glances: list[int] = []

    async def scenario() -> None:
        async with serving(with_puck(config), puck, FakeBrain(lambda words: reply("Hi.")), ScriptedStt("Penelope, hello")) as rig:
            rig.parts.glance = lambda: glances.append(len(puck.names()))
            assert glances == []
            await puck.wake()
            await puck.say(A_QUESTION)
            assert len(glances) == 1, "it looks as the listening starts, before the talking is over"
            await puck.wait_for(Event.RUN_END)
            await puck.wait_fetched()
            await settled(rig.satellite)

    asyncio.run(scenario())
    assert len(glances) == 1


def test_a_long_answer_starts_playing_before_it_is_finished(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    puck = FakePuck()
    brain = FakeBrain(lambda words: [text("Here is the first part. "), 0.6, text("And here is the rest."), BREAK, DONE])

    async def scenario() -> tuple[float, float]:
        async with serving(with_puck(config), puck, brain, ScriptedStt("tell me a story")) as rig:
            await puck.wake()
            await puck.say(A_QUESTION)
            await puck.wait_for(Event.INTENT_PROGRESS)
            started = time.monotonic()
            await puck.wait_for(Event.TTS_END)
            finished = time.monotonic()
            fetched = await puck.wait_fetched()
            await settled(rig.satellite)
            assert fetched.complete
            both = tone("Here is the first part.") + tone("And here is the rest.")
            assert len(fetched.body) >= WAV_HEADER_BYTES + len(both)
            return started, finished

    started, finished = asyncio.run(scenario())
    assert finished - started >= 0.5, "the puck was told to start fetching while Claude was still writing"
    assert puck.names() == WHOLE_RUN


# ---------------------------------------------------------------------------- nothing to answer


def test_a_wake_word_with_nothing_after_it_ends_quietly(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    puck = FakePuck()
    brain, stt = FakeBrain(), ScriptedStt("should never be asked")

    async def scenario() -> None:
        async with serving(with_puck(config), puck, brain, stt) as rig:
            await puck.wake()
            await puck.say(quiet(8.5))
            await puck.wait_for(Event.RUN_END)
            await settled(rig.satellite)

    asyncio.run(scenario())
    # No STT_VAD_END: the firmware ignores a RUN_END that lands while it is closing its microphone.
    assert puck.names() == ["RUN_START", "STT_START", "RUN_END"]
    assert stt.heard == [] and brain.asked == [] and voice.speaks == []
    assert puck.fetches == []


def test_music_from_another_speaker_is_not_taken_for_a_question(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    # Loud, but no voice in it: with a speech detector the run ends as if nothing was said,
    # instead of recording the song for 30 seconds and sending it to the speech model.
    puck = FakePuck()
    brain, stt = FakeBrain(), ScriptedStt("should never be asked")
    made: list[Any] = []

    class NoVoice:
        def feed(self, pcm: bytes) -> float:
            return 0.05

    def detector() -> NoVoice:
        made.append(NoVoice())
        return made[-1]

    async def scenario() -> None:
        async with serving(with_puck(config), puck, brain, stt, speech=detector) as rig:
            await puck.wake()
            await puck.say(talking(8.5))
            await puck.wait_for(Event.RUN_END)
            await settled(rig.satellite)

    asyncio.run(scenario())
    assert len(made) == 1, "one detector per run"
    assert puck.names() == ["RUN_START", "STT_START", "RUN_END"]
    assert stt.heard == [] and brain.asked == []


def test_a_noise_the_speech_model_hears_no_words_in_ends_without_an_answer(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    puck = FakePuck()
    brain = FakeBrain()

    async def scenario() -> None:
        async with serving(with_puck(config), puck, brain, ScriptedStt("")) as rig:
            await puck.wake()
            await puck.say(A_QUESTION)
            await puck.wait_for(Event.RUN_END)
            await settled(rig.satellite)

    asyncio.run(scenario())
    assert puck.names() == ["RUN_START", "STT_START", "STT_VAD_START", "STT_VAD_END", "ERROR", "RUN_END"]
    # The one code the stock firmware's ring does not flash red for.
    assert puck.data(Event.ERROR)["code"] == "stt-no-text-recognized"
    assert brain.asked == [] and voice.speaks == []


# ---------------------------------------------------------------------------- failures


def test_when_the_speech_model_fails_the_puck_says_so(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    puck = FakePuck()
    brain = FakeBrain()

    async def scenario() -> Any:
        async with serving(with_puck(config), puck, brain, ScriptedStt(SttError("the model fell over"))) as rig:
            await puck.wake()
            await puck.say(A_QUESTION)
            await puck.wait_for(Event.RUN_END)
            fetched = await puck.wait_fetched()
            await settled(rig.satellite)
            return fetched

    fetched = asyncio.run(scenario())
    assert puck.names() == [
        "RUN_START", "STT_START", "STT_VAD_START", "STT_VAD_END", "INTENT_PROGRESS", "INTENT_END", "TTS_START", "TTS_END", "RUN_END",
    ]  # fmt: skip
    assert puck.data(Event.TTS_START) == {"text": SORRY_HEARING}
    assert puck.data(Event.INTENT_END)["continue_conversation"] == "0"
    assert fetched.complete and bytes(fetched.body[WAV_HEADER_BYTES:]).startswith(tone(SORRY_HEARING))
    assert brain.asked == []


def test_when_the_speech_model_and_the_voice_both_fail_the_ring_shows_an_error(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    puck = FakePuck()
    voice.mode = "error"

    async def scenario() -> None:
        async with serving(with_puck(config), puck, FakeBrain(), ScriptedStt(SttError("no model"))) as rig:
            await puck.wake()
            await puck.say(A_QUESTION)
            await puck.wait_for(Event.RUN_END)
            await settled(rig.satellite)

    asyncio.run(scenario())
    assert puck.names() == ["RUN_START", "STT_START", "STT_VAD_START", "STT_VAD_END", "ERROR", "RUN_END"]
    assert puck.data(Event.ERROR)["code"] == "stt-failed"
    assert puck.fetches == [], "the puck was never told to fetch a reply that has no audio"


def test_when_claude_fails_the_puck_apologizes_in_its_own_voice(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    puck = FakePuck()
    brain = FakeBrain(lambda words: [BrainEvent("done", ok=False, error="exited")])

    async def scenario() -> None:
        async with serving(with_puck(config), puck, brain, ScriptedStt("what is for dinner")) as rig:
            await puck.wake()
            await puck.say(A_QUESTION)
            await puck.wait_for(Event.RUN_END)
            await puck.wait_fetched()
            await settled(rig.satellite)

    asyncio.run(scenario())
    assert puck.names() == WHOLE_RUN
    assert puck.data(Event.TTS_START) == {"text": SORRY_THINKING}
    assert [request["text"] for request in voice.speaks] == [SORRY_THINKING]


def test_an_answer_with_no_voice_ends_in_an_error_not_in_silence(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    puck = FakePuck()
    voice.mode = "error"

    async def scenario() -> None:
        async with serving(with_puck(config), puck, FakeBrain(), ScriptedStt("what is two plus two")) as rig:
            await puck.wake()
            await puck.say(A_QUESTION)
            await puck.wait_for(Event.RUN_END)
            await settled(rig.satellite)

    asyncio.run(scenario())
    assert puck.names() == ["RUN_START", "STT_START", "STT_VAD_START", "STT_VAD_END", "STT_END", "INTENT_START", "ERROR", "RUN_END"]
    assert puck.data(Event.ERROR)["code"] == "tts-failed"


def test_a_reply_the_puck_cannot_reach_is_given_up_on(hub: FakeHub, voice: FakeVoice, config: Config, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(satellite_module, "FETCH_GRACE_SECONDS", 0.2)
    puck = FakePuck()
    puck.fetches_replies = False  # the port forward is missing

    async def scenario() -> tuple[str, dict[str, Any]]:
        async with serving(with_puck(config), puck, FakeBrain(), ScriptedStt("what is two plus two")) as rig:
            await puck.wake()
            run = None
            await puck.say(A_QUESTION)
            run = rig.satellite.current
            await puck.wait_for(Event.RUN_END)
            await settled(rig.satellite)
            return run.outcome, dict(rig.manager.audio._streams)

    outcome, streams = asyncio.run(scenario())
    assert puck.names() == WHOLE_RUN, "the bridge did its part"
    assert outcome == "answered" and streams == {}, "and did not keep the unfetched reply around"


# ---------------------------------------------------------------------------- stopping


def slow_answer(words: str) -> list[Any]:
    """Claude says one sentence, then takes far longer than any test waits."""
    return [text("Let me think about that. "), 30.0, text("Never said."), BREAK, DONE]


def test_the_button_stops_an_answer_mid_sentence(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    puck = FakePuck()
    brain = FakeBrain(slow_answer)

    async def scenario() -> tuple[Any, float]:
        async with serving(with_puck(config), puck, brain, ScriptedStt("tell me everything")) as rig:
            await puck.wake()
            await puck.say(A_QUESTION)
            await puck.wait_for(Event.INTENT_PROGRESS)
            await asyncio.sleep(0.2)  # the puck is playing the first sentence
            run = rig.satellite.current
            pressed = time.monotonic()
            await puck.press_stop()
            await puck.wait_for(Event.RUN_END)
            took = time.monotonic() - pressed
            fetched = await puck.wait_fetched()
            await settled(rig.satellite)
            assert run.outcome == "stopped" and run.context.cancelled
            await asyncio.sleep(0.2)
            return fetched, took

    fetched, took = asyncio.run(scenario())
    assert took < 1.0, "stopping doesn't wait for Claude"
    assert puck.names() == ["RUN_START", "STT_START", "STT_VAD_START", "STT_VAD_END", "STT_END", "INTENT_START", "INTENT_PROGRESS", "RUN_END"]
    assert not fetched.complete, "the reply's audio stops where it was"
    (conversation, _words), = brain.asked
    assert brain.stopped == [conversation], "Claude's process for the conversation is killed"
    assert not brain.busy.is_set()
    assert "Never said." not in [request["text"] for request in voice.speaks]


def test_a_puck_that_stops_fetching_stops_the_answer_too(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    # After TTS_END the firmware tells nobody about a stop: it just closes the fetch. Before
    # it, it does both. Either way a dropped fetch must end the work.
    puck = FakePuck()
    puck.hang_up_after = 2000
    brain = FakeBrain(slow_answer)

    async def scenario() -> str:
        async with serving(with_puck(config), puck, brain, ScriptedStt("tell me everything")) as rig:
            await puck.wake()
            await puck.say(A_QUESTION)
            await puck.wait_for(Event.INTENT_PROGRESS)
            run = rig.satellite.current
            await puck.wait_for(Event.RUN_END, timeout=3)
            await settled(rig.satellite)
            return run.outcome

    assert asyncio.run(scenario()) == "stopped"
    assert puck.names()[-1] == "RUN_END" and "TTS_END" not in puck.names()
    assert brain.stopped == [brain.asked[0][0]]


def test_a_reply_stopped_while_it_plays_does_not_make_the_next_run_a_follow_up(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    """The answer asked a question and was stopped on the puck while it played. After RUN_END
    the firmware tells nobody about a stop, it only closes the fetch; and it hands the last
    conversation id back with every start for five minutes. That start used to be taken for
    the answer to the question (on a puck the server hears: she listened after being stopped)."""
    puck = FakePuck()
    puck.fetches_replies = False  # the fetch, and its hanging up, are played by hand below
    brain = FakeBrain(lambda words: reply("Sure. For how long?"))

    async def scenario() -> tuple[bool, bool]:
        async with serving(with_puck(config), puck, brain, ScriptedStt("set a timer")) as rig:
            await puck.wake()
            first = rig.satellite.current
            await puck.say(A_QUESTION)
            await puck.wait_for(Event.RUN_END)
            conversation = puck.data(Event.INTENT_END)["conversation_id"]
            asked = rig.satellite.expecting_reply == conversation
            # What the audio server notes when a puck closes the connection before the end.
            first.stream.hung_up = True
            first.stream.fetched.set()
            first.stream.done.set()
            await settled(rig.satellite)
            # The wake word, a minute later.
            await puck.wake(conversation_id=conversation)
            second = rig.satellite.current
            await puck.say(quiet(0.3))
            await puck.press_stop()
            await settled(rig.satellite)
            return asked, second.follow_up

    assert asyncio.run(scenario()) == (True, False)


def test_a_new_run_replaces_one_still_going_without_a_stray_run_end(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    puck = FakePuck()
    brain = FakeBrain(lambda words: slow_answer(words) if words == "first" else reply("Second answer."))

    async def scenario() -> None:
        async with serving(with_puck(config), puck, brain, ScriptedStt("first", "second")) as rig:
            await puck.wake()
            await puck.say(A_QUESTION)
            await puck.wait_for(Event.INTENT_PROGRESS)
            await puck.wake()  # the puck starts over (it would only do this after stopping itself)
            await puck.say(A_QUESTION)
            await puck.wait_for(Event.RUN_END)
            await settled(rig.satellite)

    asyncio.run(scenario())
    names = puck.names()
    assert names.count("RUN_END") == 1 and names[-1] == "RUN_END", "the replaced run said nothing more"
    assert names.count("RUN_START") == 2
    assert [words for _conversation, words in brain.asked] == ["first", "second"]


# ---------------------------------------------------------------------------- a follow-up


def test_a_question_in_the_answer_opens_a_follow_up_in_the_same_conversation(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    puck = FakePuck()
    brain = FakeBrain(lambda words: reply("Sure. For how long?") if "timer" in words else reply("Ten minutes it is."))

    async def scenario() -> tuple[bool, bool]:
        async with serving(with_puck(config), puck, brain, ScriptedStt("set a timer", "ten minutes")) as rig:
            await puck.wake()
            first = rig.satellite.current
            await puck.say(A_QUESTION)
            # The fake firmware plays the reply to its end, then starts listening again by itself.
            await puck.wait_for(Event.RUN_START, count=2)
            second = rig.satellite.current
            await puck.say(quiet(0.2) + talking(0.8) + quiet(1.0))
            await puck.wait_for(Event.RUN_END, count=2)
            await puck.wait_fetched(2)
            await settled(rig.satellite)
            return first.follow_up, second.follow_up

    first_was, second_was = asyncio.run(scenario())
    assert (first_was, second_was) == (False, True)
    assert puck.names() == WHOLE_RUN + WHOLE_RUN
    conversation = brain.asked[0][0]
    assert brain.asked == [(conversation, "set a timer"), (conversation, "ten minutes")]
    assert puck.data(Event.INTENT_END, 0) == {"conversation_id": conversation, "continue_conversation": "1"}
    assert puck.data(Event.INTENT_END, 1) == {"conversation_id": conversation, "continue_conversation": "0"}
    assert brain.stopped == [], "the follow-up must not kill the conversation's Claude process"


def test_a_follow_up_nobody_answers_closes_sooner_than_a_wake_word_does(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    puck = FakePuck()
    brain = FakeBrain(lambda words: reply("Which list?"))

    async def scenario() -> None:
        async with serving(with_puck(config), puck, brain, ScriptedStt("add milk")) as rig:
            await puck.wake()
            await puck.say(A_QUESTION)
            await puck.wait_for(Event.RUN_START, count=2)
            await puck.say(quiet(5.5))  # a wake word waits 8 seconds; a follow-up 5
            await puck.wait_for(Event.RUN_END, count=2, timeout=2)
            await settled(rig.satellite)

    asyncio.run(scenario())
    assert puck.names() == WHOLE_RUN + ["RUN_START", "STT_START", "RUN_END"]
    assert len(brain.asked) == 1


async def ask_once(config: Config, brain: FakeBrain, voices: Any = None) -> list[str]:
    """One whole question on a fake puck. Returns the events the puck was sent."""
    puck = FakePuck()
    async with serving(config, puck, brain, ScriptedStt("what time is it"), voices) as rig:
        await puck.wake()
        await puck.say(A_QUESTION)
        await puck.wait_for(Event.RUN_END)
        await puck.wait_fetched()
        await settled(rig.satellite)
    return puck.names()


def test_a_puck_turn_is_told_the_household_by_the_hub(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    brain = FakeBrain(lambda words: reply("It is four o'clock."))
    assert asyncio.run(ask_once(with_puck(config), brain)) == WHOLE_RUN

    # The hub never saw the turn, so the bridge asked it for the family's clock and names.
    assert hub.household_reads == 1
    turn = brain.turns[0]
    assert turn["household"]["timezone"] == "America/New_York"
    note = turn_note(turn)
    assert "It is Tuesday, December 8, 2026, 6:42 PM (America/New_York)." in note
    assert "Household: Mitchell (adult), Maryann (adult), Lincoln (kid)." in note
    # A puck in a shared room doesn't know who is talking.
    assert turn["speaker"] is None and "Speaking: not known" in note


def test_one_persons_puck_says_who_is_speaking_and_that_a_kid_is_a_kid(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    brain = FakeBrain(lambda words: reply("It is four o'clock."))
    his = SatelliteConfig(name="bedroom", host="192.0.2.11", speaker="lincoln")
    assert asyncio.run(ask_once(replace(with_puck(config), satellites=(his,)), brain)) == WHOLE_RUN

    turn = brain.turns[0]
    assert turn["speaker"] == {"key": "lincoln", "name": "Lincoln", "role": "kid"}
    assert "Speaking: Lincoln, a kid (key: lincoln)." in turn_note(turn)


class KnowsLincoln:
    """A voice book that hears Lincoln in every recording, and keeps what it was handed."""

    def __init__(self) -> None:
        self.heard: list[bytes] = []

    async def identify(self, data: bytes, skip_seconds: float = 0.0, seen: dict[str, Any] | None = None) -> VoiceMatch:
        self.heard.append(data)
        return VoiceMatch(key="lincoln", score=0.81, margin=0.4)


def test_a_known_voice_on_a_shared_puck_says_who_is_speaking(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    brain = FakeBrain(lambda words: reply("It is four o'clock."))
    book = KnowsLincoln()
    assert asyncio.run(ask_once(with_puck(config), brain, book)) == WHOLE_RUN

    # The recording the speech model got (a WAV) was matched, and Lincoln is the speaker.
    assert len(book.heard) == 1 and book.heard[0][:4] == b"RIFF"
    turn = brain.turns[0]
    assert turn["speaker"] == {"key": "lincoln", "name": "Lincoln", "role": "kid", "by_voice": True}
    assert "Speaking: Lincoln, a kid (key: lincoln), recognised by voice." in turn_note(turn)


def test_a_hub_that_cannot_say_who_lives_here_does_not_hold_up_the_answer(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    hub.household = None  # an older Hearth: no such route (404)
    brain = FakeBrain(lambda words: reply("It is four o'clock."))
    his = SatelliteConfig(name="bedroom", host="192.0.2.11", speaker="Lincoln")
    assert asyncio.run(ask_once(replace(with_puck(config), satellites=(his,)), brain)) == WHOLE_RUN

    turn = brain.turns[0]
    assert turn["household"] is None
    # The owner's name from the config still goes along, without a role.
    assert turn["speaker"] == {"name": "Lincoln"} and "Speaking: Lincoln." in turn_note(turn)


def test_the_puck_hands_back_the_conversation_for_a_later_question(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    # The firmware keeps the id it was given for five minutes and sends it with the next wake word.
    puck = FakePuck()
    brain = FakeBrain(lambda words: reply("Done."))

    async def scenario() -> None:
        async with serving(with_puck(config), puck, brain, ScriptedStt("turn on the lights", "now turn them off")) as rig:
            await puck.wake()
            await puck.say(A_QUESTION)
            await puck.wait_for(Event.RUN_END)
            await puck.wait_fetched()
            await settled(rig.satellite)
            await puck.wake(conversation_id=puck.data(Event.INTENT_END)["conversation_id"])
            assert rig.satellite.current.follow_up is False
            await puck.say(A_QUESTION)
            await puck.wait_for(Event.RUN_END, count=2)
            await settled(rig.satellite)

    asyncio.run(scenario())
    assert brain.asked[0][0] == brain.asked[1][0]


# ---------------------------------------------------------------------------- the connection


def quick_retries(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(satellite_module, "RECONNECT_FIRST_SECONDS", 0.05)
    monkeypatch.setattr(satellite_module, "RECONNECT_LAST_SECONDS", 0.2)


def test_a_puck_that_is_off_at_start_up_is_tried_again_until_it_answers(
    hub: FakeHub, voice: FakeVoice, config: Config, monkeypatch: pytest.MonkeyPatch
) -> None:
    quick_retries(monkeypatch)
    puck = FakePuck()
    puck.connect_failures = [LinkError("unreachable"), LinkError("unreachable"), LinkError("unreachable")]

    async def scenario() -> None:
        async with serving(with_puck(config), puck, FakeBrain(), ScriptedStt("are you there")) as rig:
            assert puck.connects == 4 and rig.satellite.connected
            await puck.wake()
            await puck.say(A_QUESTION)
            await puck.wait_for(Event.RUN_END)
            await settled(rig.satellite)

    asyncio.run(scenario())
    assert puck.names() == WHOLE_RUN
    assert puck.linked[0].host == "192.0.2.10"


def test_a_lost_connection_drops_the_run_silently_and_reconnects(
    hub: FakeHub, voice: FakeVoice, config: Config, monkeypatch: pytest.MonkeyPatch
) -> None:
    quick_retries(monkeypatch)
    puck = FakePuck()
    brain = FakeBrain(slow_answer)

    async def scenario() -> tuple[int, str]:
        async with serving(with_puck(config), puck, brain, ScriptedStt("tell me everything", "hello again")) as rig:
            await puck.wake()
            await puck.say(A_QUESTION)
            await puck.wait_for(Event.INTENT_PROGRESS)
            run = rig.satellite.current
            before = len(puck.events)
            await puck.lose_connection()
            await asyncio.wait_for(puck.connected.wait(), 3)
            await settled(rig.satellite)
            assert len(puck.events) == before, "nothing is sent to a puck that is gone"
            return puck.connects, run.outcome

    connects, outcome = asyncio.run(scenario())
    assert connects == 2 and outcome == "dropped"
    assert brain.stopped == [brain.asked[0][0]]


def test_hushing_switches_the_wake_word_off_and_back_on(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    puck = FakePuck()

    async def scenario() -> None:
        async with serving(with_puck(config), puck, FakeBrain(), FakeStt()) as rig:
            await asyncio.sleep(0.05)  # the session reads the wake words first
            rig.manager.hush(0.3)
            await asyncio.sleep(0.1)
            assert puck.listen_calls == [()], "no wake word while hushed"
            rig.manager.hush(0.3)  # a second recording: longer, and no second "off"
            await asyncio.sleep(0.25)
            assert puck.listen_calls == [()], "the second hush pushed the end back"
            await asyncio.sleep(0.3)
            assert puck.listen_calls == [(), ("okay_nabu",)], "and then it listens for what it listened for before"

    asyncio.run(scenario())


def test_a_bridge_that_stops_mid_hush_gives_the_puck_its_wake_word_back(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    puck = FakePuck()
    puck.wake_word_ids = {"okay_nabu": "Okay Nabu", "penelope": "Penelope"}

    async def scenario() -> None:
        async with serving(with_puck(config), puck, FakeBrain(), FakeStt()) as rig:
            rig.satellite.settings = replace(rig.satellite.settings, wake_word="penelope")
            await asyncio.sleep(0.05)
            rig.manager.hush(60)
            await asyncio.sleep(0.1)
            assert puck.active_wake_words == ()

    asyncio.run(scenario())
    assert puck.listen_calls[-1] == ("penelope",)


def test_a_hush_never_leaves_a_puck_without_a_wake_word(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    """A hush used to put back exactly what it had found, or the configured id whether or
    not the firmware has it: no wake word at all in each of these three (2026-12-13)."""

    async def hushed(puck: FakePuck, wake_word: str = "") -> Any:
        settings = replace(with_puck(config).satellites[0], wake_word=wake_word)
        async with serving(replace(with_puck(config), satellites=(settings,)), puck, FakeBrain(), FakeStt()) as rig:
            await asyncio.sleep(0.05)  # the session reads the wake words first
            words = rig.satellite.wake_words
            rig.manager.hush(0.2)
            await asyncio.sleep(0.5)
            return words

    # Its wake words could not be read: switched off, nothing would be known to switch back on.
    unknown = FakePuck()

    async def broken(choose: str = "") -> Any:
        raise LinkError("failed")

    unknown.wake_words = broken  # type: ignore[method-assign]
    assert asyncio.run(hushed(unknown)) is None
    assert unknown.listen_calls == [] and unknown.active_wake_words == ("okay_nabu",), "left alone"

    # It was already listening for nothing (a bridge killed in the middle of an earlier hush).
    deaf = FakePuck()
    deaf.active_wake_words = ()
    asyncio.run(hushed(deaf))
    assert deaf.listen_calls == [(), ("okay_nabu",)], "the first word its firmware has, not nothing again"

    # The configured id isn't in its firmware (a custom word before the custom firmware).
    stock = FakePuck()
    asyncio.run(hushed(stock, "hey_ember"))
    assert stock.listen_calls == [(), ("okay_nabu",)], "what it listened for before, not an id it doesn't have"


def test_the_bridge_serves_the_hub_while_a_puck_is_off_and_stops_cleanly(
    hub: FakeHub, voice: FakeVoice, config: Config, monkeypatch: pytest.MonkeyPatch
) -> None:
    quick_retries(monkeypatch)
    puck = FakePuck()
    puck.connect_failures = [LinkError("unreachable")] * 500
    with BridgeThread(with_puck(config), brain=FakeBrain(), stt=FakeStt(), satellite_links=puck.link) as running:
        turn = hub.add_turn(text="what is two plus two")
        events = hub.wait_done(turn, 5)
        assert running.bridge is not None and running.bridge.satellites is not None
        time.sleep(0.5)
    assert events[-1] == {"type": "done", "spoken": True, "expects_reply": False}
    assert puck.connects >= 3, "and it kept trying the puck meanwhile"


def test_a_missing_library_is_logged_and_the_hub_is_still_served(
    hub: FakeHub, voice: FakeVoice, config: Config, monkeypatch: pytest.MonkeyPatch
) -> None:
    quick_retries(monkeypatch)
    monkeypatch.setitem(sys.modules, "aioesphomeapi", None)  # `import aioesphomeapi` now fails
    with pytest.raises(LinkError) as failure:
        EsphomeLink(SatelliteConfig(name="kitchen", host="192.0.2.10"))
    assert failure.value.reason == "no_library"
    # No fake connection handed in: the bridge would use the real client, which can't be imported.
    with BridgeThread(with_puck(config), brain=FakeBrain(), stt=FakeStt()):
        turn = hub.add_turn(text="what is two plus two")
        events = hub.wait_done(turn, 5)
    assert events[-1]["type"] == "done"


def test_the_configured_wake_word_is_chosen_on_the_puck(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    puck = FakePuck()
    wanted = replace(with_puck(config).satellites[0], wake_word="hey_jarvis")

    async def scenario() -> Any:
        async with serving(replace(with_puck(config), satellites=(wanted,)), puck, FakeBrain(), ScriptedStt()) as rig:
            await asyncio.sleep(0.05)
            return rig.satellite.wake_words

    words = asyncio.run(scenario())
    assert puck.active_wake_words == ("hey_jarvis",) and words.active == ("hey_jarvis",)
    assert sorted(words.available) == ["hey_jarvis", "hey_mycroft", "okay_nabu"]


def test_a_puck_is_left_listening_for_what_it_was_unless_told(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    async def connect(wake_word: str, puck: FakePuck) -> None:
        settings = replace(with_puck(config).satellites[0], wake_word=wake_word)
        async with serving(replace(with_puck(config), satellites=(settings,)), puck, FakeBrain(), ScriptedStt("hello")) as rig:
            await asyncio.sleep(0.05)
            # Either way the puck is served.
            await puck.wake()
            await puck.say(A_QUESTION)
            await puck.wait_for(Event.RUN_END)
            await settled(rig.satellite)

    unset, unknown, mute = FakePuck(), FakePuck(), FakePuck()
    asyncio.run(connect("", unset))
    assert unset.active_wake_words == ("okay_nabu",)
    # An id the firmware doesn't have (a custom word before the custom firmware is flashed).
    asyncio.run(connect("hey_ember", unknown))
    assert unknown.active_wake_words == ("okay_nabu",) and unknown.names() == WHOLE_RUN

    # A puck that fails to answer the question at all.
    async def broken(choose: str = "") -> Any:
        raise LinkError("failed")

    mute.wake_words = broken  # type: ignore[method-assign]
    asyncio.run(connect("hey_jarvis", mute))
    assert mute.names() == WHOLE_RUN


# ---------------------------------------------------------------------------- no pucks


def test_with_no_satellites_the_bridge_is_what_it_was(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    assert config.satellites == ()
    with BridgeThread(config, brain=FakeBrain(), stt=FakeStt()) as running:
        turn = hub.add_turn(text="what is two plus two")
        events = hub.wait_done(turn, 5)
        bridge = running.bridge
        assert bridge is not None and bridge.satellites is None
        assert sorted(task.get_name() for task in bridge._helpers) == ["ember-stt-load", "ember-sweep", "ember-tools", "ember-voices", "ember-watchdog"]
    assert events[-1] == {"type": "done", "spoken": True, "expects_reply": False}


def test_with_no_satellites_nothing_of_theirs_is_even_imported() -> None:
    # In a fresh interpreter: the service, the command line and the config load without the
    # satellite modules, the ESPHome client or the audio encoder.
    code = (
        "import sys\n"
        "import ember_bridge.service, ember_bridge.__main__, ember_bridge.config\n"
        "unwanted = [m for m in ('ember_bridge.satellite', 'ember_bridge.satellite_audio', 'aioesphomeapi', 'av') if m in sys.modules]\n"
        "print(unwanted)\n"
    )
    root = Path(__file__).resolve().parents[1]
    done = subprocess.run([sys.executable, "-c", code], cwd=root, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == "[]"


# ---------------------------------------------------------------------------- tools


class ToolUsingBrain(FakeBrain):
    """A brain that runs one Hearth tool through the registry, as Claude's MCP call would."""

    def __init__(self, registry_of: Any) -> None:
        super().__init__(lambda words: reply("Added."))
        self.registry_of = registry_of
        self.result: Any = None

    async def ask(self, turn: dict[str, Any], words: str, context: Any) -> AsyncIterator[BrainEvent]:
        session = McpSession("key", "secret", "http://127.0.0.1/mcp/key", turn=context)
        self.result = await self.registry_of().call(session, "add_shopping_item", {"name": "milk"})
        yield BrainEvent("tool", tool="mcp__ember__add_shopping_item")
        async for event in super().ask(turn, words, context):
            yield event


def test_a_tool_called_from_a_puck_turn_reaches_the_hub_without_a_turn_id(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    puck = FakePuck()
    holder: dict[str, Any] = {}
    brain = ToolUsingBrain(lambda: holder["registry"])

    async def scenario() -> None:
        async with serving(with_puck(config), puck, brain, ScriptedStt("add milk to the list")) as rig:
            holder["registry"] = rig.registry
            await puck.wake()
            await puck.say(A_QUESTION)
            await puck.wait_for(Event.RUN_END)
            await puck.wait_fetched()
            await settled(rig.satellite)

    asyncio.run(scenario())
    assert hub.tool_calls == [("add_shopping_item", {"name": "milk"}, None)]
    assert brain.result is not None and not brain.result.is_error
    assert puck.names() == WHOLE_RUN


def test_what_a_tool_call_sends_the_hub_with_and_without_a_turn() -> None:
    bodies: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return httpx.Response(200, json={"ok": True, "status": 200, "result": {}})

    async def scenario() -> None:
        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        hub = HubClient("https://hearth.example", "token", EmberLogger("ember-test", "error"), client=client)
        await hub.call_tool("t_1", "get_shopping_list", {})
        await hub.call_tool(None, "get_shopping_list", {}, device="kitchen speaker")
        await hub.call_tool(None, "get_shopping_list", {})
        await hub.aclose()

    asyncio.run(scenario())
    # A turn from the hub sends exactly what it always has.
    assert bodies[0] == {"turn_id": "t_1", "name": "get_shopping_list", "arguments": {}}
    assert bodies[1] == {"turn_id": None, "name": "get_shopping_list", "arguments": {}, "device": "kitchen speaker"}
    assert bodies[2] == {"turn_id": None, "name": "get_shopping_list", "arguments": {}}


# ---------------------------------------------------------------------------- the real library


def test_the_real_client_still_has_the_calls_this_module_makes() -> None:
    # No device and no network: only that aioesphomeapi's names and numbers are the ones used.
    api = pytest.importorskip("aioesphomeapi")
    for event in Event:
        assert api.VoiceAssistantEventType(int(event)).name == "VOICE_ASSISTANT_" + event.name
    subscribe = inspect.signature(api.APIClient.subscribe_voice_assistant).parameters
    assert {"handle_start", "handle_stop", "handle_audio", "handle_announcement_finished"} <= set(subscribe)
    connect = inspect.signature(api.APIClient.connect).parameters
    assert {"on_stop", "login", "log_errors"} <= set(connect)
    assert hasattr(api.APIClient, "noise_encryption_set_key") and hasattr(api.APIClient, "send_voice_assistant_event")
    # Hearing on the server: the firmware's own actions are listed and run.
    assert hasattr(api.APIClient, "list_entities_services")
    assert {"service", "data"} <= set(inspect.signature(api.APIClient.execute_service).parameters)
    for name in ("APIConnectionError", "InvalidEncryptionKeyAPIError", "RequiresEncryptionAPIError"):
        assert issubclass(getattr(api.core, name), Exception)
    # The link builds without connecting (so the client still takes these arguments), and
    # maps the library's errors to ours. The client wants a running event loop to be made in.
    async def build() -> EsphomeLink:
        return EsphomeLink(SatelliteConfig(name="kitchen", host="192.0.2.10", encryption_key="A" * 43 + "="))

    link = asyncio.run(build())
    assert link._error(api.core.InvalidEncryptionKeyAPIError("x")).reason == "bad_key"
    assert link._error(api.core.RequiresEncryptionAPIError("x")).reason == "needs_key"
    assert link._error(api.core.SocketAPIError("x")).reason == "unreachable"
    assert link._error(ValueError("x")).reason == "failed"


# ---------------------------------------------------------------------------- speaking on a screen
# docs/ember-satellite.md, "Speaking on a screen": with `speak_on`, the puck only hears, and
# a Hearth screen (the wall, with its Bluetooth speaker) shows the turn and says the answer.

#: What the puck is sent for a run a screen answered.
RELAYED_RUN = ["RUN_START", "STT_START", "STT_VAD_START", "STT_VAD_END", "INTENT_END", "RUN_END"]


def on_the_wall(config: Config, speaker: str = "") -> Config:
    """The test settings plus one puck whose answers the wall says."""
    puck = SatelliteConfig(name="kitchen", host="192.0.2.10", room="kitchen speaker", speak_on="wall", speaker=speaker)
    return replace(config, satellites=(puck,), satellite_audio_port=0, satellite_audio_format="wav")


def test_a_puck_that_speaks_on_the_wall_hands_its_question_to_the_wall(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    puck = FakePuck()
    hub.relay_screens = 1
    brain = FakeBrain(lambda words: reply("The puck should not answer this."))
    stt = ScriptedStt("nothing")

    async def scenario() -> Any:
        async with serving(on_the_wall(config, speaker="Maryann"), puck, brain, stt) as rig:
            await puck.wake()
            run = rig.satellite.current
            await puck.say(A_QUESTION)
            await puck.wait_for(Event.RUN_END, timeout=5)
            await settled(rig.satellite)
            return run

    run = asyncio.run(scenario())
    assert puck.names() == RELAYED_RUN, "the ring thinks until the wall is done, then goes idle"
    assert run.outcome == "answered on screen"
    # The wall was told at the wake word, before anything was said, so it turned its music down.
    assert hub.relay_events == [("wall", "wake")]
    # The recording became one hub turn for the wall, which the bridge's own loop answers.
    ((turn_id, query),) = hub.relayed
    assert query["device"] == "wall" and query["speaker"] == "maryann" and "conversation" not in query
    body = hub.turns[turn_id].body
    assert body["kind"] == "audio" and body["device"] == "wall" and body["wake"] is False
    with wave.open(io.BytesIO(kept_recording(body)), "rb") as heard:
        assert heard.getframerate() == 16000 and 1.4 <= heard.getnframes() / 16000 <= 2.6
    # The puck's side asked nothing and played nothing; it only works the words out ahead of
    # the turn, which finds them ready (the very recording the wall was handed).
    assert brain.asked == [] and puck.fetches == [] and voice.speaks == []
    assert stt.heard == [kept_recording(body)]
    # The conversation is the hub's, so the next question within five minutes continues it.
    assert puck.data(Event.INTENT_END) == {"conversation_id": body["conversation"], "continue_conversation": "0"}


def test_a_question_the_wall_asked_is_answered_into_the_puck(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    puck = FakePuck()
    hub.relay_screens = 1
    hub.relay_auto = {"expects_reply": True}

    async def scenario() -> tuple[bool, bool]:
        async with serving(on_the_wall(config), puck, FakeBrain(lambda words: reply("x")), ScriptedStt()) as rig:
            await puck.wake()
            first = rig.satellite.current
            await puck.say(A_QUESTION)
            # The puck plays a moment of silence, then listens again by itself.
            await puck.wait_for(Event.RUN_START, count=2)
            second = rig.satellite.current
            hub.relay_auto = {"expects_reply": False}
            await puck.say(quiet(0.2) + talking(0.8) + quiet(1.0))
            await puck.wait_for(Event.RUN_END, count=2)
            await settled(rig.satellite)
            return first.follow_up, second.follow_up

    assert asyncio.run(scenario()) == (False, True)
    first_turn, second_turn = [turn_id for turn_id, _query in hub.relayed]
    conversation = hub.turns[first_turn].body["conversation"]
    # The answer to the question is in the same conversation on the hub.
    assert hub.relayed[1][1]["conversation"] == conversation
    assert hub.turns[second_turn].body["conversation"] == conversation
    assert puck.names() == [
        "RUN_START", "STT_START", "STT_VAD_START", "STT_VAD_END", "INTENT_END", "TTS_END", "RUN_END",
    ] + RELAYED_RUN  # fmt: skip
    assert puck.data(Event.INTENT_END, 0) == {"conversation_id": conversation, "continue_conversation": "1"}
    (cue,) = puck.fetches
    assert cue.complete and cue.status == 200, "the silence was fetched and played"
    assert hub.relay_events == [("wall", "wake"), ("wall", "wake")]


def test_a_deploy_does_not_send_the_answer_to_the_puck(hub: FakeHub, voice: FakeVoice, config: Config, monkeypatch: Any) -> None:
    """Hearth restarting (a few 502s) when the name is heard: the wake is tried again and
    the wall still says the answer, instead of the puck's own speaker."""
    import ember_bridge.satellite as satellite_module

    monkeypatch.setattr(satellite_module, "RELAY_HUB_RETRY_EVERY", 0.2)
    puck = FakePuck()
    hub.relay_screens = 1
    hub.relay_down = 3
    brain = FakeBrain(lambda words: reply("The puck should not answer this."))

    async def scenario() -> Any:
        async with serving(on_the_wall(config), puck, brain, ScriptedStt("nothing")) as rig:
            await puck.wake()
            run = rig.satellite.current
            await puck.say(A_QUESTION)
            await puck.wait_for(Event.RUN_END, timeout=8)
            await settled(rig.satellite)
            return run

    run = asyncio.run(scenario())
    assert run.outcome == "answered on screen"
    assert hub.relay_events == [("wall", "wake")] and len(hub.relayed) == 1 and brain.asked == []


def test_without_a_wall_open_the_puck_answers_by_itself(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    puck = FakePuck()
    hub.relay_screens = 0
    brain = FakeBrain(lambda words: reply("It is four o'clock."))

    async def scenario() -> None:
        async with serving(on_the_wall(config), puck, brain, ScriptedStt("what time is it")) as rig:
            await puck.wake()
            await puck.say(A_QUESTION)
            await puck.wait_for(Event.RUN_END)
            await puck.wait_fetched()
            await settled(rig.satellite)

    asyncio.run(scenario())
    assert puck.names() == WHOLE_RUN
    assert hub.relay_events == [("wall", "wake")] and hub.relayed == []
    assert [words for _conversation, words in brain.asked] == ["what time is it"]


def test_nobody_speaking_after_the_name_lets_the_wall_go_back(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    puck = FakePuck()
    hub.relay_screens = 1

    async def scenario() -> None:
        async with serving(on_the_wall(config), puck, FakeBrain(lambda words: reply("x")), ScriptedStt()) as rig:
            await puck.wake()
            await puck.say(quiet(8.5))
            await puck.wait_for(Event.RUN_END, timeout=3)
            await settled(rig.satellite)

    asyncio.run(scenario())
    assert puck.names() == ["RUN_START", "STT_START", "RUN_END"]
    assert hub.relay_events == [("wall", "wake"), ("wall", "idle")] and hub.relayed == []


def test_stopping_the_puck_stops_the_wall(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    puck = FakePuck()
    hub.relay_screens = 1
    hub.relay_auto = None  # the wall is still talking

    async def scenario() -> Any:
        async with serving(on_the_wall(config), puck, FakeBrain(lambda words: reply("x")), ScriptedStt()) as rig:
            await puck.wake()
            run = rig.satellite.current
            await puck.say(A_QUESTION)
            deadline = time.monotonic() + 5
            while not hub.relayed:
                assert time.monotonic() < deadline, "the question never reached the wall"
                await asyncio.sleep(0.01)
            await puck.press_stop()
            await puck.wait_for(Event.RUN_END, timeout=3)
            await settled(rig.satellite)
            deadline = time.monotonic() + 3
            while not hub.relay_stops:
                assert time.monotonic() < deadline, "the wall was never told to stop"
                await asyncio.sleep(0.01)
            return run

    run = asyncio.run(scenario())
    assert run.outcome == "stopped"
    ((turn_id, _query),) = hub.relayed
    assert hub.relay_stops == [turn_id] and hub.turns[turn_id].cancelled
    assert puck.names()[-1] == "RUN_END"


# ---- a puck's recording stays on the home server (2026-12-14) ----


def test_a_relayed_turn_is_answered_from_the_recording_kept_here(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    """Hearth carries only the recording's id; the bridge's turn loop takes the recording back
    off its own shelf, once."""
    stt = FakeStt()
    kept: dict[str, str] = {}

    def keep(bridge: Any) -> None:
        kept["id"] = bridge.recordings.put(b"what is two plus two")

    with BridgeThread(config, before=keep, brain=FakeBrain(), stt=stt) as running:
        turn = hub.add_turn(recording_id=kept["id"], device="wall")
        events = hub.wait_done(turn, 5)
        assert running.bridge is not None and len(running.bridge.recordings) == 0, "taken once, not kept on"
    assert stt.heard == ["what is two plus two"]
    assert events[-1]["type"] == "done"
    assert hub.relay_audio_sent == 0


def test_a_relayed_turn_whose_recording_is_gone_is_not_a_crash(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    """A restart between the hand-over and the turn loses the recording: no words, no error."""
    stt = FakeStt()
    with BridgeThread(config, brain=FakeBrain(), stt=stt):
        turn = hub.add_turn(recording_id="r_" + "0" * 24, device="wall")
        events = hub.wait_done(turn, 5)
    assert stt.heard == [], "nothing to transcribe"
    assert events[-1]["type"] in ("done", "error")


def test_the_shelf_gives_a_recording_back_once_and_forgets_old_ones() -> None:
    from ember_bridge.turn import KEPT_RECORDING_SECONDS, MAX_KEPT_RECORDINGS, RecordingShelf

    shelf = RecordingShelf()
    key = shelf.put(b"one", now=0.0)
    assert key.startswith("r_") and len(key) == 26
    assert shelf.take(key, now=1.0) == b"one"
    assert shelf.take(key, now=1.0) is None, "once"
    old = shelf.put(b"old", now=0.0)
    assert shelf.take(old, now=KEPT_RECORDING_SECONDS + 1) is None, "too old"
    keys = [shelf.put(bytes([i]), now=10.0) for i in range(MAX_KEPT_RECORDINGS + 3)]
    assert len(shelf) == MAX_KEPT_RECORDINGS
    assert shelf.take(keys[0], now=10.0) is None and shelf.take(keys[-1], now=10.0) == bytes([MAX_KEPT_RECORDINGS + 2])
