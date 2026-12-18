"""A puck whose microphone the home server hears (`"hearing": "server"`), against the fake puck.

docs/ember-satellite.md, "Hearing on the server". The puck streams its microphone all the
time; the bridge listens for the name (a fake detector here: `fake_puck.FakeEar` takes a loud
high tone for it), begins the runs itself, and moves the ring with the firmware's
`ember_phase` action. Nothing that would close the puck's microphone may be sent while a
screen is answering.
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import threading
import time
import wave
from contextlib import asynccontextmanager
from dataclasses import replace
from types import SimpleNamespace
from typing import Any, AsyncIterator

import ember_bridge.satellite as satellite_module
from ember_bridge.config import Config, SatelliteConfig
from ember_bridge.govee import GoveeClient
from ember_bridge.hub import HubClient, HubUnavailable
from ember_bridge.log import EmberLogger
from ember_bridge.satellite import (
    PREROLL_SECONDS,
    SURE_NAME_SCORE,
    PHASE_IDLE,
    PHASE_LISTENING,
    PHASE_THINKING,
    PHASE_WAITING,
    Event,
    SatelliteManager,
    ServerHearing,
    StreamRun,
)
from ember_bridge.tools import ToolRegistry
from ember_bridge.tts import VoiceClient
from ember_bridge.turn import Parts
from ember_bridge.usage import UsageLog
from conftest import FakeBrain, KeepingShelf, kept_recording, reply
from fake_hub import FakeHub
from fake_puck import FakeEar, FakeJudge, FakePuck, name, quiet, talking
from fake_voice import FakeVoice
from test_satellite import ScriptedStt, settled
from test_wall import FakeTablet, wall_for

#: Events that close a streaming puck's microphone: none may be sent while a screen answers.
MIC_CLOSERS = {"STT_VAD_END", "STT_END", "RUN_END", "ERROR", "TTS_END", "INTENT_PROGRESS"}
#: Someone says a sentence and stops.
A_QUESTION = talking(1.2) + quiet(1.2)


def streaming(config: Config, speak_on: str = "wall", wake_word: str = "", **changes: Any) -> Config:
    """The test settings plus one puck the server hears."""
    puck = SatelliteConfig(name="living", host="192.0.2.10", room="living room", speak_on=speak_on, hearing="server", wake_word=wake_word)
    return replace(config, satellites=(puck,), satellite_audio_port=0, satellite_audio_format="wav", **changes)


@asynccontextmanager
async def serving(
    config: Config, puck: FakePuck, brain: Any, stt: Any, judge: Any = None, ear: Any = "fake", wall: Any = None, usage: Any = None
) -> AsyncIterator[SimpleNamespace]:
    """The pucks' side of the bridge with a fake detector, running, the puck streaming."""
    log = EmberLogger("ember-test", "error")
    hub = HubClient(config.hub_url, config.bridge_token, log)
    voice = VoiceClient(config.voice_url, config.voice_token_file, config.voice, log)
    govee = GoveeClient("", log)
    registry = ToolRegistry(hub, govee, log, None, wall)
    await registry.refresh()
    parts = Parts(config, hub, stt, brain, voice, registry, log, None, usage=usage, recordings=KeepingShelf())
    hearing = ServerHearing(FakeEar() if ear == "fake" else ear, judge)
    manager = SatelliteManager(parts, link_factory=puck.link, hearing=hearing)
    task = asyncio.create_task(manager.run())
    try:
        await asyncio.wait_for(puck.connected.wait(), 5)
        satellite = manager.satellites[0]
        if satellite.settings.hearing == "server" and hearing.ear is not None and "ember_listen" in puck.action_names:
            await puck.wait_called("ember_listen")
            await until(lambda: satellite.streaming or puck.mic_open)
        yield SimpleNamespace(manager=manager, satellite=satellite, parts=parts, hearing=hearing)
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await voice.aclose()
        await govee.aclose()
        await hub.aclose()


async def until(condition: Any, timeout: float = 5.0, what: str = "it never happened") -> None:
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, what
        await asyncio.sleep(0.01)


async def say_the_name(puck: FakePuck, satellite: Any, before: bytes = b"") -> StreamRun:
    """A quiet room, then the name: returns the run the bridge began on hearing it."""
    was = satellite.current
    await puck.say(quiet(2.5) + before + name() + quiet(0.3), pace=0.002)
    await until(lambda: isinstance(satellite.current, StreamRun) and satellite.current is not was, what="the name was never heard")
    return satellite.current


def seconds_of(body: dict[str, Any]) -> float:
    with wave.open(io.BytesIO(kept_recording(body)), "rb") as heard:
        assert heard.getframerate() == 16000
        return heard.getnframes() / 16000


# ---------------------------------------------------------------------------- the name, heard here


def test_the_server_hears_the_name_and_the_wall_answers(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    puck = FakePuck()
    puck.wake_word_ids["penelope"] = "Penelope"
    hub.relay_screens = 1
    brain = FakeBrain(lambda words: reply("The puck should not answer this."))
    stt = ScriptedStt("nothing")

    async def scenario() -> Any:
        async with serving(streaming(config, wake_word="penelope", follow_up_seconds=0.0), puck, brain, stt) as rig:
            assert rig.satellite.stream_mode and puck.active_wake_words == (), "the puck's own wake word is off"
            run = await say_the_name(puck, rig.satellite)
            await puck.say(A_QUESTION)
            await puck.wait_phase(PHASE_IDLE)
            await settled(rig.satellite)
            assert puck.mic_open, "the puck is still streaming"
            return run

    run = asyncio.run(scenario())
    assert run.cause == "name" and run.outcome == "answered on screen"
    # The ring: waiting for the command, hearing it, thinking until the wall is done, idle.
    assert puck.phases() == [PHASE_WAITING, PHASE_LISTENING, PHASE_THINKING, PHASE_IDLE]
    # The "heard you" sound is the wall's to play (every sound comes from its speaker); the
    # puck's own little speaker stays silent.
    assert puck.called("ember_chime") == 0 and hub.relay_sounds == [True]
    assert hub.relay_one_volume == [False], "no wall volume set up: the wall's music keeps its own"
    # Nothing that closes the microphone went to the puck.
    assert not MIC_CLOSERS & set(puck.names())
    assert hub.relay_events == [("wall", "wake")]
    ((turn_id, query),) = hub.relayed
    assert query["device"] == "wall" and query["heard"] == "named"
    # The recording opens before the name was heard, so the name is in it for speech to text.
    assert 2.8 <= seconds_of(hub.turns[turn_id].body) <= 5.0
    # The puck's side works the words out ahead of the turn (it answers nothing itself).
    assert len(stt.heard) == 1 and brain.asked == [] and puck.fetches == []


def test_what_is_said_after_an_answer_needs_no_name(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    puck = FakePuck()
    hub.relay_screens = 1

    async def scenario() -> tuple[Any, Any]:
        async with serving(streaming(config, follow_up_seconds=4.0), puck, FakeBrain(lambda words: reply("x")), ScriptedStt()) as rig:
            first = await say_the_name(puck, rig.satellite)
            await puck.say(A_QUESTION)
            # The wall says the answer; the puck then listens again by itself.
            await puck.wait_phase(PHASE_WAITING, count=2)
            second = rig.satellite.current
            await puck.say(quiet(0.5) + A_QUESTION)
            await until(lambda: len(hub.relayed) == 2, what="the second question never reached the wall")
            # ... and again after that answer; this time nobody says anything.
            await puck.wait_phase(PHASE_WAITING, count=3)
            await puck.say(quiet(4.5))
            await puck.wait_phase(PHASE_IDLE)
            await settled(rig.satellite)
            return first, second

    first, second = asyncio.run(scenario())
    assert (first.cause, second.cause) == ("name", "follow-up") and second.follow_up
    (first_turn, first_query), (second_turn, second_query) = hub.relayed
    conversation = hub.turns[first_turn].body["conversation"]
    assert first_query["heard"] == "named"
    # The second was said without the name, to nobody's question: it may not be for her.
    assert second_query["heard"] == "open" and second_query["conversation"] == conversation
    assert hub.turns[second_turn].body["conversation"] == conversation
    assert hub.relay_events == [("wall", "wake"), ("wall", "wake"), ("wall", "wake"), ("wall", "idle")]
    assert puck.phases()[-1] == PHASE_IDLE and not MIC_CLOSERS & set(puck.names())
    assert puck.called("ember_chime") == 0 and hub.relay_sounds == [True, False, False], "only the name gets the sound"


def test_the_answer_to_her_question_is_not_marked_as_overheard(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    puck = FakePuck()
    hub.relay_screens = 1
    hub.relay_auto = {"expects_reply": True}

    async def scenario() -> Any:
        # follow_up_seconds 0: she listens again only because she asked something.
        async with serving(streaming(config, follow_up_seconds=0.0), puck, FakeBrain(lambda words: reply("x")), ScriptedStt()) as rig:
            await say_the_name(puck, rig.satellite)
            await puck.say(A_QUESTION)
            await puck.wait_phase(PHASE_WAITING, count=2)
            second = rig.satellite.current
            hub.relay_auto = {"expects_reply": False}
            await puck.say(quiet(0.5) + A_QUESTION)
            await puck.wait_phase(PHASE_IDLE)
            await settled(rig.satellite)
            return second

    second = asyncio.run(scenario())
    assert second.asked and second.heard == ""
    assert "heard" not in hub.relayed[1][1]
    assert hub.relayed[1][1]["conversation"] == hub.turns[hub.relayed[0][0]].body["conversation"]


def test_with_follow_up_off_an_answer_that_asks_nothing_ends_the_listening(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    puck = FakePuck()
    hub.relay_screens = 1

    async def scenario() -> Any:
        async with serving(streaming(config, follow_up_seconds=0.0), puck, FakeBrain(lambda words: reply("x")), ScriptedStt()) as rig:
            run = await say_the_name(puck, rig.satellite)
            await puck.say(A_QUESTION)
            await puck.wait_phase(PHASE_IDLE)
            await settled(rig.satellite)
            await asyncio.sleep(0.8)
            return run, rig.satellite.current

    run, current = asyncio.run(scenario())
    assert run.outcome == "answered on screen" and current is None
    assert puck.phases().count(PHASE_WAITING) == 1


def test_the_name_alone_then_nothing_goes_back_to_idle(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    puck = FakePuck()
    hub.relay_screens = 1

    async def scenario() -> Any:
        async with serving(streaming(config), puck, FakeBrain(lambda words: reply("x")), ScriptedStt()) as rig:
            run = await say_the_name(puck, rig.satellite)
            await puck.say(quiet(8.5))
            await puck.wait_phase(PHASE_IDLE)
            await settled(rig.satellite)
            assert puck.mic_open, "the puck is still streaming"
            return run

    run = asyncio.run(scenario())
    assert run.outcome == "nothing said"
    assert puck.phases() == [PHASE_WAITING, PHASE_IDLE] and hub.relayed == []
    assert hub.relay_events == [("wall", "wake"), ("wall", "idle")]
    assert not MIC_CLOSERS & set(puck.names())


# ---------------------------------------------------------------------------- waiting through a pause


def test_a_pause_is_waited_through_when_the_sentence_is_not_finished(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    puck = FakePuck()
    hub.relay_screens = 1
    # "What's the weather in ..." (not finished), "... Denver" (finished).
    judge = FakeJudge(0.1, 0.1, 0.9)

    async def scenario() -> None:
        async with serving(streaming(config, follow_up_seconds=0.0), puck, FakeBrain(lambda words: reply("x")), ScriptedStt(), judge=judge) as rig:
            await say_the_name(puck, rig.satellite)
            await puck.say(talking(1.0) + quiet(1.2) + talking(1.0) + quiet(1.2), pace=0)
            await puck.wait_phase(PHASE_IDLE)
            await settled(rig.satellite)

    asyncio.run(scenario())
    ((turn_id, _query),) = hub.relayed
    # Both halves are in one recording: the stock 0.7 s rule would have sent the first alone.
    assert seconds_of(hub.turns[turn_id].body) >= 1.6 + 1.0 + 1.2 + 1.0
    assert len(judge.asked) == 3, "asked at 0.5 s and 1.0 s of the first pause, and at 0.5 s of the second"


def test_a_finished_sentence_ends_after_half_a_second_of_quiet(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    puck = FakePuck()
    hub.relay_screens = 1
    judge = FakeJudge(0.95)

    async def scenario() -> None:
        async with serving(streaming(config, follow_up_seconds=0.0), puck, FakeBrain(lambda words: reply("x")), ScriptedStt(), judge=judge) as rig:
            await say_the_name(puck, rig.satellite)
            await puck.say(talking(1.2) + quiet(0.6), pace=0)
            await puck.wait_phase(PHASE_THINKING)
            await puck.wait_phase(PHASE_IDLE)
            await settled(rig.satellite)

    asyncio.run(scenario())
    assert len(hub.relayed) == 1 and len(judge.asked) == 1


def test_without_the_end_of_turn_model_a_second_of_quiet_ends_it(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    puck = FakePuck()
    hub.relay_screens = 1

    async def scenario() -> None:
        async with serving(streaming(config, follow_up_seconds=0.0), puck, FakeBrain(lambda words: reply("x")), ScriptedStt()) as rig:
            await say_the_name(puck, rig.satellite)
            # 0.8 s of quiet in the middle no longer ends it (the stock rule is 0.7 s).
            await puck.say(talking(1.0) + quiet(0.8) + talking(1.0) + quiet(1.2))
            await puck.wait_phase(PHASE_IDLE)
            await settled(rig.satellite)

    asyncio.run(scenario())
    ((turn_id, _query),) = hub.relayed
    assert seconds_of(hub.turns[turn_id].body) >= 1.6 + 1.0 + 0.8 + 1.0


# ---------------------------------------------------------------------------- the button, and interrupting


def test_the_button_while_idle_listens_without_the_name(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    puck = FakePuck()
    hub.relay_screens = 1

    async def scenario() -> Any:
        async with serving(streaming(config, follow_up_seconds=0.0), puck, FakeBrain(lambda words: reply("x")), ScriptedStt()) as rig:
            await puck.say(quiet(1.0))
            # On a puck that streams all the time the button's press arrives as "stop".
            await puck.press_stop()
            await puck.wait_called("ember_listen", count=2, timeout=6)
            await until(lambda: isinstance(rig.satellite.current, StreamRun), what="the button didn't start a run")
            run = rig.satellite.current
            await puck.say(quiet(0.3) + A_QUESTION)
            await puck.wait_phase(PHASE_IDLE)
            await settled(rig.satellite)
            return run

    run = asyncio.run(scenario())
    assert run.cause == "button" and run.outcome == "answered on screen"
    ((_turn_id, query),) = hub.relayed
    assert "heard" not in query
    assert puck.called("ember_chime") == 0


def test_the_button_stops_her_and_the_wall(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    puck = FakePuck()
    hub.relay_screens = 1
    hub.relay_auto = None  # the wall is still talking

    async def scenario() -> Any:
        async with serving(streaming(config), puck, FakeBrain(lambda words: reply("x")), ScriptedStt()) as rig:
            run = await say_the_name(puck, rig.satellite)
            await puck.say(A_QUESTION)
            await until(lambda: bool(hub.relayed), what="the question never reached the wall")
            await puck.press_stop()
            await until(lambda: bool(hub.relay_stops), what="the wall was never told to stop")
            await settled(rig.satellite)
            # The stream is asked for again, and nothing is begun: the press was a stop.
            await puck.wait_called("ember_listen", count=2, timeout=6)
            await asyncio.sleep(0.3)
            return run, rig.satellite.current

    run, current = asyncio.run(scenario())
    assert run.outcome == "stopped" and current is None
    assert hub.relay_stops == [hub.relayed[0][0]]
    assert puck.phases()[-1] == PHASE_IDLE


def test_saying_the_name_while_she_talks_interrupts_her(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    puck = FakePuck()
    hub.relay_screens = 1
    hub.relay_auto = None  # the wall is still talking

    async def scenario() -> tuple[Any, Any]:
        async with serving(streaming(config, follow_up_seconds=0.0), puck, FakeBrain(lambda words: reply("x")), ScriptedStt()) as rig:
            first = await say_the_name(puck, rig.satellite)
            await puck.say(A_QUESTION)
            await until(lambda: bool(hub.relayed), what="the question never reached the wall")
            second = await say_the_name(puck, rig.satellite)
            await until(lambda: bool(hub.relay_stops), what="the wall was never told to stop")
            hub.relay_auto = {"expects_reply": False}
            await puck.say(A_QUESTION)
            await until(lambda: len(hub.relayed) == 2, what="the second question never reached the wall")
            await puck.wait_phase(PHASE_IDLE)
            await settled(rig.satellite)
            return first, second

    first, second = asyncio.run(scenario())
    assert first.outcome == "stopped" and second.outcome == "answered on screen"
    assert hub.relay_stops == [hub.relayed[0][0]]


def test_the_name_said_twice_is_one_run(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    puck = FakePuck()
    hub.relay_screens = 1

    async def scenario() -> tuple[Any, Any, int]:
        async with serving(streaming(config, follow_up_seconds=0.0), puck, FakeBrain(lambda words: reply("x")), ScriptedStt()) as rig:
            first = await say_the_name(puck, rig.satellite)
            # "Penelope ... Penelope, what time is it": the second is part of what is said.
            await puck.say(quiet(2.2) + name() + talking(1.0) + quiet(1.2), pace=0.003)
            await puck.wait_phase(PHASE_IDLE)
            await settled(rig.satellite)
            return first, rig.satellite.current, rig.satellite.runs

    first, current, runs = asyncio.run(scenario())
    assert first.outcome == "answered on screen" and current is None and runs == 1
    assert len(hub.relayed) == 1


# ---------------------------------------------------------------------------- no screen: the puck says it


def test_without_a_screen_the_puck_says_the_answer_then_streams_again(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    puck = FakePuck()
    hub.relay_screens = 0
    brain = FakeBrain(lambda words: reply("It is four o'clock."))
    stt = ScriptedStt("Penelope, what time is it")

    async def scenario() -> Any:
        async with serving(streaming(config), puck, brain, stt) as rig:
            run = await say_the_name(puck, rig.satellite)
            await puck.say(A_QUESTION)
            await puck.wait_for(Event.RUN_END)
            await puck.wait_fetched()
            await settled(rig.satellite)
            # The firmware's own run closed the microphone: it is asked for again.
            await puck.wait_called("ember_listen", count=2, timeout=8)
            await until(lambda: puck.mic_open, what="the stream never came back")
            return run

    run = asyncio.run(scenario())
    assert run.outcome == "answered"
    # The firmware's own run, from the moment no screen took the question.
    assert puck.names() == [
        "RUN_START", "STT_VAD_END", "STT_END", "INTENT_START", "INTENT_PROGRESS", "INTENT_END", "TTS_START", "TTS_END", "RUN_END",
    ]  # fmt: skip
    # The name is in the recording and taken off the words.
    assert [words for _conversation, words in brain.asked] == ["what time is it"]
    assert hub.relay_events == [("wall", "wake")] and hub.relayed == []


def test_a_false_wake_gets_no_answer_from_a_puck_that_answers_itself(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    """The detector heard her name in a TV's talk and no screen is open. Claude is told the
    name is not in the words and passes: nothing is said. (Until 2026-12-15 this path asked
    as if the words were hers, and the puck answered the room aloud.)"""
    puck = FakePuck()
    hub.relay_screens = 0
    brain = FakeBrain(lambda words: reply("PASS"))
    stt = ScriptedStt("we'll be right back after this")

    async def scenario() -> Any:
        async with serving(streaming(config), puck, brain, stt) as rig:
            run = await say_the_name(puck, rig.satellite)
            await puck.say(A_QUESTION)
            await puck.wait_for(Event.ERROR)
            await settled(rig.satellite)
            return run

    run = asyncio.run(scenario())
    assert run.outcome == "passed" and run.unsure
    assert [turn.get("heard") for turn in brain.turns] == ["unsure"]
    # Nothing was made to be played, and the puck was told the quiet way.
    assert puck.fetches == [] and "TTS_END" not in puck.names()
    assert puck.data(Event.ERROR)["code"] == "stt-no-text-recognized"


def test_a_name_that_is_in_the_words_is_answered_as_said_to_her(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    puck = FakePuck()
    hub.relay_screens = 0
    brain = FakeBrain(lambda words: reply("It is four o'clock."))

    async def scenario() -> Any:
        async with serving(streaming(config), puck, brain, ScriptedStt("Penelope, what time is it")) as rig:
            run = await say_the_name(puck, rig.satellite)
            await puck.say(A_QUESTION)
            await puck.wait_for(Event.RUN_END)
            await settled(rig.satellite)
            return run

    run = asyncio.run(scenario())
    assert run.outcome == "answered" and not run.unsure
    assert [turn.get("heard") for turn in brain.turns] == [None]


def test_a_tv_that_never_stops_is_not_a_follow_up(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    puck = FakePuck()
    hub.relay_screens = 1

    async def scenario() -> Any:
        async with serving(streaming(config, follow_up_seconds=4.0), puck, FakeBrain(lambda words: reply("x")), ScriptedStt()) as rig:
            await say_the_name(puck, rig.satellite)
            await puck.say(A_QUESTION)
            await puck.wait_phase(PHASE_WAITING, count=2)
            second = rig.satellite.current
            # Sound that just goes on (as loud as the person was), far past any follow-up.
            await puck.say(quiet(0.3) + talking(10.0))
            await puck.wait_phase(PHASE_IDLE)
            await settled(rig.satellite)
            assert puck.mic_open
            return second

    second = asyncio.run(scenario())
    assert second.cause == "follow-up" and second.outcome == "nothing said"
    assert 7.5 <= second.endpointer.seconds <= 8.5, "given up on after eight seconds"
    # Only the named question reached the wall: the run-on was never transcribed or sent.
    assert len(hub.relayed) == 1
    assert hub.relay_events == [("wall", "wake"), ("wall", "wake"), ("wall", "idle")]


def test_a_long_answer_to_her_question_is_heard_to_the_end(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    # 2026-12-13: two descriptions of a problem, given after she asked for one, were cut off
    # at the 15 seconds a command gets.
    puck = FakePuck()
    hub.relay_screens = 1
    hub.relay_auto = {"expects_reply": True}

    async def scenario() -> Any:
        async with serving(streaming(config, follow_up_seconds=0.0), puck, FakeBrain(lambda words: reply("x")), ScriptedStt()) as rig:
            await say_the_name(puck, rig.satellite)
            await puck.say(A_QUESTION)
            await puck.wait_phase(PHASE_WAITING, count=2)
            second = rig.satellite.current
            hub.relay_auto = {"expects_reply": False}
            await puck.say(quiet(0.3) + talking(18.0) + quiet(1.8))
            await puck.wait_phase(PHASE_IDLE)
            await settled(rig.satellite)
            return second

    second = asyncio.run(scenario())
    assert second.asked and second.outcome == "answered on screen"
    assert seconds_of(hub.turns[hub.relayed[1][0]].body) >= 18.0, "the whole answer, not its first 15 seconds"


def test_sound_much_quieter_than_the_person_is_not_a_follow_up(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    puck = FakePuck()
    hub.relay_screens = 1

    async def scenario() -> Any:
        async with serving(streaming(config, follow_up_seconds=3.0), puck, FakeBrain(lambda words: reply("x")), ScriptedStt()) as rig:
            await say_the_name(puck, rig.satellite)
            await puck.say(A_QUESTION)
            await puck.wait_phase(PHASE_WAITING, count=2)
            second = rig.satellite.current
            # A TV across the room, a sixth as loud as the person who asked.
            await puck.say(talking(4.0, level=1500))
            await puck.wait_phase(PHASE_IDLE)
            await settled(rig.satellite)
            return second

    second = asyncio.run(scenario())
    assert second.cause == "follow-up" and second.outcome == "nothing said"
    assert second.endpointer.seconds <= 3.5 and len(hub.relayed) == 1


def test_she_stops_listening_after_words_that_were_not_for_her(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    puck = FakePuck()
    hub.relay_screens = 1

    async def scenario() -> Any:
        async with serving(streaming(config, follow_up_seconds=4.0), puck, FakeBrain(lambda words: reply("x")), ScriptedStt()) as rig:
            await say_the_name(puck, rig.satellite)
            await puck.say(A_QUESTION)
            await puck.wait_phase(PHASE_WAITING, count=2)
            second = rig.satellite.current
            # The bridge's turn loop will pass on whatever the wall is handed next.
            hub.on_relayed = rig.parts.passed.add
            await puck.say(quiet(0.5) + A_QUESTION)
            await puck.wait_phase(PHASE_IDLE)
            await settled(rig.satellite)
            return second, rig.parts.passed

    second, passed = asyncio.run(scenario())
    assert second.outcome == "not for her" and passed == set()
    assert puck.phases().count(PHASE_WAITING) == 2, "no third listening"


def test_only_so_many_follow_ups_without_the_name(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    puck = FakePuck()
    hub.relay_screens = 1

    async def scenario() -> list[str]:
        async with serving(streaming(config, follow_up_seconds=4.0), puck, FakeBrain(lambda words: reply("x")), ScriptedStt()) as rig:
            await say_the_name(puck, rig.satellite)
            await puck.say(A_QUESTION)
            outcomes = []
            for count in (2, 3):
                await puck.wait_phase(PHASE_WAITING, count=count)
                run = rig.satellite.current
                await puck.say(quiet(0.5) + A_QUESTION)
                await until(lambda: len(hub.relayed) == count, what="the follow-up never reached the wall")
                await until(lambda: bool(run.outcome), what="the follow-up never ended")
                outcomes.append(run.outcome)
            await puck.wait_phase(PHASE_IDLE)
            await settled(rig.satellite)
            return outcomes

    outcomes = asyncio.run(scenario())
    # Two follow-ups without the name are listened for; after the second she waits for her name.
    assert outcomes == ["answered on screen, listening", "answered on screen"]
    assert puck.phases().count(PHASE_WAITING) == 3


def test_overheard_words_get_no_answer_from_the_puck_either(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    puck = FakePuck()
    hub.relay_screens = 1
    brain = FakeBrain(lambda words: reply("PASS"))
    # The first is the question the wall answered (its words are worked out ahead of the turn).
    stt = ScriptedStt("what's the weather", "did you finish your homework")

    async def scenario() -> Any:
        async with serving(streaming(config, follow_up_seconds=4.0), puck, brain, stt) as rig:
            await say_the_name(puck, rig.satellite)
            await puck.say(A_QUESTION)
            await puck.wait_phase(PHASE_WAITING, count=2)
            second = rig.satellite.current
            # The wall has gone (closed, asleep) by the time people talk among themselves.
            hub.relay_screens = 0
            await puck.say(quiet(0.5) + A_QUESTION)
            await puck.wait_for(Event.ERROR)
            await settled(rig.satellite)
            return second

    second = asyncio.run(scenario())
    assert second.cause == "follow-up" and second.outcome == "passed"
    assert [words for _conversation, words in brain.asked] == ["did you finish your homework"]
    # Nothing was made to be played, and the puck was told the quiet way.
    assert puck.fetches == [] and "TTS_END" not in puck.names()
    assert puck.data(Event.ERROR)["code"] == "stt-no-text-recognized"


# ---------------------------------------------------------------------------- when it can't, and housekeeping


def test_stock_firmware_is_served_the_stock_way(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    puck = FakePuck()
    puck.wake_word_ids["penelope"] = "Penelope"
    puck.action_names = set()  # the stock firmware has no ember_* actions
    hub.relay_screens = 1

    async def scenario() -> bool:
        async with serving(streaming(config, wake_word="penelope"), puck, FakeBrain(lambda words: reply("x")), ScriptedStt()) as rig:
            assert not rig.satellite.stream_mode
            await puck.wake()
            await puck.say(quiet(0.3) + A_QUESTION)
            await puck.wait_for(Event.RUN_END)
            await settled(rig.satellite)
            return rig.satellite.stream_mode

    assert asyncio.run(scenario()) is False
    assert puck.active_wake_words == ("penelope",) and puck.calls == []
    assert puck.names() == ["RUN_START", "STT_START", "STT_VAD_START", "STT_VAD_END", "INTENT_END", "RUN_END"]
    assert "heard" not in hub.relayed[0][1]


def test_without_the_detector_the_puck_keeps_its_own_wake_word(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    puck = FakePuck()
    puck.wake_word_ids["penelope"] = "Penelope"

    async def scenario() -> bool:
        async with serving(streaming(config, wake_word="penelope"), puck, FakeBrain(lambda words: reply("x")), ScriptedStt(), ear=None) as rig:
            return rig.satellite.stream_mode

    assert asyncio.run(scenario()) is False
    assert puck.active_wake_words == ("penelope",) and puck.calls == []


def test_voice_training_hush_ignores_the_name(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    puck = FakePuck()
    hub.relay_screens = 1

    async def scenario() -> tuple[Any, int]:
        async with serving(streaming(config), puck, FakeBrain(lambda words: reply("x")), ScriptedStt()) as rig:
            rig.manager.hush(30)
            await puck.say(quiet(2.5) + name() + quiet(0.5))
            await until(lambda: rig.hearing.ear.looks >= 1, what="the detector never looked")
            await asyncio.sleep(0.3)
            # The puck's wake word list was touched once (switched off at connect), not by the hush.
            assert puck.listen_calls == [()]
            return rig.satellite.current, rig.satellite.runs

    current, runs = asyncio.run(scenario())
    assert current is None and runs == 0 and hub.relay_events == []


def test_stopping_the_bridge_gives_the_puck_its_wake_word_back(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    puck = FakePuck()
    puck.wake_word_ids["penelope"] = "Penelope"

    async def scenario() -> None:
        async with serving(streaming(config, wake_word="penelope"), puck, FakeBrain(lambda words: reply("x")), ScriptedStt()):
            assert puck.active_wake_words == ()

    asyncio.run(scenario())
    assert puck.active_wake_words == ("penelope",) and puck.called("ember_hush") == 1


def test_a_stream_that_stops_is_asked_for_again(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    puck = FakePuck()

    async def scenario() -> None:
        async with serving(streaming(config), puck, FakeBrain(lambda words: reply("x")), ScriptedStt()) as rig:
            await puck.say(quiet(0.5))
            puck.mic_open = False  # the firmware restarted its voice assistant, say
            await puck.wait_called("ember_listen", count=2, timeout=8)
            await until(lambda: puck.mic_open, what="the stream never came back")
            assert rig.satellite.current is None

    asyncio.run(scenario())


# ---------------------------------------------------------------------------- the first evening's faults
# 2026-12-13, from the family's own use: a command said in one breath with the name was lost,
# a command over loud music was taken for the room, the music stayed down after "play ...",
# and the dial only turned the puck's own speaker.


def music(seconds: float, level: int = 7000) -> bytes:
    """Microphone audio of a song playing: steady and loud, a tone `FakeEar` doesn't take for the name."""
    return talking(seconds, level)


def test_a_command_said_in_one_breath_with_the_name_is_caught(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    puck = FakePuck()
    hub.relay_screens = 1
    # What speech to text makes of the recording so far, each time it is asked.
    stt = ScriptedStt("Penelope, pause.")

    async def scenario() -> Any:
        async with serving(streaming(config, follow_up_seconds=0), puck, FakeBrain(lambda words: reply("x")), stt) as rig:
            run = await say_the_name(puck, rig.satellite)
            # "Pause" was said with the name, before the listening began: nothing more comes.
            await puck.say(quiet(3.0), pace=0.001)
            await puck.wait_phase(PHASE_IDLE)
            await settled(rig.satellite)
            return run

    run = asyncio.run(scenario())
    assert run.outcome == "answered on screen" and "early_words" in run.marks
    assert len(hub.relayed) == 1, "the command reached the wall instead of eight seconds of waiting"
    (turn_id, query) = hub.relayed[0]
    assert query["heard"] == "named" and seconds_of(hub.turns[turn_id].body) < 3.0


def test_only_the_name_so_far_keeps_listening(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    puck = FakePuck()
    hub.relay_screens = 1
    # Both looks hear only the name; "play" alone waits for the later look, by when they are talking.
    stt = ScriptedStt("Penelope.", "Penelope, play")

    async def scenario() -> Any:
        async with serving(streaming(config, follow_up_seconds=0), puck, FakeBrain(lambda words: reply("x")), stt) as rig:
            run = await say_the_name(puck, rig.satellite)
            await puck.say(quiet(1.0) + A_QUESTION, pace=0.001)
            await puck.wait_phase(PHASE_IDLE)
            await settled(rig.satellite)
            return run

    run = asyncio.run(scenario())
    assert run.outcome == "answered on screen" and "early_words" not in run.marks
    (turn_id, _query) = hub.relayed[0]
    assert seconds_of(hub.turns[turn_id].body) > 3.0, "the whole question, not a piece of it"


def test_a_question_said_fast_is_taken_when_it_sounds_finished(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    hub.relay_screens = 1

    async def heard(stt: Any, judge: Any) -> Any:
        puck = FakePuck()
        async with serving(streaming(config, follow_up_seconds=0), puck, FakeBrain(lambda words: reply("x")), stt, judge=judge) as rig:
            run = await say_the_name(puck, rig.satellite)
            # Paced, as a real puck sends it: the looks are worked out between the pieces.
            await puck.say(quiet(3.0), pace=0.001)
            await puck.wait_phase(PHASE_IDLE)
            await settled(rig.satellite)
            # How much was recorded when the run ended, counted from the start of the listening.
            return run, seconds_of(hub.turns[hub.relayed[-1][0]].body) - PREROLL_SECONDS

    # The end-of-turn model says the sentence is whole: taken at the first look.
    sure, after = asyncio.run(heard(ScriptedStt("Penelope, what's the weather?"), FakeJudge(0.9)))
    assert "early_words" in sure.marks and 0.6 <= after < 1.2
    # It says "not finished" ("Penelope, what's the..."): left until two seconds of quiet.
    unsure, after = asyncio.run(heard(ScriptedStt("Penelope, what's the", "Penelope, what's the"), FakeJudge(0.1)))
    assert "early_words" in unsure.marks and 1.9 <= after < 2.6


class GrowingStt:
    """Quick speech to text that writes what a recording of each length would hold: the first
    half of a sentence for a short one, the whole of it for a longer one."""

    fast = True

    def __init__(self, half: str, whole: str, whole_from: float) -> None:
        self.half, self.whole, self.whole_from = half, whole, whole_from
        self.heard: list[float] = []

    async def transcribe(self, data: bytes) -> str:
        with wave.open(io.BytesIO(data), "rb") as heard:
            seconds = heard.getnframes() / heard.getframerate()
        self.heard.append(seconds)
        return self.whole if seconds >= self.whole_from else self.half


def test_a_sentence_that_stops_mid_way_is_waited_for(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    # 2026-12-13: "On the settings page, when you swipe left or right," ended a run: the
    # end-of-turn model called the pause the end (Mitchell, 2026-12-14: "you just instantly
    # cut me off"). The words say otherwise, so the listening waits.
    puck = FakePuck()
    hub.relay_screens = 1
    judge = FakeJudge(0.95)
    stt = GrowingStt(
        "On the settings page, when you swipe left or right,",
        "On the settings page, when you swipe left or right, sometimes it doesn't work.",
        whole_from=PREROLL_SECONDS + 3.0,
    )

    async def scenario() -> Any:
        async with serving(streaming(config, follow_up_seconds=0.0), puck, FakeBrain(lambda words: reply("x")), stt, judge=judge) as rig:
            run = await say_the_name(puck, rig.satellite)
            await puck.say(talking(1.0) + quiet(1.4) + talking(1.0) + quiet(1.2), pace=0.001)
            await puck.wait_phase(PHASE_IDLE)
            await settled(rig.satellite)
            return run

    run = asyncio.run(scenario())
    assert "words_unfinished" in run.marks and "judged_finished" in run.marks
    ((turn_id, _query),) = hub.relayed
    # One recording with both halves; the stock rule, or the model alone, sent the first.
    assert seconds_of(hub.turns[turn_id].body) >= PREROLL_SECONDS + 1.0 + 1.4 + 1.0


def test_a_finished_sentence_still_ends_at_the_first_look_with_quick_words(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    puck = FakePuck()
    hub.relay_screens = 1
    judge = FakeJudge(0.95)
    stt = GrowingStt("Turn on the kitchen light.", "Turn on the kitchen light.", whole_from=0)

    async def scenario() -> Any:
        async with serving(streaming(config, follow_up_seconds=0.0), puck, FakeBrain(lambda words: reply("x")), stt, judge=judge) as rig:
            run = await say_the_name(puck, rig.satellite)
            await puck.say(talking(1.2) + quiet(1.5), pace=0.001)
            await puck.wait_phase(PHASE_IDLE)
            await settled(rig.satellite)
            return run

    run = asyncio.run(scenario())
    assert "judged_finished" in run.marks and "words_unfinished" not in run.marks
    assert len(judge.asked) == 1, "ended at half a second of quiet"
    ((turn_id, _query),) = hub.relayed
    # The recording ends where its words were worked out, so the turn reuses them.
    assert seconds_of(hub.turns[turn_id].body) == stt.heard[-1]


def test_a_command_over_loud_music_is_heard_once_the_wall_turns_it_down(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    puck = FakePuck()
    hub.relay_screens = 1

    async def scenario() -> Any:
        async with serving(streaming(config, follow_up_seconds=0), puck, FakeBrain(lambda words: reply("x")), ScriptedStt()) as rig:
            was = rig.satellite.current
            # A song at full volume, and the name said over it.
            await puck.say(music(3.0) + name() + music(0.3), pace=0.002)
            await until(lambda: isinstance(rig.satellite.current, StreamRun) and rig.satellite.current is not was, what="the name was never heard")
            run = rig.satellite.current
            # The wall turns the song down to a tenth; the command is said at a speaking level,
            # well under the song's level of a moment ago.
            await puck.say(music(0.6) + music(0.5, 700) + talking(1.2, 3000) + music(1.4, 700))
            await puck.wait_phase(PHASE_IDLE)
            await settled(rig.satellite)
            return run

    run = asyncio.run(scenario())
    assert run.outcome == "answered on screen", "it used to be 'nothing said': the voice was under a quarter of the song"
    assert len(hub.relayed) == 1


def test_after_music_without_a_word_she_does_not_listen_on(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    puck = FakePuck()
    hub.relay_screens = 1

    async def scenario() -> Any:
        async with serving(streaming(config, follow_up_seconds=4.0), puck, FakeBrain(lambda words: reply("x")), ScriptedStt()) as rig:
            # The bridge's turn loop starts the music and says nothing (`Parts.acted`).
            hub.on_relayed = rig.parts.acted.add
            run = await say_the_name(puck, rig.satellite)
            await puck.say(A_QUESTION)
            await puck.wait_phase(PHASE_IDLE)
            await settled(rig.satellite)
            return run, rig.parts.acted

    run, acted = asyncio.run(scenario())
    assert run.outcome == "done on screen" and acted == set()
    assert puck.phases().count(PHASE_WAITING) == 1, "no listening after it: that would hold the music down"
    assert hub.relay_events == [("wall", "wake")]


def test_the_dial_turns_the_walls_volume(hub: FakeHub, voice: FakeVoice, config: Config, tmp_path: Any) -> None:
    puck = FakePuck()
    hub.relay_screens = 1
    tablet = FakeTablet(46)

    async def scenario() -> tuple[list[float], int, float]:
        wall = wall_for(tablet, tmp_path)
        async with serving(streaming(config), puck, FakeBrain(lambda words: reply("x")), ScriptedStt(), wall=wall) as rig:
            # On connecting, the puck's own number is set to the wall's level (46 %).
            await until(lambda: puck.volume_sets == [0.46], what="the puck was never told the wall's level")
            # Three clicks up: the wall goes up by as much, in its own steps.
            puck.turn_dial(3)
            await until(lambda: tablet.level == 60, what="the wall never got louder")
            # A voice command changes the wall: the puck's number follows.
            await rig.parts.registry.wall.set(20)
            await until(lambda: puck.volume == 0.2, what="the puck's number didn't follow the wall")
            # All the way down.
            puck.turn_dial(-4)
            await until(lambda: tablet.level == 0, what="the wall never went quiet")
            await wall.aclose()
            return list(puck.volume_sets), tablet.level, puck.volume

    sets, level, volume = asyncio.run(scenario())
    assert sets[0] == 0.46 and 0.2 in sets and level == 0
    assert all(q["stream"] == "3" for q in tablet.requests if q["cmd"] == "setAudioVolume")


def test_a_puck_that_answers_itself_keeps_its_own_dial(hub: FakeHub, voice: FakeVoice, config: Config, tmp_path: Any) -> None:
    puck = FakePuck()
    tablet = FakeTablet(46)

    async def scenario() -> None:
        wall = wall_for(tablet, tmp_path)
        async with serving(streaming(config, speak_on=""), puck, FakeBrain(lambda words: reply("x")), ScriptedStt(), wall=wall):
            puck.turn_dial(3)
            await asyncio.sleep(0.2)
        await wall.aclose()

    asyncio.run(scenario())
    assert puck.volume_sets == [] and tablet.level == 46 and tablet.requests == []


def test_runs_that_came_to_nothing_are_kept_with_their_recording(hub: FakeHub, voice: FakeVoice, config: Config, tmp_path: Any) -> None:
    puck = FakePuck()
    hub.relay_screens = 1
    usage = UsageLog(str(tmp_path / "usage"), 30, EmberLogger("ember-test", "error"))

    async def scenario() -> None:
        async with serving(streaming(config), puck, FakeBrain(lambda words: reply("x")), ScriptedStt(), usage=usage) as rig:
            await say_the_name(puck, rig.satellite)
            await puck.say(quiet(8.5))
            await puck.wait_phase(PHASE_IDLE)
            await settled(rig.satellite)
            await say_the_name(puck, rig.satellite)
            await puck.say(A_QUESTION)
            await puck.wait_phase(PHASE_IDLE, count=2)
            await settled(rig.satellite)

    config = replace(config, follow_up_seconds=0)
    asyncio.run(scenario())
    (day,) = list((tmp_path / "usage").iterdir())
    lost, answered = [json.loads(line) for line in (day / "log.jsonl").read_text().splitlines()]
    assert lost["kind"] == "run" and lost["cause"] == "name" and lost["outcome"] == "nothing said" and lost["name_score"] > 0
    assert (day / lost["audio"]).read_bytes()[:4] == b"RIFF", "what was heard when nothing came of it"
    # A run that became a turn leaves the recording to the turn's own line.
    assert answered["outcome"] == "answered on screen" and answered["turn"] == hub.relayed[0][0] and "audio" not in answered


class QuickStt(ScriptedStt):
    """Speech to text on the graphics card: quick enough to check a weak name against its words."""

    fast = True


class WeakEar(FakeEar):
    """A detector that is only fairly sure of every name it hears."""

    def _score(self, windows: list[bytes]) -> list[float]:
        return [SURE_NAME_SCORE - 0.5 if score > 0 else score for score in super()._score(windows)]


def test_a_weak_name_needs_her_name_in_the_words(hub: FakeHub, voice: FakeVoice, config: Config, tmp_path: Any) -> None:
    puck = FakePuck()
    hub.relay_screens = 1
    usage = UsageLog(str(tmp_path / "usage"), 30, EmberLogger("ember-test", "error"))
    # A TV: something the detector half took for her name, then her name said by one of the family.
    stt = QuickStt("we'll be right back after this", "Penelope.")

    async def scenario() -> tuple[Any, Any]:
        async with serving(streaming(config, follow_up_seconds=0), puck, FakeBrain(lambda words: reply("x")), stt, usage=usage, ear=WeakEar()) as rig:
            await puck.say(quiet(2.5) + name() + quiet(0.3), pace=0.002)
            await until(lambda: len(stt.heard) == 1, what="the weak name was never checked")
            await asyncio.sleep(0.05)
            ignored = rig.satellite.current
            run = await say_the_name(puck, rig.satellite)
            await puck.say(A_QUESTION)
            await puck.wait_phase(PHASE_IDLE)
            await settled(rig.satellite)
            return ignored, run

    ignored, run = asyncio.run(scenario())
    assert ignored is None, "no run, no ring, no wall for the TV"
    assert run.outcome == "answered on screen" and hub.relay_sounds == [True]
    (day,) = list((tmp_path / "usage").iterdir())
    first = json.loads((day / "log.jsonl").read_text().splitlines()[0])
    assert first["outcome"] == "not her name" and first["name_words"] == "we'll be right back after this"
    assert (day / first["audio"]).read_bytes()[:4] == b"RIFF", "kept, so a wrongly refused name can be found"


def test_the_wall_is_told_its_volume_is_the_rooms_one_knob(hub: FakeHub, voice: FakeVoice, config: Config, tmp_path: Any) -> None:
    puck = FakePuck()
    hub.relay_screens = 1
    tablet = FakeTablet(46)

    async def scenario() -> None:
        wall = wall_for(tablet, tmp_path)
        async with serving(streaming(config, follow_up_seconds=0), puck, FakeBrain(lambda words: reply("x")), ScriptedStt("Penelope, what's for dinner"), wall=wall) as rig:
            await say_the_name(puck, rig.satellite)
            await puck.say(A_QUESTION)
            await puck.wait_phase(PHASE_IDLE)
            await settled(rig.satellite)
        await wall.aclose()

    asyncio.run(scenario())
    assert hub.relay_one_volume == [True], "the wall's music player keeps to its usual level"


def test_the_heard_you_sound_is_only_for_a_name_that_is_in_the_words(hub: FakeHub, voice: FakeVoice, config: Config, tmp_path: Any) -> None:
    """A name the detector is sure of begins the run at once. The wall plays its sound for it
    only when her name is in the words: a TV scored 4.23 with "What else? She loves you"."""
    hub.relay_screens = 1
    usage = UsageLog(str(tmp_path / "usage"), 30, EmberLogger("ember-test", "error"))

    async def scenario(*script: str) -> tuple[Any, list[bool]]:
        puck = FakePuck()
        hub.relay_sounds.clear()
        async with serving(streaming(config, follow_up_seconds=0), puck, FakeBrain(lambda words: reply("x")), QuickStt(*script), usage=usage) as rig:
            run = await say_the_name(puck, rig.satellite)
            await until(lambda: len(hub.relay_sounds) == 1, what="the wall was never woken")
            await puck.say(quiet(8.5))
            await puck.wait_phase(PHASE_IDLE)
            await settled(rig.satellite)
            return run, list(hub.relay_sounds)

    tv, sounds = asyncio.run(scenario("What else? She loves you."))
    assert sounds == [False] and tv.name_confirmed is False, "she listens, but the room's speaker stays quiet"
    family, sounds = asyncio.run(scenario("Penelope."))
    assert sounds == [True] and family.name_confirmed is True
    (day,) = list((tmp_path / "usage").iterdir())
    kept = [json.loads(line) for line in (day / "log.jsonl").read_text().splitlines()]
    assert [line["name_in_words"] for line in kept] == [False, True]


def test_a_weak_name_whose_words_could_not_be_made_out_still_begins_quietly(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    """2026-12-17 19:48: "Penelope, add marshmallows to my shopping list" over the music. The
    detector half heard her name, the last two seconds came back as no words at all, and the
    run was refused as "not her name". Nothing made out is not a no: the run begins, without
    the sound (her name isn't in any words yet)."""
    hub.relay_screens = 1

    async def scenario() -> tuple[Any, list[bool]]:
        puck = FakePuck()
        hub.relay_sounds.clear()
        stt = QuickStt("", "add marshmallows to my shopping list")
        async with serving(streaming(config, follow_up_seconds=0), puck, FakeBrain(lambda words: reply("x")), stt, ear=WeakEar()) as rig:
            run = await say_the_name(puck, rig.satellite)
            await until(lambda: len(hub.relay_sounds) == 1, what="the wall was never woken")
            await puck.say(quiet(8.5))
            await puck.wait_phase(PHASE_IDLE)
            await settled(rig.satellite)
            return run, list(hub.relay_sounds)

    run, sounds = asyncio.run(scenario())
    assert run is not None and sounds == [False]


def test_a_words_check_too_slow_for_the_sound_leaves_it_out(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    """Mitchell, 2026-12-18: the sound "is a bit distracting when we're not actually trying to
    talk to it". A sure name whose words aren't back in time used to get the sound anyway."""
    hub.relay_screens = 1

    class SlowFirst(QuickStt):
        async def transcribe(self, data: bytes) -> str:
            if not self.heard:
                await asyncio.sleep(1.0)
            return await super().transcribe(data)

    async def scenario() -> tuple[Any, list[bool]]:
        puck = FakePuck()
        hub.relay_sounds.clear()
        async with serving(streaming(config, follow_up_seconds=0), puck, FakeBrain(lambda words: reply("x")), SlowFirst("Penelope.")) as rig:
            run = await say_the_name(puck, rig.satellite)
            await until(lambda: len(hub.relay_sounds) == 1, what="the wall was never woken")
            await puck.say(quiet(8.5))
            await puck.wait_phase(PHASE_IDLE)
            await settled(rig.satellite)
            return run, list(hub.relay_sounds)

    run, sounds = asyncio.run(scenario())
    assert sounds == [False], "the ring lights; the room hears nothing until she answers"


# ---------------------------------------------------------------------------- the review of 2026-12-13
# Faults found by reading the code, none of them seen on the real puck. Each of these tests
# failed before its fix, except "a Hearth that stays away", which guards the fix before it.


def test_the_button_during_a_slow_wake_ends_the_run(hub: FakeHub, voice: FakeVoice, config: Config, monkeypatch: Any) -> None:
    """Hearth is restarting when the name is heard, and the wake is still being tried when the
    button is pressed. The wait for the wake used to swallow the stop: the run carried on,
    took "no screen" for its answer and asked Claude for something the person had stopped."""
    monkeypatch.setattr(satellite_module, "RELAY_HUB_RETRY_EVERY", 0.1)
    puck = FakePuck()
    hub.relay_screens = 1
    hub.relay_down = 100_000  # for as long as this test runs
    brain = FakeBrain(lambda words: reply("Nobody is listening to this."))
    stt = ScriptedStt("Penelope, what time is it", "Penelope, what time is it")

    async def scenario() -> Any:
        async with serving(streaming(config), puck, brain, stt) as rig:
            run = await say_the_name(puck, rig.satellite)
            await puck.say(A_QUESTION)
            await until(lambda: "speech_end" in run.marks, what="the question never ended")
            await asyncio.sleep(0.2)  # the run is waiting for the wake to get through
            await puck.press_stop()
            await settled(rig.satellite)
            await asyncio.sleep(0.5)
            return run

    run = asyncio.run(scenario())
    assert run.outcome == "stopped"
    assert brain.asked == [] and "RUN_START" not in puck.names(), "a stopped run went on to answer"


def test_a_deploy_while_the_question_is_said_still_reaches_the_wall(hub: FakeHub, voice: FakeVoice, config: Config, monkeypatch: Any) -> None:
    """Hearth restarts after the wake got through. The hand-over's first tries get the host's
    502; when Hearth answers again the wall's page has not reconnected yet ("no screen").
    That is waited out as the wake waits it out, and the puck's own speaker stays out of it."""
    monkeypatch.setattr(satellite_module, "RELAY_HUB_RETRY_EVERY", 0.1)
    puck = FakePuck()
    hub.relay_screens = 1
    brain = FakeBrain(lambda words: reply("The puck should not answer this."))
    stt = ScriptedStt("Penelope, what time is it", "Penelope, what time is it")

    async def scenario() -> Any:
        async with serving(streaming(config, follow_up_seconds=0), puck, brain, stt) as rig:
            run = await say_the_name(puck, rig.satellite)
            await until(lambda: hub.relay_events == [("wall", "wake")], what="the wall was never woken")
            hub.relay_down, hub.relay_screens = 2, 0
            await puck.say(A_QUESTION)
            await until(lambda: hub.relay_down == 0, what="the hand-over was never tried")
            await asyncio.sleep(0.25)  # Hearth is back; the wall's page is still reconnecting
            hub.relay_screens = 1
            await puck.wait_phase(PHASE_IDLE)
            await settled(rig.satellite)
            return run

    run = asyncio.run(scenario())
    assert run.outcome == "answered on screen"
    assert len(hub.relayed) == 1 and brain.asked == [] and puck.fetches == []
    assert ("wall", "idle") not in hub.relay_events


def test_a_hand_over_whose_answer_was_lost_is_not_made_again(hub: FakeHub, voice: FakeVoice, config: Config, monkeypatch: Any) -> None:
    """Hearth took the question, and its answer to the hand-over was lost on the way back (a
    read timeout). Handed over again, every second, it became a second turn and a third:
    answered that many times, its tools run that many times. Only a try that never reached
    Hearth is made again; after this one the puck answers by itself, as after any failure."""
    monkeypatch.setattr(satellite_module, "RELAY_HUB_RETRY_EVERY", 0.1)
    monkeypatch.setattr(satellite_module, "RELAY_HUB_RETRY_SECONDS", 1.0)
    puck = FakePuck()
    hub.relay_screens = 1
    brain = FakeBrain(lambda words: reply("Milk is on the list."))
    stt = ScriptedStt("Penelope, add milk to the list", "Penelope, add milk to the list")

    async def scenario() -> Any:
        async with serving(streaming(config, follow_up_seconds=0), puck, brain, stt) as rig:
            real = rig.parts.hub.relay_turn

            async def answer_lost(*args: Any, **kwargs: Any) -> Any:
                await real(*args, **kwargs)
                raise HubUnavailable("ReadTimeout")  # sent, so it may have got there: `reached`

            rig.parts.hub.relay_turn = answer_lost
            run = await say_the_name(puck, rig.satellite)
            await puck.say(A_QUESTION)
            await puck.wait_for(Event.RUN_END)
            await puck.wait_fetched()
            await settled(rig.satellite)
            return run

    run = asyncio.run(scenario())
    assert len(hub.relayed) == 1, "handed over once"
    assert run.outcome == "answered" and len(brain.asked) == 1


def test_a_hand_over_that_never_got_there_is_made_again(hub: FakeHub, voice: FakeVoice, config: Config, monkeypatch: Any) -> None:
    """The other half, which has to keep working: Hearth restarting (no connection, the
    host's own 502) never had the question, and is asked again until it is back."""
    monkeypatch.setattr(satellite_module, "RELAY_HUB_RETRY_EVERY", 0.1)
    puck = FakePuck()
    hub.relay_screens = 1
    brain = FakeBrain(lambda words: reply("x"))
    tries: list[int] = []

    async def scenario() -> Any:
        async with serving(streaming(config, follow_up_seconds=0), puck, brain, ScriptedStt()) as rig:
            real = rig.parts.hub.relay_turn

            async def restarting(*args: Any, **kwargs: Any) -> Any:
                tries.append(1)
                if len(tries) < 3:
                    raise HubUnavailable("HTTP 502", reached=False)
                return await real(*args, **kwargs)

            rig.parts.hub.relay_turn = restarting
            run = await say_the_name(puck, rig.satellite)
            await puck.say(A_QUESTION)
            await puck.wait_phase(PHASE_IDLE)
            await settled(rig.satellite)
            return run

    run = asyncio.run(scenario())
    assert len(tries) == 3 and len(hub.relayed) == 1
    assert run.outcome == "answered on screen" and brain.asked == [] and not MIC_CLOSERS & set(puck.names())


def test_a_long_answer_on_the_wall_outlasts_the_run_limit(hub: FakeHub, voice: FakeVoice, config: Config, monkeypatch: Any) -> None:
    """The run's time limit is for a run the bridge is still working on. Once the question is
    on a screen the wait is as long as the answer: a story used to end the run as a timeout
    with the wall still talking (no listening after it, the button no longer her stop)."""
    monkeypatch.setattr(satellite_module, "MAX_RUN_SECONDS", 1.5)
    puck = FakePuck()
    hub.relay_screens = 1
    hub.relay_after = 2.5  # the wall takes longer to say it than a whole run may take

    async def scenario() -> Any:
        async with serving(streaming(config, follow_up_seconds=0), puck, FakeBrain(lambda words: reply("x")), ScriptedStt()) as rig:
            run = await say_the_name(puck, rig.satellite)
            await puck.say(A_QUESTION)
            await puck.wait_phase(PHASE_IDLE, timeout=8)
            await settled(rig.satellite)
            return run

    run = asyncio.run(scenario())
    assert run.outcome == "answered on screen" and run.marks["played_on_screen"] > 2.0


def test_a_hearth_that_stays_away_while_the_wall_talks_still_ends_the_run(hub: FakeHub, voice: FakeVoice, config: Config, monkeypatch: Any) -> None:
    """The longer wait is for a screen that is talking, not for a Hearth that is gone: with
    Hearth unreachable for as long as a run may take, the run ends as it always did."""
    monkeypatch.setattr(satellite_module, "MAX_RUN_SECONDS", 1.0)
    puck = FakePuck()
    hub.relay_screens = 1
    hub.relay_auto = None

    async def scenario() -> Any:
        async with serving(streaming(config, follow_up_seconds=0), puck, FakeBrain(lambda words: reply("x")), ScriptedStt()) as rig:

            async def gone(*args: Any, **kwargs: Any) -> Any:
                raise HubUnavailable("ConnectError", reached=False)

            rig.parts.hub.relay_played = gone
            run = await say_the_name(puck, rig.satellite)
            await puck.say(A_QUESTION)
            await puck.wait_phase(PHASE_IDLE, timeout=8)
            await settled(rig.satellite)
            return run

    run = asyncio.run(scenario())
    assert run.outcome == "timeout" and len(hub.relayed) == 1


class RacingPuck(FakePuck):
    """A puck where something else happens just as the bridge sets its volume number."""

    #: Clicks of the dial that land just ahead of the next number the bridge sets.
    clicks_at_set = 0
    #: Its player reports its state once more (playing, idle: the same volume) ahead of each.
    chatters = False

    async def set_volume(self, level: float) -> None:
        if self.chatters and self._on_volume is not None:
            self._on_volume(self.volume)
        clicks, self.clicks_at_set = self.clicks_at_set, 0
        if clicks:
            self.turn_dial(clicks)
        await super().set_volume(level)


def test_a_click_while_the_ring_is_set_back_still_turns_the_wall(hub: FakeHub, voice: FakeVoice, config: Config, tmp_path: Any, monkeypatch: Any) -> None:
    """Two clicks, a pause, two more just as the bridge sets the puck's number to the wall's
    level. The later clicks used to be left with nothing to carry them (and the echo of the
    bridge's own number, arriving after them, counted as a turn the other way)."""
    monkeypatch.setattr(satellite_module, "DIAL_SETTLE_SECONDS", 0.2)
    puck = RacingPuck()
    hub.relay_screens = 1
    tablet = FakeTablet(46)

    async def scenario() -> tuple[int, float]:
        wall = wall_for(tablet, tmp_path)
        async with serving(streaming(config), puck, FakeBrain(lambda words: reply("x")), ScriptedStt(), wall=wall):
            await until(lambda: puck.volume_sets == [0.46], what="the puck was never told the wall's level")
            puck.clicks_at_set = 2
            puck.turn_dial(2)
            await until(lambda: tablet.level == 53, what="the first clicks never reached the wall")
            await until(lambda: tablet.level == 60, what="the later clicks never reached the wall")
            await until(lambda: puck.volume == 0.6, what="the puck's number didn't follow the wall")
            await asyncio.sleep(0.5)
            await wall.aclose()
            return tablet.level, puck.volume

    assert asyncio.run(scenario()) == (60, 0.6)


def test_a_report_that_is_not_the_dial_does_not_turn_the_wall(hub: FakeHub, voice: FakeVoice, config: Config, tmp_path: Any, monkeypatch: Any) -> None:
    """The puck's player reports its state for other reasons too (playing, idle), the volume
    unchanged. One of those just ahead of the echo of a number the bridge had set made the
    echo count as a turn of the dial: "volume 20" by voice took the wall on down to nothing."""
    monkeypatch.setattr(satellite_module, "DIAL_SETTLE_SECONDS", 0.2)
    puck = RacingPuck()
    hub.relay_screens = 1
    tablet = FakeTablet(46)

    async def scenario() -> tuple[int, float]:
        wall = wall_for(tablet, tmp_path)
        async with serving(streaming(config), puck, FakeBrain(lambda words: reply("x")), ScriptedStt(), wall=wall) as rig:
            await until(lambda: puck.volume_sets == [0.46], what="the puck was never told the wall's level")
            puck.chatters = True
            await rig.parts.registry.wall.set(20)
            await until(lambda: puck.volume == 0.2, what="the puck's number didn't follow the wall")
            await asyncio.sleep(0.6)
            await wall.aclose()
            return tablet.level, puck.volume

    assert asyncio.run(scenario()) == (20, 0.2)


class HeldStt(QuickStt):
    """Speech to text that is slow with the first clip it is handed (the graphics card failed
    on it and the CPU answered): its answer waits until the test lets it go."""

    def __init__(self, *answers: str | Exception) -> None:
        super().__init__(*answers)
        self.release = asyncio.Event()

    async def transcribe(self, data: bytes) -> str:
        first = not self.heard
        answer = await super().transcribe(data)
        if first:
            await self.release.wait()
        return answer


def test_a_slow_words_check_still_records_from_before_the_name(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    """A weak name's words are checked before the run begins. The recording used to open
    1.6 seconds before the run's start, not before the name: after a slow check that was the
    command without her name, and the name's level was measured on the command."""
    puck = FakePuck()
    hub.relay_screens = 1
    # The check's own clip, then what the run's early look makes of the recording so far.
    stt = HeldStt("Penelope.", "Penelope, what time is it")

    async def scenario() -> tuple[Any, bytes]:
        async with serving(streaming(config, follow_up_seconds=0), puck, FakeBrain(lambda words: reply("x")), stt, ear=WeakEar()) as rig:
            await puck.say(quiet(2.5) + name() + quiet(0.3), pace=0.002)
            await until(lambda: len(stt.heard) == 1, what="the weak name was never checked")
            # The check takes its time; the person has gone on to say what they want.
            await puck.say(talking(1.5), pace=0.001)
            assert rig.satellite.current is None, "no run before the words say it was her name"
            stt.release.set()
            await until(lambda: isinstance(rig.satellite.current, StreamRun), what="the run never began")
            run = rig.satellite.current
            opened = bytes(run._pcm)
            await puck.say(quiet(1.0), pace=0.001)
            await puck.wait_phase(PHASE_IDLE)
            await settled(rig.satellite)
            return run, opened

    run, opened = asyncio.run(scenario())
    assert name() in opened, "the recording opens before the name"
    assert len(opened) >= int((PREROLL_SECONDS + 1.5) * 16000) * 2, "and holds everything said since"
    # The name's own level (a 15000-peak tone), not the level of what was said after it.
    assert run.endpointer.talker > 9000
    assert run.outcome == "answered on screen" and "early_words" in run.marks
    ((turn_id, query),) = hub.relayed
    assert query["heard"] == "named" and seconds_of(hub.turns[turn_id].body) >= PREROLL_SECONDS + 1.5


def test_a_second_question_to_a_puck_that_answers_itself_is_the_same_conversation(hub: FakeHub, voice: FakeVoice, config: Config) -> None:
    """A puck the server hears is not handed its conversation back by the firmware: the
    bridge remembers it. It did after an answer a screen said, and not after one the puck
    said itself, so "and in London?" a moment later began a new conversation."""
    puck = FakePuck()
    hub.relay_screens = 0
    brain = FakeBrain(lambda words: reply("It is four o'clock."))
    stt = ScriptedStt("Penelope, what time is it", "Penelope, and in London")

    async def scenario() -> None:
        async with serving(streaming(config), puck, brain, stt) as rig:
            for count in (1, 2):
                await say_the_name(puck, rig.satellite)
                await puck.say(A_QUESTION)
                await puck.wait_for(Event.RUN_END, count=count)
                await puck.wait_fetched(count)
                await settled(rig.satellite)
                # The firmware's own run closed the microphone: it is asked for again.
                await puck.wait_called("ember_listen", count=count + 1, timeout=8)
                await until(lambda: puck.mic_open, what="the stream never came back")

    asyncio.run(scenario())
    assert [words for _conversation, words in brain.asked] == ["what time is it", "and in London"]
    assert brain.asked[0][0] == brain.asked[1][0], "the second question carries the first one's conversation on"


class NotingUsage(UsageLog):
    """The record of use, noting the thread each line was written on."""

    def __init__(self, folder: str, days: int, log: EmberLogger) -> None:
        super().__init__(folder, days, log)
        self.threads: list[threading.Thread] = []

    def record(self, kind: str, ident: str, fields: dict[str, Any], audio: bytes | None = None) -> None:
        self.threads.append(threading.current_thread())
        super().record(kind, ident, fields, audio)


def test_the_record_of_use_is_written_off_the_event_loop(hub: FakeHub, voice: FakeVoice, config: Config, tmp_path: Any) -> None:
    """A line of the record is a WAV written to disk and, now and then, the old days deleted.
    Done on the event loop it held up the microphone, which arrives there every 32 ms."""
    puck = FakePuck()
    hub.relay_screens = 1
    usage = NotingUsage(str(tmp_path / "usage"), 30, EmberLogger("ember-test", "error"))
    stt = QuickStt("we'll be right back after this", "Penelope.")

    async def scenario() -> None:
        async with serving(streaming(config, follow_up_seconds=0), puck, FakeBrain(lambda words: reply("x")), stt, usage=usage, ear=WeakEar()) as rig:
            # A TV the detector half took for her name: not begun, and kept.
            await puck.say(quiet(2.5) + name() + quiet(0.3), pace=0.002)
            await until(lambda: len(usage.threads) == 1, what="the refused name was never kept")
            # Her name, and then nothing: a run that came to nothing, kept too.
            await say_the_name(puck, rig.satellite)
            await puck.say(quiet(8.5))
            await puck.wait_phase(PHASE_IDLE)
            await settled(rig.satellite)
            await until(lambda: len(usage.threads) == 2, what="the run was never kept")

    asyncio.run(scenario())
    assert threading.main_thread() not in usage.threads
    (day,) = list((tmp_path / "usage").iterdir())
    kept = [json.loads(line) for line in (day / "log.jsonl").read_text().splitlines()]
    assert [line["outcome"] for line in kept] == ["not her name", "nothing said"]
    assert all((day / line["audio"]).read_bytes()[:4] == b"RIFF" for line in kept)
